"""What a run refuses before any search, graph or model: a removed search provider, an invalid scope."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.jobs.ports import SearchQuery
from tests.support.offline import seeded_database
from tests.support.pipeline_fakes import _Fakes


@pytest.fixture
def counters(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, int]:
    calls = {"search": 0, "llm": 0}

    async def counting_search(self: object, request: object) -> None:
        calls["search"] += 1
        raise ValueError("offline:no_search")

    async def counting_invoke(self: object, request: object, schema: object) -> None:
        calls["llm"] += 1
        raise ValueError("offline:no_llm")

    monkeypatch.setattr(GreenhouseAdapter, "search", counting_search)  # a run without a board searches the catalog
    monkeypatch.setattr(NvidiaLLMAdapter, "invoke", counting_invoke)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_TRACE", "0")
    (tmp_path / "data").mkdir(mode=0o700)
    seeded_database(tmp_path / "data")
    return calls


def test_a_query_without_a_board_and_an_indeed_era_run_are_refused(
    counters: dict[str, int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S45A2-02
    with pytest.raises(ValueError, match="^run:indeed_removed$"):
        bootstrap._pipeline_query("Python Developer", "CA", None)
    folder = tmp_path / "data" / "output" / "old-run"
    folder.mkdir(parents=True, mode=0o700)
    # The shape an Indeed-era run wrote: title and location, no `greenhouse_board` key.
    (folder / "query.json").write_text(json.dumps({"title": "Python Developer", "location": "CA"}))
    assert app.main(["run", "--resume", "old-run", "--no-form"]) == 2
    assert capsys.readouterr().err.strip().splitlines()[-1] == "run:indeed_removed"
    assert counters == {"search": 0, "llm": 0}


@pytest.mark.parametrize(("board", "title", "location", "flags"), [
    (None, "Developer", "CA", ["--no-form"]),
    ("one,two", "Developer", "CA", ["--no-form"]),
    ("bad/board", "Developer", "CA", ["--no-form"]),
    ("one", "", "CA", ["--no-form"]),
    ("one", " ", "CA", ["--no-form"]),
    ("one", "Developer", "", ["--no-form"]),
    ("one", "Developer", "XX", ["--no-form"]),
    ("one", "Developer", "Toronto, , CA", ["--no-form"]),
    ("one", "Developer", "CA", []),
    ("one", "Developer", "CA", ["--no-form", "--resume"]),
    ("one", "Developer", "CA", ["--no-form", "--resume", "old-run"]),
    # A form run is bounded only when it stops before Submit (S44B-03).
    ("one", "Developer", "CA", ["--form-site", "greenhouse"]),
    ("one", "Developer", "CA", ["--no-submit", "--resume"]),
    ("one", "Developer", "CA", ["--no-submit", "--resume", "old-run"]),
    (None, "Developer", "CA", ["--no-submit"]),
    ("one,two", "Developer", "CA", ["--no-submit"]),
    ("one", "Developer", "XX", ["--no-submit"]),
])
def test_bounded_run_rejects_invalid_scope_before_side_effects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, board: str | None, title: str, location: str, flags: list[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_RUN_TITLE", "Developer")
    monkeypatch.setenv("JOB_AGENT_RUN_LOCATION", "CA")
    root = tmp_path / "not_created"
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(root))
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("invalid document run started")

    for name in ("_resume_target", "attach_form_stage", "build_pipeline_ports"):
        monkeypatch.setattr(_job_search, name, forbidden)
    args = ["run", "--max-postings", "3", "--title", title, "--location", location, *flags]
    if board is not None:
        args += ["--greenhouse-board", board]
    assert app.main(args) == 2
    assert not root.exists()


@pytest.mark.parametrize(("change", "allowed"), [
    ({"form_steps": object(), "interrupts": object(), "session": object(), "on_form_ready": object()}, True),
    ({"form_steps": object(), "no_submit": False}, False),
    ({"outcomes": object()}, False),
    ({"resolver": object()}, False),
    ({"checkpointer": object()}, False),
])
def test_bounded_ports_admit_a_form_stage_only_before_submit(  # S44B-03: the pipeline's own guard
    change: dict[str, object], allowed: bool
) -> None:
    base = _Fakes([]).ports()
    query = SearchQuery.model_validate({
        **base.query.model_dump(), "providers": ("greenhouse",), "greenhouse_board": "example"
    })
    bounded = {"query": query, "record": None, "max_postings": 1, "run_max_postings": 1,
               "no_submit": True}
    if allowed:
        ports = replace(base, **bounded, **change)  # type: ignore[arg-type]
        assert ports.form_steps is not None and ports.no_submit
    else:
        with pytest.raises(ValueError, match="unsafe_document_ports"):
            replace(base, **{**bounded, **change})  # type: ignore[arg-type]
