"""Offline checks for the one-PDF Greenhouse path."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from job_automation.candidate.domain.models import Candidate
from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import PipelinePorts, TailoredPosting
from job_automation.jobs.domain.models import Job
from job_automation.shared.errors import StaleRevisionError
from tests.entrypoints.test_terminal_app import _FakeExtractPort
from tests.support.forms_rig import _KNOWN, _form, _Rig
from tests.support.html_page import HtmlPage
from tests.support.pipeline_fakes import FULL, _Auth, _Fakes, posting
from tests.support.sample_data import make_pair


def _block(*args: Any, **kwargs: Any) -> None:
    raise AssertionError("unexpected side effect")


def _load(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, candidate: Candidate) -> Path:
    path = tmp_path / "Example Resume.PDF"
    path.write_bytes(b"%PDF-1.5")
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")  # the local-model start path (the default is nvidia)
    monkeypatch.setenv("JOB_AGENT_OLLAMA_HOST", "http://127.0.0.1:11434")
    monkeypatch.setenv("JOB_AGENT_MODEL_EXTRACT", "local:test")
    monkeypatch.setenv("JOB_AGENT_GREENHOUSE_BOARDS", "example")
    monkeypatch.setattr(_job_search, "build_run_form_stage", _block)
    monkeypatch.setattr(app, "_active_candidate", lambda _: None)

    def load(settings: AppSettings, resume_path: Path, **_: object) -> Candidate:
        assert resume_path == path
        return candidate

    monkeypatch.setattr(app, "load_resume", load)
    return path


def test_start_unknown_country_is_scored_as_a_draft_not_eligible(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    candidate = Candidate.model_validate({
        "candidate_id": "test",
        "personal_info": {"location": {"country": "Canada"}},
        "employment": [{"employment_id": "e", "company": "Example", "positions": [
            {"position_id": "p1", "title": "Student", "start_date": "2017", "end_date": "2020", "is_current": False},
            {"position_id": "p2", "title": "Senior Software Engineer", "start_date": "2020", "is_current": True},
        ]}],
    })
    path = _load(monkeypatch, tmp_path, candidate)
    posts = [
        posting(name, desc).model_copy(update={"apply_url": f"https://job-boards.greenhouse.io/example/jobs/{i}"})
        for i, (name, desc) in enumerate([("other", FULL + " match-fail"), ("match", FULL)], 1)
    ]
    fake = _Fakes(posts)

    def build(settings: AppSettings, *, title: str, location: str, **inputs: Any) -> PipelinePorts:
        assert title == "Software Engineer" and location == "CA"
        assert settings.model_writer == settings.model_form == "local:test"
        assert inputs == {"form_sites": frozenset({"greenhouse"}), "greenhouse_board": "example", "no_submit": True}
        return replace(
            fake.ports(), query=bootstrap._pipeline_query(title, location, "example"), no_submit=True,
            evidence=lambda: (lambda _: True, ()), form_sites=inputs["form_sites"],
        )

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    assert app.main(["start", str(path)]) == 0
    output = capsys.readouterr().out
    assert "provisional" in output.lower() and "Example Resume" not in output
    counts = json.loads(output.splitlines()[-1])["counts"]
    assert counts["tailored"] == 1 and counts["eligible"] == counts["applied"] == 0
    assert len(fake.tailored) == 1 and not fake.recorded
    assert all(data["route"] == "skip" for (_, name), data in fake.files.items() if name == "match.json")


@pytest.mark.parametrize("denied,skills", [(True, True), (False, False)])
def test_start_does_not_draft_disqualified_posts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, denied: bool, skills: bool
) -> None:
    path = _load(monkeypatch, tmp_path, Candidate(candidate_id="test"))
    fake = _Fakes([posting("post").model_copy(update={"apply_url": "https://job-boards.greenhouse.io/example/jobs/1"})])

    def build(settings: AppSettings, *, title: str, location: str, **inputs: Any) -> PipelinePorts:
        assert title == "*" and location == "CA"
        return replace(
            fake.ports(), query=bootstrap._pipeline_query(title, location, "example"), no_submit=True,
            evidence=lambda: (lambda _: skills, (_Auth("CA", False),) if denied else ()),
        )

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    assert app.main(["start", str(path)]) == 0
    assert fake.extracted and not fake.tailored


def test_drop_pdf_preserves_case_and_uses_configured_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _load(monkeypatch, tmp_path, Candidate.model_validate({
        "candidate_id": "test",
        "application_profile": {"work_authorizations": [{
            "country_code": "US", "authorized": True, "requires_sponsorship": False,
            "confirmed_at": "2025-01-01T00:00:00Z",
        }]},
    }))
    monkeypatch.setenv("JOB_AGENT_RUN_TITLE", "Platform Engineer")
    monkeypatch.setenv("JOB_AGENT_RUN_LOCATION", "US")
    seen: list[str] = []

    def run(args: Any, **kwargs: Any) -> int:
        assert args.action == "run" and args.no_submit and not args.no_form
        assert args.location == "US" and args.form_site == ["greenhouse"] and args.greenhouse_board == "example"
        seen.append(args.title)
        return 0

    monkeypatch.setattr(_job_search, "run", run)
    answers = iter([f"'{path}'", "q"])
    assert app.run_terminal_app(reader=lambda _: next(answers)) == 0
    assert seen == ["Platform Engineer"]


def test_start_without_board_setting_searches_the_catalog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _load(monkeypatch, tmp_path, Candidate(candidate_id="test"))
    monkeypatch.delenv("JOB_AGENT_GREENHOUSE_BOARDS")
    seen: list[str | None] = []

    def run(args: Any, **kwargs: Any) -> int:
        seen.append(args.greenhouse_board)
        return 0

    monkeypatch.setattr(_job_search, "run", run)
    assert app.main(["start", str(path)]) == 0
    assert seen == [None]  # no --greenhouse-board flag: the run resolves the catalog itself


@pytest.mark.parametrize("key,value", [
    ("OLLAMA_HOST", "https://example.test"),
    ("OLLAMA_HOST", "http://127.0.0.1:11434@example.test"),
    ("MODEL_FORM", "example:cloud"),
    ("MODEL_WRITER", "example-cloud:large"),
])
def test_start_rejects_remote_models_before_loading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _load(monkeypatch, tmp_path, Candidate(candidate_id="test"))
    monkeypatch.setenv(f"JOB_AGENT_{key}", value)
    monkeypatch.setattr(app, "load_resume", _block)
    assert app.main(["start", str(path)]) == 2
    error = capsys.readouterr().err
    assert "local" in error and value not in error


def test_public_start_pins_profile_and_disables_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data", llm_provider="ollama").for_public_start()
    resume = tmp_path / "sample.txt"
    resume.write_text("Alex Rivera\nalex@example.test\nSkills: Python")
    initial = app.load_resume(settings, resume, llm_port=_FakeExtractPort())
    settings.pin_candidate(initial.candidate_id, initial.revision)
    monkeypatch.setattr(bootstrap, "KeyringStore", _block)
    pipeline = bootstrap.build_pipeline_ports(settings, title="Engineer", location="CA", greenhouse_board="example")
    try:
        forms, writer = bootstrap.build_run_form_stage(
            settings, pause=_pause, review=_job_search._terminal_final_review
        )
        assert forms.service.account is None and pipeline.resolver is None and pipeline.checkpointer is None
        assert pipeline.ready() is None and forms.service.candidate() == initial
        resume.write_text("Alex Rivera\nalex@example.test\nSkills: Python, SQL")
        updated = app.load_resume(settings, resume, llm_port=_FakeExtractPort())
        assert updated.revision > initial.revision
        for read in (pipeline.ready, pipeline.evidence, writer.service.candidate, forms.service.candidate):
            with pytest.raises(StaleRevisionError):
                read()
    finally:
        pipeline.close()


async def _pause(reason: str) -> bool:
    raise AssertionError(reason)


def test_public_start_model_transport(tmp_path: Path) -> None:
    settings = AppSettings(
        app_data_root=tmp_path / "data", llm_provider="ollama", ollama_host="http://localhost:11434"
    ).for_public_start()
    for role in _job_search.ROLES:
        adapter = bootstrap._ollama(settings, role)
        options = adapter._chat_ollama_kwargs(
            adapter.model_name(), num_ctx=128, num_predict=30, temperature=0, keep_alive="5m", timeout_s=5,
            reasoning=False,
        )
        assert options["base_url"] == "http://127.0.0.1:11434"
        assert not options["client_kwargs"]["follow_redirects"] and not options["client_kwargs"]["trust_env"]


@pytest.mark.parametrize("close", [False, True])
def test_start_human_verification_same_session_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], close: bool
) -> None:
    candidate = Candidate.model_validate({
        "candidate_id": "test",
        "application_profile": {"work_authorizations": [{
            "country_code": "CA", "authorized": True, "requires_sponsorship": False,
            "confirmed_at": "2025-01-01T00:00:00Z",
        }]},
    })
    path = _load(monkeypatch, tmp_path, candidate)
    rig = _Rig(tmp_path, with_prompt=False)
    rig.service.account = None
    fake = _Fakes([posting("test").model_copy(update={"apply_url": "https://job-boards.greenhouse.io/example/jobs/1"})])
    page = HtmlPage(['<div class="g-recaptcha"></div>', _form(*_KNOWN, final=True)])
    events: list[str] = []

    async def tailor(job: Job) -> TailoredPosting:
        pair = make_pair(job.job_id)
        files = {"resume.txt": pair.resume.text, "letter.txt": pair.letter.text}
        return TailoredPosting(files, (), (), "passed", (), 0, pair=pair)

    def build(settings: AppSettings, *, title: str, location: str, **inputs: Any) -> PipelinePorts:
        assert settings.expected_candidate == ("test", 0)
        return replace(
            fake.ports(), query=bootstrap._pipeline_query(title, location, "example"),
            no_submit=inputs["no_submit"], tailor=tailor,
        )

    def stage(settings: AppSettings, **kwargs: Any) -> tuple[bootstrap.FormsContainer, bootstrap.TailoringContainer]:
        assert kwargs["pronouns"] is None
        database = SQLiteDatabase(settings.app_data_root / "application.db")
        forms = bootstrap.FormsContainer(rig.service, rig.gate, rig.repo)
        return forms, bootstrap.build_tailoring_container(settings, database)

    @asynccontextmanager
    async def browser(*args: Any, **kwargs: Any) -> AsyncIterator[tuple[PagePort, str]]:
        events.append("open")
        yield page, "example.pdf"
        events.append("close")

    async def human(reason: str, *, user: str) -> bool:
        assert not page.filled and not page.clicks
        events.append(reason)
        if close:
            raise KeyboardInterrupt
        page.index = 1  # Synthetic page changed by the human, not by the program.
        return True

    def handoff() -> None:
        assert page.filled and not page.clicks and not page.auth_calls
        events.append("manual")

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "build_run_form_stage", stage)
    monkeypatch.setattr(_job_search, "_browser", browser)
    monkeypatch.setattr(_job_search, "_terminal_pause", human)
    monkeypatch.setattr(_job_search, "_manual_handoff", handoff)
    monkeypatch.setattr(_job_search, "_terminal_review", _block)
    assert app.main(["start", str(path)]) == 0
    assert events == ["open", "CAPTCHA", *(["manual"] if not close else []), "close"]
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert "run --resume" not in report["next_step"] and not page.clicks
    assert report["stopped"] == ("paused" if close else "after_form")
