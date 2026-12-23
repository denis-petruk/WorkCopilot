"""Resolve ports: the answer-store contract."""

from __future__ import annotations

from typing import Protocol


class AnswerStore(Protocol):
    def answer(self, scope: str, label: str) -> str | None: ...
    def save_answer(self, scope: str, label: str, value: str) -> None: ...
    def unpark(self, job_id: str) -> None: ...
