"""The owner can see which saved answers are reused where, and change or remove them from the page."""

from __future__ import annotations

import json

import pytest

from job_automation.entrypoints.config import AppSettings
from job_automation.forms.domain.fill import GENERAL
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from tests.support.web_rig import Page, ScriptedRun, serving

_SALARY = "what are your salary expectations (cad)? *"


def _answers(page: Page) -> list[dict[str, str]]:
    return list(json.loads(page.request("GET", "/api/answers")[2])["answers"])


def test_saved_answers_are_listed_with_their_scope_changed_and_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    with serving(monkeypatch, ScriptedRun()) as page:
        repo = FileFormRepository(AppSettings().app_data_root)
        repo.save_answer(GENERAL, _SALARY, "90,000 CAD")
        repo.save_answer("Example Works (CA)", "are you legally authorized to work?", "Yes")

        assert _answers(page) == [
            {"scope": "Example Works (CA)", "label": "are you legally authorized to work?", "value": "Yes"},
            {"scope": GENERAL, "label": _SALARY, "value": "90,000 CAD"},
        ]
        change = {"scope": GENERAL, "label": _SALARY, "value": "95,000 CAD"}
        assert page.request("POST", "/api/answers", change)[0] == 200
        assert repo.answer(GENERAL, _SALARY) == "95,000 CAD"
        assert page.request("POST", "/api/answers", change | {"value": " "})[0] == 200
        assert [a["scope"] for a in _answers(page)] == ["Example Works (CA)"]
        assert page.request("POST", "/api/answers", change)[0] == 409  # only an answer that exists can change
