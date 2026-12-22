"""The country taken from the résumé address is offered, and the page and the terminal still ask the owner."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from job_automation.candidate.domain.models import Candidate, WorkAuthorization
from job_automation.entrypoints import _intake, _web_owner
from tests.support.sample_data import build_candidate, sample_forms_candidate


def _suggested() -> Candidate:
    candidate = build_candidate(sample_forms_candidate())
    entry = WorkAuthorization(
        country_code="CA", authorized=True, requires_sponsorship=False, source="resume_default",
        confirmed_at=datetime.now(UTC),
    )  # fmt: skip
    profile = candidate.application_profile.model_copy(update={"work_authorizations": [entry]})
    return candidate.model_copy(update={"application_profile": profile})


def test_the_page_leaves_both_answers_unchosen(monkeypatch: pytest.MonkeyPatch) -> None:
    candidate = _suggested()
    review = SimpleNamespace(conflicts=[], ambiguities=[], gaps=[], warnings=[], notices=[])
    monkeypatch.setattr(_web_owner, "_state", lambda: (candidate, review))

    [row] = _web_owner.profile()["work_authorizations"]

    assert row == {"country": "CA", "authorized": "", "sponsorship": "unknown", "suggested": True}


def test_the_terminal_asks_when_only_the_suggestion_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[bool] = []

    def form(service: Any, keys: Any, ask_auths: bool, expected_revision: int | None = None) -> int:
        asked.append(ask_auths)
        return 0

    monkeypatch.setattr(_intake, "_run_form", form)
    state = (_suggested(), None)
    container: Any = SimpleNamespace(service=SimpleNamespace(get_active_state=lambda: state))

    _intake._run_interactive_gaps(container, state[0].revision)

    assert asked == [True]
