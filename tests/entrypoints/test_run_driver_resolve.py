"""P4-F4: the terminal handler answers resolve_select and resolve_ask; answers are saved, never resumed (D27)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from job_automation.candidate.domain.models import ApplicationProfile, WorkAuthorization
from job_automation.entrypoints._run_driver import PairBox, TerminalInterruptHandler
from job_automation.jobs.ports import ReviewCancelled
from job_automation.resolve.application.service import PROFILE, ResolveService
from tests.support.run_graph_fakes import FakeOutcomes
from tests.unit.resolve.test_resolve_split import FakeRepo

_SELECT: Any = {
    "kind": "resolve_select",
    "parked": [
        {"job_key": "a", "employer": "Acme", "reasons": ["MISSING:Phone"], "resumable": True},
        {"job_key": "b", "employer": "Beta", "reasons": [], "resumable": False},
    ],
}
_ASK: Any = {
    "kind": "resolve_ask",
    "questions": [
        {"id": "Acme|phone", "scope": "Acme", "label": "Phone", "choices": []},
        {"id": "profile|authorized to work in germany?", "scope": PROFILE, "label": "Authorized to work in Germany?",
         "choices": []},
    ],
}


async def _unused(*args: Any) -> Any:
    raise AssertionError("not a review prompt")


def _handler(**more: Any) -> TerminalInterruptHandler:
    return TerminalInterruptHandler(
        pause=_unused, final_review=_unused, review=_unused, box=PairBox(), **more
    )


def test_select_prompt_returns_the_owners_decision() -> None:  # P4-F4
    shown: list[Any] = []

    async def select(parked: Any) -> Any:
        shown.append(parked)
        return {"finish": ["a"], "close": ["b"]}

    assert _handler(select=select)(_SELECT) == {"finish": ["a"], "close": ["b"]}
    assert [p["job_key"] for p in shown[0]] == ["a", "b"]


def test_ask_prompt_saves_answers_and_resumes_with_ids_only() -> None:  # P4-F4
    saved: list[tuple[str, str]] = []
    asked: list[str] = []

    async def ask(question: Any) -> str:
        asked.append(question["label"])
        return "secret-555" if question["scope"] == "Acme" else "yes"

    result = _handler(ask=ask, save_answer=lambda q, value: saved.append((q["id"], value)))(_ASK)
    assert result == {"answered": ["Acme|phone", "profile|authorized to work in germany?"]}
    assert asked == ["Phone", "Authorized to work in Germany?"]
    assert saved == [("Acme|phone", "secret-555"), ("profile|authorized to work in germany?", "yes")]
    assert "secret-555" not in repr(result)


def test_ask_prompt_skips_blank_answers() -> None:  # P4-F4
    saved: list[str] = []

    async def ask(question: Any) -> str:
        return ""

    result = _handler(ask=ask, save_answer=lambda q, value: saved.append(value))(_ASK)
    assert result == {"answered": []} and saved == []


def test_resolve_prompts_cancel_on_eof_and_without_prompts() -> None:  # P4-F4
    async def eof(*args: Any) -> Any:
        raise ReviewCancelled

    async def eof_input(*args: Any) -> Any:
        raise EOFError

    assert _handler(select=eof)(_SELECT) == "cancel"
    assert _handler(ask=eof_input, save_answer=lambda q, v: None)(_ASK) == "cancel"
    assert _handler()(_SELECT) == "cancel" and _handler()(_ASK) == "cancel"


def test_service_saves_an_employer_and_a_profile_answer() -> None:  # P4-F4
    repo, profiles = FakeRepo(), list[ApplicationProfile]()
    candidate = SimpleNamespace(application_profile=ApplicationProfile(work_authorizations=[]))
    service = ResolveService(
        forms=SimpleNamespace(),  # type: ignore[arg-type]
        repository=repo,
        candidate=lambda: candidate,  # type: ignore[arg-type, return-value]
        save_profile=profiles.append,
        port=SimpleNamespace(),
        outcomes=FakeOutcomes(),
    )
    service.save_answer({"id": "Acme|phone", "scope": "Acme", "label": "Phone", "choices": []}, "555")
    assert repo.saved == [("Acme", "Phone", "555")]
    service.save_answer(
        {"id": "p", "scope": PROFILE, "label": "Authorized to work in Germany?", "choices": []}, "yes"
    )
    entry = profiles[0].work_authorizations[0]
    assert (entry.country_code, entry.authorized) == ("DE", True)
    assert isinstance(entry, WorkAuthorization) and entry.confirmed_at <= datetime.now(UTC)
