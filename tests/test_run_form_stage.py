"""``run`` continues from the tailored files into the form stage; nothing is submitted without a typed yes."""

from __future__ import annotations

import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from playwright.async_api import Error as PlaywrightError
from test_forms import _KNOWN, _field, _form, _Rig, _sync
from test_run_pipeline import _Fakes, posting

from job_automation import job_search_cli
from job_automation.benchmarks.forms import HtmlPage, make_pair
from job_automation.config import AppSettings
from job_automation.forms.service import ApplyResult
from job_automation.jobs.pipeline import PipelinePorts, RunReport, run_pipeline
from job_automation.tailoring.documents import Document, DocumentPair
from job_automation.tailoring.service import Delivery

SETTINGS = AppSettings(app_data_root=Path(tempfile.gettempdir()).resolve() / "app-data-for-form-stage-tests")


def _documents(status: Literal["handed_off", "revision_limit"] = "handed_off") -> Any:
    async def deliver(items: Any, review: Any, handoff: Any) -> list[Delivery]:
        job_id = items[0][0].job_id
        resume = Document(kind="resume", revision=1, text="# Pat Doe\n## Summary\nSynthetic.", flags=())
        letter = Document(kind="letter", revision=1, text="Synthetic letter.", flags=())
        return [Delivery(DocumentPair(job_id=job_id, resume=resume, letter=letter), status)]

    return SimpleNamespace(service=SimpleNamespace(deliver=deliver))


class _Opened:
    def __init__(self, page: Any, log: list[dict[str, Any]], *, fail: Exception | None = None) -> None:
        self.page, self.log, self.fail = page, log, fail

    def __call__(self, settings: AppSettings, job: Any, text: str, **extra: Any) -> _Opened:
        self.log.append(extra)
        return self

    async def __aenter__(self) -> tuple[Any, str]:
        if self.fail is not None:
            raise self.fail
        return self.page, str(self.log[-1].get("resume_pdf", ""))

    async def __aexit__(self, *exc: object) -> None:
        self.log.append({"closed": True})


def _run(fakes: _Fakes, forms: Any, opened: Any, documents: Any = None) -> RunReport:
    base = fakes.ports()
    form = job_search_cli._pipeline_form(
        SETTINGS, base, forms=forms, documents=documents or _documents(), open_page=opened
    )
    return asyncio.run(run_pipeline(replace(base, form=form), max_requests=3, backoff=0.0))


def test_run_hands_tailored_posting_to_form_stage() -> None:  # E2E-01
    fakes, calls, log = _Fakes([posting("good")]), [], []  # type: ignore[var-annotated]

    async def apply(job: Any, pair: Any, page: Any, path: str, letter: str | None = None) -> ApplyResult:
        calls.append((path, letter))
        return ApplyResult("applied")

    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(fakes, forms, _Opened(object(), log))
    key = report.postings[0].key
    folder = SETTINGS.app_data_root / "output" / "run-1" / key
    assert calls == [(str(folder / "resume.pdf"), str(folder / "letter.pdf"))]
    assert (report.stopped, report.form_status) == ("after_form", "applied")
    assert {n for k, n in fakes.files if k == key} >= {"resume.pdf", "letter.pdf", "resume.txt", "letter.txt"}
    assert fakes.recorded[-1][1:] == ("tailored", None) and log[-1] == {"closed": True}


@pytest.mark.parametrize("status", ["unconfirmed", "skipped", "blocked", "revision_limit"])
def test_other_statuses_are_parked_with_the_raw_status(status: str) -> None:
    fakes = _Fakes([posting("good")])

    async def apply(*args: Any, **kwargs: Any) -> ApplyResult:
        return ApplyResult(status, ("ACCOUNT_REQUIRED",))  # type: ignore[arg-type]

    documents = _documents("revision_limit") if status == "revision_limit" else None
    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(fakes, forms, _Opened(object(), []), documents)
    assert report.form_status == "parked" and report.form_reasons[0] == status
    assert job_search_cli._form_status("applied") == "applied" and job_search_cli._form_status("x") == "parked"


