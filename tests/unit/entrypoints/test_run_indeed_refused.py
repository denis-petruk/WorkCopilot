"""S45A2-02: the Indeed search is gone; a query without a Greenhouse board is refused before any search or model."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from job_automation.entrypoints import app, bootstrap
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, int]:
    counts = {"search": 0, "llm": 0}

    async def counting_search(self: object, request: object) -> None:
        counts["search"] += 1
        raise ValueError("offline:no_search")

    async def counting_invoke(self: object, request: object, schema: object) -> None:
        counts["llm"] += 1
        raise ValueError("offline:no_llm")

    monkeypatch.setattr(GreenhouseAdapter, "search", counting_search)
    monkeypatch.setattr(OllamaLLMAdapter, "invoke", counting_invoke)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("JOB_AGENT_TRACE", "0")
    (tmp_path / "data").mkdir(mode=0o700)
    return counts


def test_query_without_a_board_is_refused() -> None:
    with pytest.raises(ValueError, match="^run:indeed_removed$"):
        bootstrap._pipeline_query("Python Developer", "CA", None)


def test_resuming_an_indeed_era_run_exits_2_without_search_or_model(
    calls: dict[str, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "data" / "output" / "old-run"
    folder.mkdir(parents=True, mode=0o700)
    # The shape an Indeed-era run wrote: title and location, no `greenhouse_board` key.
    (folder / "query.json").write_text(json.dumps({"title": "Python Developer", "location": "CA"}))

    assert app.main(["run", "--resume", "old-run", "--no-form"]) == 2
    assert capsys.readouterr().err.strip().splitlines()[-1] == "run:indeed_removed"
    assert calls == {"search": 0, "llm": 0}


def test_legacy_preference_search_is_refused(calls: dict[str, int], capsys: pytest.CaptureFixture[str]) -> None:
    assert app.main(["search", "--preferences-id", "p1", "--expected-revision", "1"]) == 2
    assert capsys.readouterr().err.strip() == "search:indeed_removed"
    assert calls == {"search": 0, "llm": 0}
