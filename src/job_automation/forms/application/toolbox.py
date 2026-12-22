"""Ephemeral secret vault and bounded tool-call executor for auth and non-legal form fields."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, TypeVar

from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.privacy import redact_hard_pii
from job_automation.forms.domain.fill import (
    MAX_ANSWER_CHARS,
    expected,
    hard_pii_category,
    invented_contact,
    is_non_legal_model_target,
    is_open_question,
    is_person_name,
    is_sensitive,
    saved_answer,
    stored_value,
)
from job_automation.forms.domain.page import (
    AuthControl,
    AuthStepKind,
    FormField,
    PageSnapshot,
    classify_auth_page,
    detect_challenge,
    strip_untrusted_fences,
)
from job_automation.forms.domain.profile_answers import PostingContext, profile_facts, resolve_field
from job_automation.forms.ports import (
    UNFILLABLE,
    AccountStore,
    CredentialStore,
    FormOpenWriterPort,
    FormToolToolboxPort,
    MailNotAuthorized,
    MailPort,
    OpenResponseRequest,
    PageError,
    PagePort,
    PageStep,
    Purpose,
)
from job_automation.shared.errors import source_frames
from job_automation.shared.llm import LLMError

_T = TypeVar("_T")
_CLICKABLE_AUTH = frozenset(
    {"submit_sign_in", "submit_register", "submit_continue", "submit_code", "switch_sign_in", "switch_register"}
)
_SUBMIT_AUTH = frozenset({"submit_sign_in", "submit_register", "submit_continue"})
_APPLY_LABEL = re.compile(r"\b(submit|send)\b.{0,20}\bapplication\b|\bapply (now|for this)\b", re.IGNORECASE)
_AUTH_LABEL = re.compile(r"e-?mail|password|code|user ?name", re.IGNORECASE)
_WOULD_SEND = {"ok": False, "error": "final_application_page"}


def _sends_application(snapshot: PageSnapshot, control_id: str | None) -> bool:
    """True when a click could send the application: only the user's own Submit does that."""
    if any(c.id == control_id and _APPLY_LABEL.search(c.label) for c in snapshot.auth_controls):
        return True
    return snapshot.final and (
        effective_auth_step(snapshot) == "none"
        or any(
            f.kind == "file" or (f.required and f.visible and not _AUTH_LABEL.search(f.label)) for f in snapshot.fields
        )
    )


def effective_auth_step(snapshot: PageSnapshot) -> AuthStepKind:
    """Resolve the active auth step, falling back to control classification or legacy ``snapshot.auth``."""
    if snapshot.auth_step != "none":
        return snapshot.auth_step
    if snapshot.auth_controls:
        classified = classify_auth_page(snapshot.auth_controls)
        if classified != "none":
            return classified
    return "sign_in" if snapshot.auth else "none"


class SecretVault:
    """Ephemeral per-run in-memory map from opaque handles to raw passwords and OTPs."""

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}
        self._seen: set[str] = set()
        self._cred_seq = 0
        self._otp_seq = 0

    def __repr__(self) -> str:
        return "SecretVault(<redacted>)"

    def store_credential(self, secret: str) -> str:
        self._cred_seq += 1
        handle = f"cred_{self._cred_seq}"
        self._secrets[handle] = secret
        if secret:
            self._seen.add(secret)
        return handle

    def store_otp(self, code: str) -> str:
        self._otp_seq += 1
        handle = f"otp_{self._otp_seq}"
        self._secrets[handle] = code
        if code:
            self._seen.add(code)
        return handle

    def get(self, handle: str) -> str | None:
        return self._secrets.get(handle)

    def pop(self, handle: str) -> str | None:
        return self._secrets.pop(handle, None)

    def redact(self, text: str) -> str:
        if not text or not self._seen:
            return text
        redacted = text
        for secret in sorted((s for s in self._seen if s), key=len, reverse=True):
            if secret in redacted:
                redacted = redacted.replace(secret, "[REDACTED]")
        return redacted

    def clear(self) -> None:
        self._secrets.clear()
        self._seen.clear()


