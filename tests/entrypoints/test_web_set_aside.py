"""Set-aside jobs are visible on the page and can be reopened there (synthetic)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from job_automation.entrypoints import _set_aside, web
from tests.support.web_rig import Page, ScriptedRun, serving

_ENTRY = _set_aside.SetAside(
    "abc123", "Developer", "Example Corp", "https://jobs.example.test/1", "You skipped it.", True
)


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch) -> Iterator[Page]:
    with serving(monkeypatch, ScriptedRun()) as running:
        yield running


def test_the_page_lists_set_aside_jobs_and_reopens_them(page: Page, monkeypatch: pytest.MonkeyPatch) -> None:
    listed, done = [_ENTRY], []
    monkeypatch.setattr(_set_aside, "set_aside", lambda _: list(listed))

    def act(settings: object, entry_id: str, action: str) -> None:
        if entry_id != _ENTRY.id or action not in ("again", "submitted"):
            raise KeyError(entry_id)
        done.append(action)
        listed.clear()

    monkeypatch.setattr(_set_aside, "act", act)
    (job,) = json.loads(page.request("GET", "/api/set-aside")[2])["jobs"]
    assert (job["title"], job["why"], job["ask_submitted"]) == ("Developer", "You skipped it.", True)
    assert page.request("POST", "/api/set-aside", {"id": "other", "action": "again"})[0] == 400
    status, _, body = page.request("POST", "/api/set-aside", {"id": "abc123", "action": "again"})
    assert status == 200 and json.loads(body) == {"jobs": []} and done == ["again"]
    assert page.request("GET", "/api/set-aside", token="")[0] == 401

    script = (Path(web.__file__).parent / "web_assets" / "app.js").read_text(encoding="utf-8")
    assert "/api/set-aside" in script
