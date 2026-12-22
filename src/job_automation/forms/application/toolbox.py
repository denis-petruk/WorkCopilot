"""Ephemeral secret vault and bounded tool-call executor for auth and non-legal form fields."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections import Counter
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
from job_automation.forms.domain.profile_answers import PostingContext, is_ambiguous, profile_facts, resolve_field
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
_UNSUPPORTED_STEPS = ("secondary_mfa", "sso_only")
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
    classified = classify_auth_page(snapshot.auth_controls) if snapshot.auth_controls else "none"
    if classified != "none":
        return classified
    return "sign_in" if snapshot.auth else "none"


async def read_mail(
    mail: MailPort, pause: Callable[[str], Awaitable[bool]] | None, site: str, purpose: Purpose
) -> str | None:
    """A first-time mailbox authorization pauses the whole run, then the same step is tried once more.

    Raises: MailNotAuthorized when the mailbox stays closed.
    """
    try:
        return await mail.message(site, purpose)
    except MailNotAuthorized:
        if pause is None or not await pause("MAIL_AUTHORIZATION"):
            raise
        return await mail.message(site, purpose)


def _refuse(error: str, key: str = "ok") -> dict[str, object]:
    return {key: False, "error": error}


def _closed_reason(field: FormField | None) -> str | None:
    """Why no model value may go into this field at all, before its subject is looked at."""
    if field is None:
        return "unknown_field"
    if not field.visible:
        return "hidden_field"
    if not field.required:  # the loop exists for empty required fields only (F-P3-6, F-P3-8)
        return "optional_field"
    return None


def _unfinished(snapshot: PageSnapshot) -> tuple[int, list[str], list[str]]:
    """What keeps the page from advancing: the count of protected gaps, the empty ids and the errored ids."""
    protected, missing, errored = 0, [], []
    answered = {f.group for f in snapshot.fields if f.group and f.value == "true"}
    for field in snapshot.fields:
        if not field.required or field.group in answered:
            continue
        hard = hard_pii_category(field.label) is not None
        if field.error:
            if hard:
                protected += 1
            else:
                errored.append(field.id)
        elif not field.value.strip() or field.value == "false":
            if hard or is_sensitive(field.label):
                protected += 1
            elif field.visible and field.kind != "file":
                missing.append(field.id)
    return protected, missing, errored


class SecretVault:
    """Ephemeral per-run in-memory map from opaque handles to raw passwords and OTPs."""

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}
        self._seen: set[str] = set()
        self._issued: Counter[str] = Counter()

    def __repr__(self) -> str:
        return "SecretVault(<redacted>)"

    def _store(self, prefix: str, secret: str) -> str:
        self._issued[prefix] += 1
        handle = f"{prefix}_{self._issued[prefix]}"
        self._secrets[handle] = secret
        if secret:
            self._seen.add(secret)
        return handle

    def store_credential(self, secret: str) -> str:
        return self._store("cred", secret)

    def store_otp(self, code: str) -> str:
        return self._store("otp", code)

    def get(self, handle: str) -> str | None:
        return self._secrets.get(handle)

    def pop(self, handle: str) -> str | None:
        return self._secrets.pop(handle, None)

    def redact(self, text: str) -> str:
        for secret in sorted(self._seen, key=len, reverse=True):  # longest first: one may contain another
            text = text.replace(secret, "[REDACTED]")
        return text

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
        if res is not None and (res.value is not None or is_ambiguous(field, res)):
            return "profile_owned"
        return None

    async def _call_page_safe(self, call: Awaitable[_T], step: PageStep, field: FormField | None = None) -> _T:
        """Await a page call; a vendor error becomes a code-only PageError raised outside the handler."""
        failure: PageError | None = None
        try:
            return await call
        except PageError as exc:
            if field is not None:
                exc.with_field(field)
            failure = self._redacted(exc)
        except Exception:
            failure = PageError("browser_error", step)
        raise failure

    def _redacted(self, exc: PageError) -> PageError:
        """The same error with the field context through the vault and the original ``src`` frames, so the run
        diary names the page code that failed, not this wrapper."""
        redact = self._vault.redact
        return PageError(
            exc.code, exc.step, redact(exc.field_id) if exc.field_id is not None else None,
            label=redact(exc.label) if exc.label is not None else None, kind=exc.kind,
            option_count=exc.option_count, options=tuple(redact(o) for o in exc.options),
            typeahead=exc.typeahead, frames=exc.frames or source_frames(exc.__traceback__),
        )  # fmt: skip

    async def _snapshot(self) -> PageSnapshot:
        return await self._call_page_safe(self._page.snapshot(), "snapshot")

    async def _press(self, control_id: str) -> None:
        await self._call_page_safe(self._page.click_auth(control_id), "click")
        await self._call_page_safe(self._page.wait_settle(), "click")

    def _note_step(self, snapshot: PageSnapshot) -> AuthStepKind:
        auth_step = effective_auth_step(snapshot)
        if auth_step != "none":
            self.last_auth_step = auth_step
        return auth_step

    async def _after_action(self) -> dict[str, object]:
        after = await self._snapshot()
        return {"auth_step": self._note_step(after), "captcha": detect_challenge(after)}

    def _visible_field(self, field: FormField) -> dict[str, object]:
        return {
            "id": field.id,
            "label": strip_untrusted_fences(field.label),
            "kind": field.kind,
            "required": field.required,
            "options": [strip_untrusted_fences(o) for o in field.options],
            "filled": bool(field.value.strip()),
            "error": field.error,
            "editable": field.required and is_non_legal_model_target(field, self._candidate),
        }

    async def inspect_page(self) -> dict[str, object]:
        snapshot = await self._snapshot()
        auth_step = self._note_step(snapshot)
        self._record_hidden_passwords(snapshot.auth_controls)
        return {
            "captcha": detect_challenge(snapshot),
            "auth": bool(snapshot.auth or auth_step != "none"),
            "auth_step": auth_step,
            "auth_controls": [
                {"id": c.id, "kind": c.kind, "label": strip_untrusted_fences(c.label)}
                for c in snapshot.auth_controls
                if c.visible
            ],
            "fields": [
                self._visible_field(f)
                for f in snapshot.fields
                if f.visible and f.kind != "file" and hard_pii_category(f.label) is None
            ],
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
            return _refuse("invalid_credential_handle")
        snapshot = await self._snapshot()
        auth_step = self._note_step(snapshot)
        refused = self._credential_refusal(snapshot, auth_step, submit_control_id)
        if refused is not None:
            return refused
        filled_kinds = await self._type_credentials(snapshot, secret)
        if submit_control_id is not None:
            await self._press(submit_control_id)
        return {"ok": True, "filled": filled_kinds, **await self._after_action()}

    def _credential_refusal(
        self, snapshot: PageSnapshot, auth_step: AuthStepKind, submit_control_id: str | None
    ) -> dict[str, object] | None:
        """Why the credential is not typed on this page, or None when it may be."""
        if auth_step in _UNSUPPORTED_STEPS:
            return _refuse(auth_step)
        if submit_control_id is not None and _sends_application(snapshot, submit_control_id):
            return dict(_WOULD_SEND)
        hidden_pw = self._record_hidden_passwords(snapshot.auth_controls)
        kinds = {c.kind for c in snapshot.auth_controls if c.visible}
        if "password" not in kinds and not (auth_step == "email_first" and "email" in kinds):
            if hidden_pw:
                raise PageError("hidden_input", "login", hidden_pw[0].id)
            return _refuse("no_visible_auth_inputs")
        if submit_control_id is None:
            return None
        ctrl = next((c for c in snapshot.auth_controls if c.id == submit_control_id), None)
        if ctrl is None or ctrl.kind not in _SUBMIT_AUTH:
            return _refuse("invalid_auth_control")
        if not ctrl.visible:
            raise PageError("hidden_input", "login", ctrl.id)
        return None

    async def _type_credentials(self, snapshot: PageSnapshot, secret: str) -> list[str]:
        visible = [c for c in snapshot.auth_controls if c.visible]
        email = self._auth_email()
        inputs = [(c.id, "email", email) for c in visible if c.kind == "email" and email]
        inputs += [(c.id, "password", secret) for c in visible if c.kind == "password"]
        for control_id, _, value in inputs:
            await self._call_page_safe(self._page.fill_auth_control(control_id, value), "fill")
        return [kind for _, kind, _ in inputs]

    async def click_auth_control(self, control_id: str) -> dict[str, object]:
        snapshot = await self._snapshot()
        ctrl = next((c for c in snapshot.auth_controls if c.id == control_id), None)
        if ctrl is None:
            return _refuse("control_not_found")
        if not ctrl.visible:
            if ctrl.kind == "password":
                self._record_hidden_passwords((ctrl,))
            raise PageError("hidden_input", "click", ctrl.id)
        if ctrl.kind == "sso":
            return _refuse("sso_not_supported")
        if ctrl.kind not in _CLICKABLE_AUTH:
            return _refuse("control_not_clickable")
        if _sends_application(snapshot, control_id):
            return dict(_WOULD_SEND)
        await self._press(control_id)
        return {"ok": True, **await self._after_action()}

    async def fetch_email_verification_code(
        self, purpose: Literal["verification", "login_code"]
    ) -> dict[str, object]:
        auth_step = effective_auth_step(await self._snapshot())
        if auth_step in _UNSUPPORTED_STEPS:
            return _refuse(auth_step, "found")
        if self._mail is None:
            return _refuse("mail_unavailable", "found")
        try:
            code = await read_mail(self._mail, self._pause, self._site, purpose)
        except MailNotAuthorized:
            return _refuse("mail_not_authorized", "found")
        if code is None or not code.strip():
            return _refuse("no_verification_mail", "found")
        return {"found": True, "otp_handle": self._vault.store_otp(code.strip())}

    async def apply_email_verification_code(
        self, otp_handle: str, submit_control_id: str | None = None
    ) -> dict[str, object]:
        code = self._vault.get(otp_handle)
        if code is None:
            return _refuse("invalid_otp_handle")
        try:
            refused = await self._enter_otp(code, submit_control_id)
        finally:
            self._vault.pop(otp_handle)
        if refused is not None:
            return refused
        after = await self._snapshot()
        return {"ok": True, "auth_step": effective_auth_step(after), "captcha": detect_challenge(after)}

    async def _enter_otp(self, code: str, submit_control_id: str | None) -> dict[str, object] | None:
        """Type the code on the live page and confirm it; a refusal comes back, else None."""
        snapshot = await self._snapshot()
        if effective_auth_step(snapshot) == "secondary_mfa":
            return _refuse("secondary_mfa")
        button = submit_control_id or next(
            (c.id for c in snapshot.auth_controls if c.visible and c.kind == "submit_code"), None
        )
        if _sends_application(snapshot, button):  # entering a code also clicks Verify or Submit
            return dict(_WOULD_SEND)
        boxes = [c for c in snapshot.auth_controls if c.kind == "code"]
        visible = [c for c in boxes if c.visible]
        if not visible:
            if boxes:
                raise PageError("hidden_input", "code_entry", boxes[0].id)
            entered = await self._call_page_safe(self._page.enter_code(code), "code_entry")
            return None if entered else _refuse("verification_rejected")
        await self._call_page_safe(self._page.fill_auth_control(visible[0].id, code), "fill")
        if button is None:
            return None
        btn = next((c for c in snapshot.auth_controls if c.id == button), None)
        if btn is None or not btn.visible or btn.kind not in _CLICKABLE_AUTH:
            return _refuse("invalid_auth_control")
        await self._press(button)
        return None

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

    def _protected(self, reason: str | None) -> str | None:
        if reason is not None:
            self.protected_refusals += 1
        return reason

    def _fill_refusal(self, field: FormField | None) -> str | None:
        """Why the loop may not write this field, or None."""
        closed = _closed_reason(field)
        if closed is not None or field is None:
            return closed
        if field.kind == "file":
            return "file_field_protected"
        # A checkbox or radio can be an attestation ("I certify ..."): the model never sets one.
        attestation = field.kind in ("checkbox", "radio")
        reason = self._protected("protected_field" if attestation else self._is_protected_or_owned(field))
        if reason is not None:
            return reason
        # choices, facts and anything unrecognised are the owner's
        return None if is_open_question(field) else "not_open_question"

    def _draft_refusal(self, field: FormField | None) -> str | None:
        """Why the writer may not be asked about this field, or None."""
        closed = _closed_reason(field)
        if closed is not None or field is None:
            return closed
        reason = self._protected(self._is_protected_or_owned(field))
        if reason is not None:
            return reason
        if field.kind not in ("text", "textarea"):
            return "not_open_text"
        return None if is_open_question(field) else "not_open_question"

    def _text_refusal(self, text: str) -> str | None:
        if not text or len(text) > MAX_ANSWER_CHARS:
            return "empty_or_too_long"
        return "unsupported_contact" if invented_contact(text, self._candidate) else None

    async def _write(self, field: FormField, value: str) -> str | None:
        """Fill a checked value; the refusal code when the owner must do it instead."""
        if not await self._fill_or_leave(field, value):
            return "left_to_owner"
        if field.id not in self._filled_ids:
            self._filled_ids.append(field.id)
        return None

    async def fill_form_fields(self, answers: dict[str, str]) -> dict[str, object]:
        by_id = {f.id: f for f in (await self._snapshot()).fields}
        filled: list[str] = []
        refused: dict[str, str] = {}
        for field_id, raw_value in answers.items():
            field = by_id.get(field_id)
            text = raw_value.strip()
            reason = self._fill_refusal(field) or self._text_refusal(text)
            if reason is None and field is not None:
                reason = await self._write(field, self._vault.redact(text))
            if reason is None:
                filled.append(field_id)
            else:
                refused[field_id] = reason
        return {"filled": filled, "refused": refused}

    async def draft_open_response(self, field_ids: list[str]) -> dict[str, object]:
        by_id = {f.id: f for f in (await self._snapshot()).fields}
        eligible: list[FormField] = []
        refused: dict[str, str] = {}
        for fid in field_ids:
            field = by_id.get(fid)
            reason = self._draft_refusal(field)
            if reason is not None:
                refused[fid] = reason
            elif field is not None:
                eligible.append(field.model_copy(update={"label": strip_untrusted_fences(field.label)}))
        nothing: dict[str, object] = {"drafts": {}, "filled": []}
        if not eligible:
            return {**nothing, "refused": refused}
        # one MODEL_WRITER call per page; the posting budget counts it
        writer = self._open_writer
        if self.writer_calls >= 1 or writer is None:
            why = "writer_already_used" if self.writer_calls >= 1 else "open_writer_unavailable"
            return {**nothing, "refused": {**refused, **{f.id: why for f in eligible}}}
        try:
            drafts = await self._draft(writer, eligible)
        except LLMError:
            return {**nothing, "error": "open_writer_error", "refused": refused}
        return await self._fill_drafts(eligible, drafts, refused)

    async def _draft(self, writer: FormOpenWriterPort, questions: list[FormField]) -> dict[str, str]:
        redacted_resume, _ = redact_hard_pii(self._resume_context)
        req = OpenResponseRequest(
            posting_title=strip_untrusted_fences(self._posting_title),
            company=strip_untrusted_fences(self._company),
            resume_context_redacted=strip_untrusted_fences(self._vault.redact(redacted_resume)),
            questions=tuple(questions),
        )
        self.writer_calls += 1
        return await asyncio.to_thread(writer.draft, req)  # off the loop: the sync writer blocks up to its timeout

    async def _fill_drafts(
        self, fields: list[FormField], drafts: dict[str, str], refused: dict[str, str]
    ) -> dict[str, object]:
        written: dict[str, str] = {}
        filled: list[str] = []
        for field in fields:
            raw = drafts.get(field.id)
            if not isinstance(raw, str):
                refused[field.id] = "missing_draft"
                continue
            text = self._vault.redact(raw.strip())
            reason = self._text_refusal(text) or await self._write(field, text)
            if reason is not None:
                refused[field.id] = reason
                continue
            written[field.id] = text
            filled.append(field.id)
            self.open_drafted += 1
        return {"drafts": written, "filled": filled, "refused": refused}

    async def advance_form_page(self) -> dict[str, object]:
        snapshot = await self._snapshot()
        if detect_challenge(snapshot):
            return {"advanced": False, "captcha": True, "final": snapshot.final, "error": "captcha"}
        auth_step = effective_auth_step(snapshot)
        if auth_step != "none":
            return {"advanced": False, "auth_step": auth_step, "error": "auth_required"}
        protected, missing_ids, errored_ids = _unfinished(snapshot)
        if protected or missing_ids or errored_ids:
            return {
                "advanced": False,
                "final": snapshot.final,
                "missing_protected": protected,
                "missing_ids": missing_ids,
                "errored_ids": errored_ids,
                "error": "page_incomplete",
            }
        if snapshot.final:
            return {"advanced": False, "final": True, "ready_for_review": True}
        await self._call_page_safe(self._page.advance(), "click")
        await self._call_page_safe(self._page.wait_settle(), "click")
        self.pages_advanced += 1
        after = await self._snapshot()
        return {
            "advanced": True,
            "final": after.final,
            "captcha": detect_challenge(after),
            "auth_step": effective_auth_step(after),
        }

    async def park_application(self, reason_code: str) -> dict[str, object]:
        self.parked_reason = self._vault.redact(reason_code.strip()) or "PARKED"
        return {"parked": True, "reason_code": self.parked_reason}
