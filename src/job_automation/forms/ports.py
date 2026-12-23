"""Forms ports: the page, model and persistence contracts and their DTOs."""

from __future__ import annotations

from typing import Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from job_automation.forms.domain.page import FieldKind, FormField, PageSnapshot

PageErrorCode = Literal[
    "browser_error", "browser_timeout", "target_closed",
    "field_ambiguous", "field_missing", "option_not_found", "option_not_selected",
    "unexpected_destination", "navigation_rejected",
]  # fmt: skip
PageStep = Literal["snapshot", "fill", "click", "upload", "navigate"]


class PageError(Exception):
    """A typed browser failure. Carries no value and no vendor text.

    The keyword-only context names the field for the run diary: its public label and kind, how many options the
    page offered, the option texts of a static list only (type-ahead suggestions derive from the typed value, so
    they are counted, never kept), and the package ``src`` frames where it was first raised.
    """

    def __init__(
        self, code: PageErrorCode, step: PageStep, field_id: str | None = None, *,
        label: str | None = None, kind: FieldKind | None = None, option_count: int | None = None,
        options: tuple[str, ...] = (), typeahead: bool = False, frames: tuple[tuple[str, int, str], ...] = (),
    ) -> None:  # fmt: skip
        super().__init__(code, step, field_id)
        self.code = code
        self.step = step
        self.field_id = field_id
        self.label = label
        self.kind = kind
        self.option_count = option_count
        self.typeahead = typeahead
        self.options = () if typeahead else options
        self.frames = frames

    def with_field(self, field: FormField) -> PageError:
        """Fill in the label and kind from the field being filled, when the page did not name them."""
        self.label = self.label if self.label is not None else field.label
        self.kind = self.kind if self.kind is not None else field.kind
        return self

    def __str__(self) -> str:
        return f"{self.code}:{self.step}"


UNFILLABLE: Final[tuple[str, ...]] = ("option_not_found", "option_not_selected", "field_missing")  # owner's to do


class PagePort(Protocol):
    async def snapshot(self) -> PageSnapshot: ...
    async def fill(self, field_id: str, value: str) -> None:
        """Raises: PageError"""
        ...
    async def upload(self, field_id: str, path: str) -> None: ...
    async def advance(self) -> None: ...
    async def submitted(self) -> bool: ...
    async def arm_confirmation(self) -> None:
        """Remember the page before the owner clicks Submit: ``submitted`` accepts only what appears later."""
        ...
    async def captcha_status(self) -> Literal["success", "unclear"]: ...
    async def wait_settle(self, timeout_ms: int = 4000) -> None: ...


class ProfileWriteError(Exception):
    """The only error ``ProfileWriter.save_pronouns`` may raise."""


class PronounPrompt(Protocol):
    def ask_pronouns(self, options: tuple[str, ...]) -> str | None: ...


class ProfileWriter(Protocol):
    def save_pronouns(self, pronouns: str) -> None:
        """Idempotent: writes only when unset. Raises: ProfileWriteError"""
        ...


class ParkStore(Protocol):
    def begin_posting(self, job_id: str) -> None: ...
    def park(self, job_id: str, record: dict[str, object]) -> None: ...


class FormToolLoopRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    site: str
    posting_title: str
    company: str
    max_llm_calls: int = 8
    max_tool_steps: int = 12
    max_empty_repeats: int = 3


class FormToolLoopOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["completed", "captcha", "budget_exhausted", "unresolvable_field"]
    reason_code: str = ""
    llm_calls_used: int = 0
    protected_refusals: int = 0
    open_drafted: int = 0
    filled_non_legal_ids: tuple[str, ...] = ()


class FormToolToolboxPort(Protocol):
    async def inspect_page(self) -> dict[str, object]: ...
    async def fill_form_fields(self, answers: dict[str, str]) -> dict[str, object]: ...
    async def draft_open_response(self, field_ids: list[str]) -> dict[str, object]: ...
    async def advance_form_page(self) -> dict[str, object]: ...
    async def park_application(self, reason_code: str) -> dict[str, object]: ...


class OpenResponseRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    posting_title: str
    company: str
    resume_context_redacted: str
    questions: tuple[FormField, ...]


class FormOpenWriterPort(Protocol):
    def draft(self, request: OpenResponseRequest) -> dict[str, str]: ...


class FormToolLoopPort(Protocol):
    async def run(
        self,
        request: FormToolLoopRequest,
        toolbox: FormToolToolboxPort,
    ) -> FormToolLoopOutcome: ...
