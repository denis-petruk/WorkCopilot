"""Resolve service country questions."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from job_automation.candidate.domain.models import ApplicationProfile
from job_automation.resolve.application.service import ResolveService


def test_unknown_country_code_is_skipped_not_raised() -> None:
    """S09-14"""
    asked: list[str] = []
    fake = SimpleNamespace(_profile=lambda: ApplicationProfile(), _store=lambda *_: None)

    def ask(question: Any) -> str:
        asked.append(question.label)
        return "y"

    ResolveService._ask_country(fake, "XX", ask)  # type: ignore[arg-type]
    assert asked == []
