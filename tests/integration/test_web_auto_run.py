"""The local page driving the real `run_auto`, offline: fake board, scripted model wire and fake form page."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _web_owner, web
from tests.integration.test_auto_run import _rig
from tests.support.web_rig import MemoryKeys, Page


@contextmanager
def _serving_the_real_run(monkeypatch: pytest.MonkeyPatch) -> Iterator[Page]:
    MemoryKeys.saved = {}
    monkeypatch.setattr(_web_owner, "KeyringStore", MemoryKeys)
    server = web.Server()  # the default run: `run_auto` itself
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Page(server)
    finally:
        server.run.stop()
        server.run.join(10)
        server.shutdown()
        server.server_close()
        thread.join(5)


def _answer(page: Page, kind: str, value: dict[str, Any]) -> dict[str, Any]:
    found = page.decision(kind)
    assert page.request("POST", "/api/answer", {"id": found["id"], "value": value})[0] == 200
    return found


def test_the_page_runs_the_real_search_skips_a_job_and_records_the_owners_word(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path, jobs=2, GREENHOUSE_BOARDS="example")
    for name in ("JOB_AGENT_RUN_TITLE", "JOB_AGENT_RUN_LOCATION"):
        monkeypatch.delenv(name, raising=False)

    with _serving_the_real_run(monkeypatch) as page:
        status, _, body = page.request("POST", "/api/start", {"title": "Software Engineer", "location": "CA"})
        assert status == 200, body
        first = _answer(page, "review", {"action": "skip"})
        second = _answer(page, "review", {"action": "approve"})
        assert first["title"] != second["title"]
        _answer(page, "handoff", {"result": "submitted"})  # the page never showed a confirmation
        page.server.run.join(30)
        state = page.state()
        assert page.request("POST", "/api/start", {"title": "Software Engineer", "location": "CA"})[0] == 200
        page.server.run.join(30)
        again = page.state()

    assert state["run"]["status"] == "finished", state["run"]
    assert state["run"]["counts"] == {"postings": 2, "submitted": 1, "skipped": 1}
    assert again["run"]["counts"] == {"postings": 0, "submitted": 0, "skipped": 0}  # nothing is offered twice
    assert again["run"]["events"][-1]["text"].startswith("That’s all of them")
    # the second posting is marked before the handoff, then recorded on the owner's word
    assert rig.outcomes() == [
        ("skipped", "OWNER_SKIPPED"), ("parked", "SUBMIT_UNCONFIRMED"), ("applied", "OWNER_SUBMITTED"),
    ]