class FormToolbox(FormToolToolboxPort):
    """Fail-closed tool surface over one live page: never exposes submit, hard PII, or raw secrets."""

    def __init__(
        self,
        *,
        site: str,
        page: PagePort,
        candidate: Candidate,
        accounts: AccountStore | None = None,
        keys: CredentialStore | None = None,
        mail: MailPort | None = None,
        open_writer: FormOpenWriterPort | None = None,
        vault: SecretVault | None = None,
        posting_title: str = "",
        company: str = "",
        resume_context: str = "",
        pause: Callable[[str], Awaitable[bool]] | None = None,
        answers: Callable[[str, str], str | None] | None = None,
        posting: PostingContext | None = None,
        hand_over: bool = False,
        job_id: str = "",
    ) -> None:
        self._job_id = job_id
        self._hand_over = hand_over
        self._site = site
        self._page = page
        self._candidate = candidate
        self._accounts = accounts
        self._keys = keys
        self._mail = mail
        self._open_writer = open_writer
        self._vault = vault or SecretVault()
        self._posting_title = posting_title
        self._company = company
        self._resume_context = resume_context
        self._pause = pause
        self._answers = answers
        self._posting = posting
        self._facts = profile_facts(candidate)
        self._seen_hidden_pw: set[str] = set()
        self._cred_handle: str | None = None
        self._filled_ids: list[str] = []
        self.unfillable: set[str] = set()
        self.protected_refusals = 0
        self.open_drafted = 0
        self.hidden_password_skipped = 0
        self.last_auth_step: AuthStepKind = "none"
        self.parked_reason: str | None = None
        self.pages_advanced = 0
        self.writer_calls = 0

    @property
    def filled_non_legal_ids(self) -> tuple[str, ...]:
        return tuple(self._filled_ids)

    def _record_hidden_passwords(self, controls: Sequence[AuthControl]) -> list[AuthControl]:
        hidden = [c for c in controls if not c.visible and c.kind == "password"]
        for ctrl in hidden:
            if ctrl.id not in self._seen_hidden_pw:
                self._seen_hidden_pw.add(ctrl.id)
                self.hidden_password_skipped += 1
        return hidden

    def _auth_email(self) -> str:
        known = self._accounts.account(self._site) if self._accounts is not None else None
        if known is not None and known[0]:
            return known[0]
        return self._candidate.personal_info.email or ""

    def _is_protected_or_owned(self, field: FormField) -> str | None:
        if hard_pii_category(field.label) is not None or is_sensitive(field.label):
            return "protected_field"
        if expected(self._candidate, field) is not None or is_person_name(field.label):
            return "profile_owned"
        answers = self._answers
        country = self._posting.country if self._posting else None
        if answers is not None:
            saved = saved_answer(answers, self._company, field.label, country, self._job_id)
            if stored_value(field, saved) is not None:
                return "profile_owned"
        res = resolve_field(field, self._facts, self._posting)
        if res is not None and (
            res.value is not None
            or (field.options and res.reason is not None and res.reason.endswith("_option_ambiguous"))
        ):
            return "profile_owned"
        return None

    async def _call_page_safe(self, call: Awaitable[_T], step: PageStep, field: FormField | None = None) -> _T:
        """Await a page call; a vendor error becomes a code-only PageError raised outside the handler.

        The rebuilt error keeps the field context (label, kind, option count, static options) through the vault
        and the original ``src`` frames, so the run diary names the page code that failed, not this wrapper.
        """
        failure: PageError | None = None
        try:
            return await call
        except PageError as exc:
            if field is not None:
                exc.with_field(field)
            redact = self._vault.redact
            failure = PageError(
                exc.code, exc.step, redact(exc.field_id) if exc.field_id is not None else None,
                label=redact(exc.label) if exc.label is not None else None, kind=exc.kind,
                option_count=exc.option_count, options=tuple(redact(o) for o in exc.options),
                typeahead=exc.typeahead, frames=exc.frames or source_frames(exc.__traceback__),
            )  # fmt: skip
        except Exception:
            failure = PageError("browser_error", step)
        raise failure

    async def inspect_page(self) -> dict[str, object]:
        snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
        auth_step = effective_auth_step(snapshot)
        if auth_step != "none":
            self.last_auth_step = auth_step
        self._record_hidden_passwords(snapshot.auth_controls)
        visible_controls = [
            {"id": c.id, "kind": c.kind, "label": strip_untrusted_fences(c.label)}
            for c in snapshot.auth_controls
            if c.visible
        ]
        visible_fields: list[dict[str, object]] = []
        for field in snapshot.fields:
            if not field.visible or field.kind == "file" or hard_pii_category(field.label) is not None:
                continue
            visible_fields.append(
                {
                    "id": field.id,
                    "label": strip_untrusted_fences(field.label),
                    "kind": field.kind,
                    "required": field.required,
                    "options": [strip_untrusted_fences(o) for o in field.options],
                    "filled": bool(field.value.strip()),
                    "error": field.error,
                    "editable": field.required and is_non_legal_model_target(field, self._candidate),
                }
            )
        return {
            "captcha": detect_challenge(snapshot),
            "auth": bool(snapshot.auth or auth_step != "none"),
            "auth_step": auth_step,
            "auth_controls": visible_controls,
            "fields": visible_fields,
            "final": snapshot.final,
            "has_next_button": snapshot.has_next_button,
        }

    def _existing_credential(self) -> tuple[str, str, str] | None:
        known = self._accounts.account(self._site) if self._accounts is not None else None
        email = known[0] if known is not None else (self._candidate.personal_info.email or "")
        ref = known[1] if known is not None else f"job-automation:{self._site}"
        secret = self._keys.get(ref) if self._keys is not None else None
        if secret is None:
            return None
        if known is None and self._accounts is not None and email:
            self._accounts.save_account(self._site, email, ref)
        return email, ref, secret

    def _handle_for(self, secret: str) -> str:
        if self._cred_handle is not None and self._vault.get(self._cred_handle) == secret:
            return self._cred_handle
        self._cred_handle = self._vault.store_credential(secret)
        return self._cred_handle

    async def check_site_credential(self) -> dict[str, object]:
        found = self._existing_credential()
        if found is None:
            return {"exists": False}
        _, _, secret = found
        return {"exists": True, "handle": self._handle_for(secret)}

    async def create_account_credential(self) -> dict[str, object]:
        found = self._existing_credential()
        if found is not None:
            _, _, secret = found
            return {"created": False, "reused": True, "handle": self._handle_for(secret)}
        email = self._candidate.personal_info.email or ""
        if not email:
            return {"created": False, "reused": False, "error": "email_missing"}
        ref = f"job-automation:{self._site}"
        secret = f"A1!{secrets.token_urlsafe(16)}"
        if self._keys is not None:
            self._keys.set(ref, secret)
        if self._accounts is not None:
            self._accounts.save_account(self._site, email, ref)
        return {"created": True, "reused": False, "handle": self._handle_for(secret)}

    async def fill_auth_credentials(
        self, handle: str, submit_control_id: str | None = None
    ) -> dict[str, object]:
        secret = self._vault.get(handle)
        if secret is None:
            return {"ok": False, "error": "invalid_credential_handle"}
        snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
        auth_step = effective_auth_step(snapshot)
        if auth_step != "none":
            self.last_auth_step = auth_step
        if auth_step in ("secondary_mfa", "sso_only"):
            return {"ok": False, "error": auth_step}
        if submit_control_id is not None and _sends_application(snapshot, submit_control_id):
            return dict(_WOULD_SEND)

        visible = [c for c in snapshot.auth_controls if c.visible]
        hidden_pw = self._record_hidden_passwords(snapshot.auth_controls)
        vis_email = [c for c in visible if c.kind == "email"]
        vis_pw = [c for c in visible if c.kind == "password"]

        if not vis_pw and not (auth_step == "email_first" and vis_email):
            if hidden_pw:
                raise PageError("hidden_input", "login", hidden_pw[0].id)
            return {"ok": False, "error": "no_visible_auth_inputs"}

        if submit_control_id is not None:
            ctrl = next((c for c in snapshot.auth_controls if c.id == submit_control_id), None)
            if ctrl is None or ctrl.kind not in _SUBMIT_AUTH:
                return {"ok": False, "error": "invalid_auth_control"}
            if not ctrl.visible:
                raise PageError("hidden_input", "login", ctrl.id)

        email = self._auth_email()
        filled_kinds: list[str] = []
        for ctrl in vis_email:
            if email:
                await self._call_page_safe(self._page.fill_auth_control(ctrl.id, email), "fill")
                filled_kinds.append("email")
        if auth_step != "email_first" or vis_pw:
            for ctrl in vis_pw:
                await self._call_page_safe(self._page.fill_auth_control(ctrl.id, secret), "fill")
                filled_kinds.append("password")

        if submit_control_id is not None:
            await self._call_page_safe(self._page.click_auth(submit_control_id), "click")
            await self._call_page_safe(self._page.wait_settle(), "click")

        after = await self._call_page_safe(self._page.snapshot(), "snapshot")
        after_step = effective_auth_step(after)
        if after_step != "none":
            self.last_auth_step = after_step
        return {
            "ok": True,
            "filled": filled_kinds,
            "auth_step": after_step,
            "captcha": detect_challenge(after),
        }

    async def click_auth_control(self, control_id: str) -> dict[str, object]:
        snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
        ctrl = next((c for c in snapshot.auth_controls if c.id == control_id), None)
        if ctrl is None:
            return {"ok": False, "error": "control_not_found"}
        if not ctrl.visible:
            if ctrl.kind == "password":
                self._record_hidden_passwords((ctrl,))
            raise PageError("hidden_input", "click", ctrl.id)
        if ctrl.kind == "sso":
            return {"ok": False, "error": "sso_not_supported"}
        if ctrl.kind not in _CLICKABLE_AUTH:
            return {"ok": False, "error": "control_not_clickable"}
        if _sends_application(snapshot, control_id):
            return dict(_WOULD_SEND)
        await self._call_page_safe(self._page.click_auth(control_id), "click")
        await self._call_page_safe(self._page.wait_settle(), "click")
        after = await self._call_page_safe(self._page.snapshot(), "snapshot")
        after_step = effective_auth_step(after)
        if after_step != "none":
            self.last_auth_step = after_step
        return {"ok": True, "auth_step": after_step, "captcha": detect_challenge(after)}

    async def fetch_email_verification_code(
        self, purpose: Literal["verification", "login_code"]
    ) -> dict[str, object]:
        snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
        auth_step = effective_auth_step(snapshot)
        if auth_step in ("secondary_mfa", "sso_only"):
            return {"found": False, "error": auth_step}
        if self._mail is None:
            return {"found": False, "error": "mail_unavailable"}
        mail_purpose: Purpose = purpose
        code: str | None = None
        try:
            code = await self._mail.message(self._site, mail_purpose)
        except MailNotAuthorized:
            if self._pause is None or not await self._pause("MAIL_AUTHORIZATION"):
                return {"found": False, "error": "mail_not_authorized"}
            try:
                code = await self._mail.message(self._site, mail_purpose)
            except MailNotAuthorized:
                return {"found": False, "error": "mail_not_authorized"}
        if code is None or not code.strip():
            return {"found": False, "error": "no_verification_mail"}
        otp_handle = self._vault.store_otp(code.strip())
        return {"found": True, "otp_handle": otp_handle}

    async def apply_email_verification_code(
        self, otp_handle: str, submit_control_id: str | None = None
    ) -> dict[str, object]:
        code = self._vault.get(otp_handle)
        if code is None:
            return {"ok": False, "error": "invalid_otp_handle"}
        try:
            snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
            auth_step = effective_auth_step(snapshot)
            if auth_step == "secondary_mfa":
                return {"ok": False, "error": "secondary_mfa"}
            button = submit_control_id or next(
                (c.id for c in snapshot.auth_controls if c.visible and c.kind == "submit_code"), None
            )
            if _sends_application(snapshot, button):  # entering a code also clicks Verify or Submit
                return dict(_WOULD_SEND)
            vis_codes = [c for c in snapshot.auth_controls if c.visible and c.kind == "code"]
            hid_codes = [c for c in snapshot.auth_controls if not c.visible and c.kind == "code"]
            if hid_codes and not vis_codes:
                raise PageError("hidden_input", "code_entry", hid_codes[0].id)
            if vis_codes:
                await self._call_page_safe(self._page.fill_auth_control(vis_codes[0].id, code), "fill")
                if (btn_id := button) is not None:
                    btn = next((c for c in snapshot.auth_controls if c.id == btn_id), None)
                    if btn is None or not btn.visible or btn.kind not in _CLICKABLE_AUTH:
                        return {"ok": False, "error": "invalid_auth_control"}
                    await self._call_page_safe(self._page.click_auth(btn_id), "click")
                    await self._call_page_safe(self._page.wait_settle(), "click")
            else:
                if not await self._call_page_safe(self._page.enter_code(code), "code_entry"):
                    return {"ok": False, "error": "verification_rejected"}
        finally:
            self._vault.pop(otp_handle)
        after = await self._call_page_safe(self._page.snapshot(), "snapshot")
        after_step = effective_auth_step(after)
        return {"ok": True, "auth_step": after_step, "captcha": detect_challenge(after)}

    async def _fill_or_leave(self, field: FormField, value: str) -> bool:
        """False when the control cannot take the value: the owner fills it in the browser."""
        try:
            await self._call_page_safe(self._page.fill(field.id, value), "fill", field)
        except PageError as exc:
            if not self._hand_over or exc.code not in UNFILLABLE:
                raise
            self.unfillable.add(field.id)
            return False
        return True

    async def fill_form_fields(self, answers: dict[str, str]) -> dict[str, object]:
        snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
        by_id = {f.id: f for f in snapshot.fields}
        filled: list[str] = []
        refused: dict[str, str] = {}
        for field_id, raw_value in answers.items():
            field = by_id.get(field_id)
            if field is None:
                refused[field_id] = "unknown_field"
                continue
            if not field.visible:
                refused[field_id] = "hidden_field"
                continue
            if not field.required:  # the loop exists for empty required fields only (F-P3-6, F-P3-8)
                refused[field_id] = "optional_field"
                continue
            if field.kind == "file":
                refused[field_id] = "file_field_protected"
                continue
            # A checkbox or radio can be an attestation ("I certify ..."): the model never sets one.
            reason = "protected_field" if field.kind in ("checkbox", "radio") else self._is_protected_or_owned(field)
            if reason is not None:
                self.protected_refusals += 1
                refused[field_id] = reason
                continue
            if not is_open_question(field):  # choices, facts and anything unrecognised are the owner's
                refused[field_id] = "not_open_question"
                continue
            text = raw_value.strip()
            if not text or len(text) > MAX_ANSWER_CHARS:
                refused[field_id] = "empty_or_too_long"
                continue
            if invented_contact(text, self._candidate):
                refused[field_id] = "unsupported_contact"
                continue
            value = self._vault.redact(text)
            if not await self._fill_or_leave(field, value):
                refused[field_id] = "left_to_owner"
                continue
            filled.append(field_id)
            if field_id not in self._filled_ids:
                self._filled_ids.append(field_id)
        return {"filled": filled, "refused": refused}

    async def draft_open_response(self, field_ids: list[str]) -> dict[str, object]:
        snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
        by_id = {f.id: f for f in snapshot.fields}
        eligible: list[FormField] = []
        refused: dict[str, str] = {}
        for fid in field_ids:
            field = by_id.get(fid)
            if field is None:
                refused[fid] = "unknown_field"
                continue
            if not field.visible:
                refused[fid] = "hidden_field"
                continue
            if not field.required:
                refused[fid] = "optional_field"
                continue
            reason = self._is_protected_or_owned(field)
            if reason is not None:
                self.protected_refusals += 1
                refused[fid] = reason
                continue
            if field.kind not in ("text", "textarea"):
                refused[fid] = "not_open_text"
                continue
            if not is_open_question(field):
                refused[fid] = "not_open_question"
                continue
            eligible.append(field.model_copy(update={"label": strip_untrusted_fences(field.label)}))
        if not eligible:
            return {"drafts": {}, "filled": [], "refused": refused}
        if self.writer_calls >= 1:  # one MODEL_WRITER call per page; the posting budget counts it
            return {
                "drafts": {},
                "filled": [],
                "refused": {**refused, **{f.id: "writer_already_used" for f in eligible}},
            }
        if self._open_writer is None:
            return {
                "drafts": {},
                "filled": [],
                "refused": {**refused, **{f.id: "open_writer_unavailable" for f in eligible}},
            }
        redacted_resume, _ = redact_hard_pii(self._resume_context)
        req = OpenResponseRequest(
            posting_title=strip_untrusted_fences(self._posting_title),
            company=strip_untrusted_fences(self._company),
            resume_context_redacted=strip_untrusted_fences(self._vault.redact(redacted_resume)),
            questions=tuple(eligible),
        )
        self.writer_calls += 1
        try:  # off the loop: the sync writer blocks for up to its timeout
            drafts = await asyncio.to_thread(self._open_writer.draft, req)
        except LLMError:
            return {"drafts": {}, "filled": [], "error": "open_writer_error", "refused": refused}

        filled_map: dict[str, str] = {}
        filled_ids: list[str] = []
        for field in eligible:
            raw = drafts.get(field.id)
            if not isinstance(raw, str):
                refused[field.id] = "missing_draft"
                continue
            text = self._vault.redact(raw.strip())
            if not text or len(text) > MAX_ANSWER_CHARS:
                refused[field.id] = "empty_or_too_long"
                continue
            if invented_contact(text, self._candidate):
                refused[field.id] = "unsupported_contact"
                continue
            if not await self._fill_or_leave(field, text):
                refused[field.id] = "left_to_owner"
                continue
            filled_map[field.id] = text
            filled_ids.append(field.id)
            self.open_drafted += 1
            if field.id not in self._filled_ids:
                self._filled_ids.append(field.id)
        return {"drafts": filled_map, "filled": filled_ids, "refused": refused}

    async def advance_form_page(self) -> dict[str, object]:
        snapshot = await self._call_page_safe(self._page.snapshot(), "snapshot")
        if detect_challenge(snapshot):
            return {"advanced": False, "captcha": True, "final": snapshot.final, "error": "captcha"}
        auth_step = effective_auth_step(snapshot)
        if auth_step != "none":
            return {"advanced": False, "auth_step": auth_step, "error": "auth_required"}
        missing_protected = 0
        missing_ids: list[str] = []
        errored_ids: list[str] = []
        answered = {f.group for f in snapshot.fields if f.group and f.value == "true"}
        for field in snapshot.fields:
            if not field.required or field.group in answered:
                continue
            if field.error:
                if hard_pii_category(field.label) is None:
                    errored_ids.append(field.id)
                else:
                    missing_protected += 1
                continue
            empty = not field.value.strip() or field.value == "false"
            if empty:
                if is_sensitive(field.label) or hard_pii_category(field.label) is not None:
                    missing_protected += 1
                elif field.visible and field.kind != "file":
                    missing_ids.append(field.id)
        if missing_protected or missing_ids or errored_ids:
            return {
                "advanced": False,
                "final": snapshot.final,
                "missing_protected": missing_protected,
                "missing_ids": missing_ids,
                "errored_ids": errored_ids,
                "error": "page_incomplete",
            }
        if snapshot.final:
            return {"advanced": False, "final": True, "ready_for_review": True}
        await self._call_page_safe(self._page.advance(), "click")
        await self._call_page_safe(self._page.wait_settle(), "click")
        self.pages_advanced += 1
        after = await self._call_page_safe(self._page.snapshot(), "snapshot")
        return {
            "advanced": True,
            "final": after.final,
            "captcha": detect_challenge(after),
            "auth_step": effective_auth_step(after),
        }

    async def park_application(self, reason_code: str) -> dict[str, object]:
        self.parked_reason = self._vault.redact(reason_code.strip()) or "PARKED"
        return {"parked": True, "reason_code": self.parked_reason}
