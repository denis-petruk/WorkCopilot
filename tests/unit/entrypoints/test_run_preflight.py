"""FIX-R2-03: a forms-on run needs MODEL_FORM before any search, graph or LLM construction (D5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.entrypoints import app
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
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
    monkeypatch.setattr(OllamaLLMAdapter, "invoke", counting_invoke)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "")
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