@pytest.mark.parametrize("answer", ["c", None])
def test_run_never_submits_without_yes(
    answer: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # E2E-01
    rig = _Rig(tmp_path)
    rig.service.review = job_search_cli._terminal_final_review
    page = HtmlPage([_form(*_KNOWN, final=True)])

    typed = iter([] if answer is None else [answer])  # after the typed answer, input ends (EOF)

    def read(prompt: str = "") -> str:
        try:
            return next(typed)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", read)
    fakes = _Fakes([posting("good")])
    forms = SimpleNamespace(service=rig.service)
    report = _run(fakes, forms, _Opened(page, []))
    assert page.clicks == 0 and report.form_status == "cancelled" and fakes.recorded == []
    assert not rig.repo.attempt(rig.job.job_id)


def test_form_browser_error_stops_unrecorded_and_closes() -> None:  # E2E-02
    fakes, log = _Fakes([posting("good")]), []  # type: ignore[var-annotated]

    async def apply(*args: Any, **kwargs: Any) -> ApplyResult:
        raise PlaywrightError("Target closed")

    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(fakes, forms, _Opened(object(), log))
    assert (report.stopped, report.last_step, fakes.recorded) == ("error", "form", [])
    assert "FormError: form:browser:Error" in report.error and log[-1] == {"closed": True}
    failing = _Opened(object(), [], fail=PlaywrightError("launch"))
    again = _run(_Fakes([posting("good")]), forms, failing)
    assert again.stopped == "error" and "form:browser:Error" in again.error


@_sync
async def test_letter_goes_to_the_cover_letter_field(tmp_path: Path) -> None:  # E2E-01
    rig = _Rig(tmp_path)
    files = _field("cv", "Résumé / CV", typ="file") + _field("cl", "Cover letter", typ="file")
    page = HtmlPage([_form(files, *_KNOWN, final=True)])
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "/x/resume.pdf", "/x/letter.pdf")
    assert result.status == "applied"
    assert (page.values["cv"], page.values["cl"]) == ("resume.pdf", "letter.pdf")
    reversed_files = _field("cl", "Cover letter", typ="file") + _field("cv", "Resume", typ="file")
    other = HtmlPage([_form(reversed_files, *_KNOWN, final=True)])
    await rig.service.apply(rig.job, make_pair("job-0"), other, "/x/resume.pdf", "/x/letter.pdf")
    assert (other.values["cv"], other.values["cl"]) == ("resume.pdf", "letter.pdf")
    old = HtmlPage([_form(files, *_KNOWN, final=True)])
    await rig.service.apply(rig.job, make_pair("job-0"), old, "/x/resume.pdf")
    assert (old.values["cv"], "cl" in old.values) == ("resume.pdf", False)


def test_no_form_flag_stops_after_tailoring(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def build(settings: AppSettings, *, title: str, location: str) -> Any:
        return _Fakes([posting("good")]).ports()

    async def run(ports: PipelinePorts, **limits: float) -> RunReport:
        seen["form"] = ports.form
        return RunReport.model_validate(
            {"run_id": "run-1", "last_step": "tailored", "stopped": "after_tailoring", "next_step": "n"}
        )

    monkeypatch.setattr(job_search_cli, "build_pipeline_ports", build)
    monkeypatch.setattr(job_search_cli, "run_pipeline", run)
    monkeypatch.setattr(job_search_cli, "AppSettings", lambda: SETTINGS)
    assert job_search_cli.main(["run", "--no-form", "--title", "Dev", "--location", "CA"]) == 0
    assert seen["form"] is None
    assert json.loads(capsys.readouterr().out)["stopped"] == "after_tailoring"


def test_run_builds_the_form_stage_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(job_search_cli, "build_pipeline_ports", lambda s, *, title, location: _Fakes([]).ports())
    stage = (SimpleNamespace(service=None), SimpleNamespace(service=None))
    monkeypatch.setattr(job_search_cli, "build_run_form_stage", lambda settings, *, pause, review: stage)

    async def run(ports: PipelinePorts, **limits: float) -> RunReport:
        seen["form"] = ports.form
        return RunReport.model_validate(
            {"run_id": "run-1", "last_step": "form", "stopped": "after_form", "next_step": "n"}
        )

    monkeypatch.setattr(job_search_cli, "run_pipeline", run)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))
    assert job_search_cli.main(["run", "--title", "Dev", "--location", "CA"]) == 0  # after_form is a normal end
    assert callable(seen["form"])
