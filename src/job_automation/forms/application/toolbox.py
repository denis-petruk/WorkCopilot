"""Bounded tool-call executor for non-legal form fields. There is no tool that submits or signs in."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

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
from job_automation.forms.domain.page import FormField, PageSnapshot, detect_challenge, strip_untrusted_fences
from job_automation.forms.domain.profile_answers import PostingContext, is_ambiguous, profile_facts, resolve_field
from job_automation.forms.ports import (
    UNFILLABLE,
    FormOpenWriterPort,
    FormToolToolboxPort,
    OpenResponseRequest,
    PageError,
    PagePort,
    PageStep,
)
from job_automation.shared.errors import source_frames
from job_automation.shared.llm import LLMError

_T = TypeVar("_T")


def _detached(exc: PageError) -> PageError:
    """The same error with the original ``src`` frames, so the run diary names the page code that failed,
    not this wrapper."""
    return PageError(
        exc.code, exc.step, exc.field_id, label=exc.label, kind=exc.kind, option_count=exc.option_count,
        options=exc.options, typeahead=exc.typeahead, frames=exc.frames or source_frames(exc.__traceback__),
    )  # fmt: skip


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


class FormToolbox(FormToolToolboxPort):
    """Fail-closed tool surface over one live page: never exposes submit or hard PII."""

    def __init__(
        self,
        *,
        page: PagePort,
        candidate: Candidate,
        open_writer: FormOpenWriterPort | None = None,
        posting_title: str = "",
        company: str = "",
        resume_context: str = "",
        answers: Callable[[str, str], str | None] | None = None,
        posting: PostingContext | None = None,
        hand_over: bool = False,
        job_id: str = "",
    ) -> None:
        self._job_id = job_id
        self._hand_over = hand_over
        self._page = page
        self._candidate = candidate
        self._open_writer = open_writer
        self._posting_title = posting_title
        self._company = company
        self._resume_context = resume_context
        self._answers = answers
        self._posting = posting
        self._facts = profile_facts(candidate)
        self._filled_ids: list[str] = []
        self.unfillable: set[str] = set()
        self.protected_refusals = 0
        self.open_drafted = 0
        self.parked_reason: str | None = None
        self.pages_advanced = 0
        self.writer_calls = 0

    @property
    def filled_non_legal_ids(self) -> tuple[str, ...]:
        return tuple(self._filled_ids)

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
            failure = _detached(exc)
        except Exception:
            failure = PageError("browser_error", step)
        raise failure

    async def _snapshot(self) -> PageSnapshot:
        return await self._call_page_safe(self._page.snapshot(), "snapshot")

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
        return {
            "captcha": detect_challenge(snapshot),
            "auth": snapshot.auth,
            "fields": [
                self._visible_field(f)
                for f in snapshot.fields
                if f.visible and f.kind != "file" and hard_pii_category(f.label) is None
            ],
            "final": snapshot.final,
            "has_next_button": snapshot.has_next_button,
        }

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
                reason = await self._write(field, text)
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
            resume_context_redacted=strip_untrusted_fences(redacted_resume),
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
            text = raw.strip()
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
        if snapshot.auth:
            return {"advanced": False, "auth": True, "error": "auth_required"}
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
            "auth": after.auth,
        }

    async def park_application(self, reason_code: str) -> dict[str, object]:
        self.parked_reason = reason_code.strip() or "PARKED"
        return {"parked": True, "reason_code": self.parked_reason}
