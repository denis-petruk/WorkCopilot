"""FIX-R2-03: a forms-on run needs MODEL_FORM before any search, graph or LLM construction (D5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints import app
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.search.jobspy_adapter import JobSpyAdapter
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.skills.application.service import SkillCatalogService
from tests.support.offline import seed_candidate


@pytest.fixture
def counters(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, int]:
    calls = {"search": 0, "llm": 0}

    async def counting_search(self: object, request: object) -> None:
        calls["search"] += 1
        raise ValueError("offline:no_search")

    async def counting_invoke(self: object, request: object, schema: object) -> None:
        calls["llm"] += 1
        raise ValueError("offline:no_llm")

    monkeypatch.setattr(JobSpyAdapter, "search", counting_search)
    monkeypatch.setattr(GreenhouseAdapter, "search", counting_search)  # a run without a board searches the catalog
    monkeypatch.setattr(OllamaLLMAdapter, "invoke", counting_invoke)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "")
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")  # MODEL_FORM is required only on Ollama (nvidia has one)
    monkeypatch.setenv("JOB_AGENT_TRACE", "0")
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    data.chmod(0o700)
    db = SQLiteDatabase(data / "application.db")
    db.apply_migrations()
    seed_candidate(db)
    SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()
    return calls


def test_forms_on_without_model_form_exits_before_search(
    counters: dict[str, int], capsys: pytest.CaptureFixture[str]
) -> None:
    code = app.main(["run", "--title", "Python Developer", "--location", "CA"])

    captured = capsys.readouterr()
    assert code == 2
    assert "config:model_form_unset" in captured.err
    assert counters == {"search": 0, "llm": 0}


def test_resume_forms_on_without_model_form_exits(
    counters: dict[str, int], capsys: pytest.CaptureFixture[str]
) -> None:
    code = app.main(["run", "--resume", "run-20260101T000000000000Z"])

    captured = capsys.readouterr()
    assert code == 2
    assert "config:model_form_unset" in captured.err
    assert counters == {"search": 0, "llm": 0}


def test_forms_off_without_model_form_proceeds(
    counters: dict[str, int], capsys: pytest.CaptureFixture[str]
) -> None:
    app.main(["run", "--title", "Python Developer", "--location", "CA", "--no-form"])

    captured = capsys.readouterr()
    assert counters["search"] >= 1, captured.err
    assert "config:model_form_unset" not in captured.err


def test_menu_run_forms_on_without_model_form_exits_before_search(
    counters: dict[str, int], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """F3: terminal-menu run (option 3) with forms on fails fast, before search or tailoring."""
    from job_automation.entrypoints.config import AppSettings

    answers = iter(["", "", "y"])  # title, location, forms on
    app._run_pipeline_interactive(AppSettings(), lambda _: next(answers))

    assert "config:model_form_unset" in capsys.readouterr().out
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
    from job_automation.entrypoints import _job_search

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
    ({"form": object()}, False),
    ({"submit_ledger": object()}, False),
    ({"outcomes": object()}, False),
    ({"resolver": object()}, False),
    ({"checkpointer": object()}, False),
])
def test_bounded_ports_admit_a_form_stage_only_before_submit(  # S44B-03: the pipeline's own guard
    change: dict[str, object], allowed: bool
) -> None:
    from dataclasses import replace

    from job_automation.jobs.ports import SearchQuery
    from tests.support.pipeline_fakes import _Fakes

    base = _Fakes([]).ports()
    query = SearchQuery.model_validate({
        **base.query.model_dump(), "providers": ("greenhouse",), "greenhouse_board": "example"
    })
    bounded = {"query": query, "record": None, "jd_page": None, "max_postings": 1, "run_max_postings": 1,
               "no_submit": True}
    if allowed:
        ports = replace(base, **bounded, **change)  # type: ignore[arg-type]
        assert ports.form_steps is not None and ports.no_submit
    else:
        with pytest.raises(ValueError, match="unsafe_document_ports"):
            replace(base, **{**bounded, **change})  # type: ignore[arg-type]
