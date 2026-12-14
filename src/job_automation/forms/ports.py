"""Forms ports: the page, model, mailbox, credential and persistence contracts and their DTOs."""

from __future__ import annotations

from typing import Literal, Protocol

from job_automation.forms.domain.page import FieldKind, PageSnapshot
from job_automation.forms.domain.profile_answers import PostingContext
from job_automation.jobs.domain.models import DomainModel

PageErrorCode = Literal[
    "browser_error", "browser_timeout", "target_closed",
    "field_ambiguous", "field_missing", "option_not_found", "option_not_selected",
]  # fmt: skip
PageStep = Literal["snapshot", "fill", "click", "upload", "login", "code_entry", "navigate"]


class PageError(Exception):
    """A typed browser failure. Carries no value and no vendor text."""

    def __init__(self, code: PageErrorCode, step: PageStep, field_id: str | None = None) -> None:
        super().__init__(code, step, field_id)
        self.code = code
        self.step = step
        self.field_id = field_id

    def __str__(self) -> str:
        return f"{self.code}:{self.step}"


class PagePort(Protocol):
    async def snapshot(self) -> PageSnapshot: ...
    async def fill(self, field_id: str, value: str) -> None:
        """Raises: PageError"""
        ...
    async def upload(self, field_id: str, path: str) -> None: ...
    async def advance(self) -> None: ...
    async def submit(self) -> None: ...
    async def submitted(self) -> bool: ...
    async def captcha_status(self) -> Literal["success", "unclear"]: ...
    async def auth(
        self, step: Literal["login", "register", "reset_request", "reset"], email: str, secret: str = "", code: str = ""
    ) -> Literal["ok", "transient", "rejected", "verify", "mfa"]: ...
    async def enter_code(self, code: str) -> bool: ...


class AskField(DomainModel):
    id: str
    label: str
    kind: FieldKind
    options: tuple[str, ...] = ()
    required: bool = False
    resolved: bool = False  # Python-owned: context only, no answer expected


class FormRequest(DomainModel):
    """Leftover eligible fields of one page. Contact, identifiers and legal questions are never included."""

    job_id: str
    title: str
    company: str
    fields: tuple[AskField, ...]
    evidence: str
    page_fields: tuple[AskField, ...] = ()
    resume_text: str = ""
    posting: PostingContext | None = None


class FormAnswerPort(Protocol):
    async def answer(self, request: FormRequest) -> dict[str, str]: ...


class ProfileWriteError(Exception):
    """The only error ``ProfileWriter.save_pronouns`` may raise."""


class PronounPrompt(Protocol):
    def ask_pronouns(self, options: tuple[str, ...]) -> str | None: ...


class ProfileWriter(Protocol):
    def save_pronouns(self, pronouns: str) -> None:
        """Idempotent: writes only when unset. Raises: ProfileWriteError"""
        ...


class ParkStore(Protocol):
    def park(self, job_id: str, record: dict[str, object]) -> None: ...


Purpose = Literal["verification", "recovery"]


class MailNotAuthorized(Exception):
    """The mailbox has not been authorized on this machine yet."""


class AccountStore(Protocol):
    def account(self, site: str) -> tuple[str, str] | None: ...
    def save_account(self, site: str, email: str, keychain_ref: str) -> None: ...


class CredentialStore(Protocol):
    def get(self, ref: str) -> str | None: ...
    def set(self, ref: str, secret: str) -> None: ...


class MailPort(Protocol):
    """Returns the code or link from the newest message the current site sent for this purpose, or None."""

    async def message(self, site: str, purpose: Purpose) -> str | None: ...


class AttemptStore(Protocol):
    def final_review(self) -> bool: ...
    def set_final_review(self, enabled: bool) -> None: ...
    def begin_attempt(self, job_id: str) -> bool: ...
    def confirm_attempt(self, job_id: str) -> None: ...
    def attempt(self, job_id: str) -> str | None: ...
