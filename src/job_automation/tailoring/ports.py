"""Tailoring ports: the writer model and what one writing request carries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from job_automation.tailoring.domain.documents import Draft


@dataclass(frozen=True, slots=True)
class TailorInput:
    """Everything the writer sees of one job: no contact details and no internal ids."""

    job_id: str  # names the request in traces, never in the prompt
    posting: str
    facts: str
    context: str


class TailoringPort(Protocol):
    async def draft(self, request: TailorInput) -> Draft: ...
    async def rewrite_letter(self, request: TailorInput, current: str, feedback: str) -> str: ...
