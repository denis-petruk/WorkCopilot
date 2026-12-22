"""Resolve ports: the recommendation model and answer-store contracts and their DTOs."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from job_automation.resolve.domain.models import GapGroup


class Lax(BaseModel):
    """Model output arrives as JSON lists, so these contracts parse laxly."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class RecommendRequest(Lax):
    gaps: tuple[GapGroup, ...]


class RecItem(Lax):
    kind: Literal["project", "certification"]
    title: str
    gaps: tuple[str, ...]


class RecommendAnswer(Lax):
    items: tuple[RecItem, ...]


class RecommendPort(Protocol):
    async def recommend(self, request: RecommendRequest) -> RecommendAnswer: ...


class AnswerStore(Protocol):
    def answer(self, scope: str, label: str) -> str | None: ...
    def save_answer(self, scope: str, label: str, value: str) -> None: ...
    def unpark(self, job_id: str) -> None: ...
