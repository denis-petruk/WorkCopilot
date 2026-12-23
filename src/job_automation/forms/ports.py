"""Forms ports: the page and writer contracts and their DTOs."""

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
    """A typed browser failure. Carries no typed value and no vendor text.

    For the run diary it names the field's public label and kind, how many options the page offered and the texts
    of a static list only: type-ahead suggestions derive from the typed value, so they are counted, never kept.
    """

    def __init__(
        self, code: PageErrorCode, step: PageStep, field_id: str | None = None, *,
        option_count: int | None = None, options: tuple[str, ...] = (), typeahead: bool = False,
    ) -> None:  # fmt: skip
        super().__init__(code, step, field_id)
        self.code = code
        self.step = step
        self.field_id = field_id
        self.option_count = option_count
        self.typeahead = typeahead
        self.options = () if typeahead else options
        self.label: str | None = None
        self.kind: FieldKind | None = None

    def __str__(self) -> str:
        return f"{self.code}:{self.step}"


UNFILLABLE: Final[tuple[str, ...]] = ("option_not_found", "option_not_selected", "field_missing")  # owner's to do


class PagePort(Protocol):
    """One open form. There is no way to submit it: only the owner clicks that."""

    async def snapshot(self) -> PageSnapshot: ...
    async def fill(self, field_id: str, value: str) -> None:
        """Raises: PageError"""
        ...
    async def upload(self, field_id: str, path: str) -> None: ...
    async def advance(self) -> None: ...
    async def arm_confirmation(self) -> None:
        """Remember the page before the owner clicks Submit: ``submitted`` accepts only what appears later."""
        ...
    async def submitted(self) -> bool: ...


class OpenResponseRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    posting_title: str
    company: str
    resume_context_redacted: str
    questions: tuple[FormField, ...]


class FormOpenWriterPort(Protocol):
    def draft(self, request: OpenResponseRequest) -> dict[str, str]: ...
