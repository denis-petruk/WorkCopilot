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
from patchright.async_api import Error as BrowserError

from job_automation.benchmarks.forms import HtmlPage, make_pair
from job_automation.entrypoints import _job_search, app
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.application.service import ApplyResult, FormError
from job_automation.forms.domain.page import FormField, PageSnapshot
from job_automation.forms.ports import PageError
from job_automation.infrastructure.browser.chrome_page import ChromePage
from job_automation.jobs.application.pipeline import PipelinePorts, RunReport, run_pipeline
from job_automation.tailoring.application.service import Delivery
from job_automation.tailoring.domain.documents import Document, DocumentPair
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _sync
from tests.support.pipeline_fakes import _Fakes, posting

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
    form = _job_search._pipeline_form(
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
    expected = status if status == "revision_limit" else f"{status}:ACCOUNT_REQUIRED"
    assert report.form_status == "parked" and report.form_reasons[0] == expected


@pytest.mark.parametrize("answer", ["c", None])
def test_run_never_submits_without_yes(
    answer: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # E2E-01
    rig = _Rig(tmp_path)
    rig.service.review = _job_search._terminal_final_review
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
        raise BrowserError("Target closed")

    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(fakes, forms, _Opened(object(), log))
    assert (report.stopped, report.last_step, fakes.recorded) == ("error", "form", [])
    assert "FormError: form:browser:Error" in report.error and "Target closed" not in report.error
    assert log[-1] == {"closed": True}
    failing = _Opened(object(), [], fail=BrowserError("launch"))
    again = _run(_Fakes([posting("good")]), forms, failing)
    assert again.stopped == "error" and "form:browser:Error" in again.error and "launch" not in again.error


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

    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    monkeypatch.setattr(_job_search, "run_pipeline", run)
    monkeypatch.setattr(_job_search, "AppSettings", lambda: SETTINGS)
    assert app.main(["run", "--no-form", "--title", "Dev", "--location", "CA"]) == 0
    assert seen["form"] is None
    assert json.loads(capsys.readouterr().out)["stopped"] == "after_tailoring"


def test_run_builds_the_form_stage_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(_job_search, "build_pipeline_ports", lambda s, *, title, location: _Fakes([]).ports())
    stage = (SimpleNamespace(service=None), SimpleNamespace(service=None))
    monkeypatch.setattr(_job_search, "build_run_form_stage", lambda settings, *, pause, review, pronouns=None: stage)

    async def run(ports: PipelinePorts, **limits: float) -> RunReport:
        seen["form"] = ports.form
        return RunReport.model_validate(
            {"run_id": "run-1", "last_step": "form", "stopped": "after_form", "next_step": "n"}
        )

    monkeypatch.setattr(_job_search, "run_pipeline", run)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "synthetic-form")  # scope 3: preflight needs a form model
    assert app.main(["run", "--title", "Dev", "--location", "CA"]) == 0  # after_form is a normal end
    assert callable(seen["form"])


def test_patchright_snapshot_retries_after_navigation_redirect() -> None:
    calls: list[str] = []

    class _RedirectingPage:
        async def evaluate(self, script: str) -> dict[str, Any]:
            calls.append("evaluate")
            if len(calls) == 1:
                raise BrowserError(
                    "Page.evaluate: Execution context was destroyed, most likely because of a navigation"
                )
            return {"fields": [], "markers": [], "frames": [], "buttons": ["Submit"], "auth": False}

        async def wait_for_load_state(self, state: str, *, timeout: int = 5_000) -> None:
            calls.append(f"wait:{state}")

    snap = asyncio.run(ChromePage(_RedirectingPage()).snapshot())  # type: ignore[arg-type]
    assert snap.final is True and calls == ["evaluate", "wait:load", "evaluate"]


@_sync
async def test_fill_page_fills_newly_mounted_known_field(tmp_path: Path) -> None:  # PR-05
    rig = _Rig(tmp_path)
    first = PageSnapshot(fields=(FormField(id="f0", label="First name", kind="text", required=True),), final=True)
    second = PageSnapshot(
        fields=(
            FormField(id="f0", label="First name", kind="text", required=True, value="Pat"),
            FormField(id="f1", label="Email address\u00a0*", kind="text", required=True, value=""),
        ),
        final=True,
    )
    filled: dict[str, str] = {}

    class _DynamicPage:
        def __init__(self) -> None:
            self.snaps = 0

        async def snapshot(self) -> PageSnapshot:
            self.snaps += 1
            if self.snaps == 1:
                return first
            if self.snaps == 2:
                return second
            return PageSnapshot(
                fields=(
                    FormField(id="f0", label="First name", kind="text", required=True, value=filled.get("f0", "")),
                    FormField(
                        id="f1",
                        label="Email address\u00a0*",
                        kind="text",
                        required=True,
                        value=filled.get("f1", ""),
                    ),
                ),
                final=True,
            )

        async def fill(self, field_id: str, value: str) -> None:
            filled[field_id] = value

    route = await rig.service.fill_page(rig.job, _DynamicPage())  # type: ignore[arg-type]
    assert route.route == "continue" and filled["f1"] == rig.candidate.personal_info.email


def _browser_error_text(message: str) -> str:
    async def apply(*args: Any, **kwargs: Any) -> ApplyResult:
        raise BrowserError(message)

    forms = SimpleNamespace(service=SimpleNamespace(apply=apply))
    report = _run(_Fakes([posting("good")]), forms, _Opened(object(), []))
    assert report.stopped == "error"
    return report.error


def test_form_browser_error_appends_sanitized_first_line() -> None:  # CR1-4: value change, now code only
    text = _browser_error_text("goto https://x.test/a?id=1#top failed\nCall log:")
    assert "FormError: form:browser:Error" in text
    assert "goto" not in text and "Call log" not in text and "id=1" not in text


def test_form_browser_error_suffix_capped_at_160() -> None:  # CR1-4: value change, no vendor suffix at all
    text = _browser_error_text("x" * 500)
    assert "FormError: form:browser:Error" in text
    assert "xxx" not in text and len(text) < 160
    assert "token" not in _browser_error_text("open https://u:token@x.test/p now")


def test_patchright_snapshot_unreachable_after_retries_exhausted() -> None:  # PR-05
    calls: list[str] = []

    class _Page:
        async def evaluate(self, script: str) -> dict[str, Any]:
            calls.append("evaluate")
            raise BrowserError("Execution context was destroyed")

        async def wait_for_load_state(self, state: str, *, timeout: int = 5_000) -> None:
            calls.append("wait")

    with pytest.raises(PageError, match="browser_error:snapshot"):  # scope 1: PageError, no vendor text
        asyncio.run(ChromePage(_Page()).snapshot())  # type: ignore[arg-type]
    assert calls.count("evaluate") == 4 and calls.count("wait") == 3


def test_patchright_snapshot_non_transient_error_not_retried() -> None:
    calls: list[str] = []

    class _Page:
        async def evaluate(self, script: str) -> dict[str, Any]:
            calls.append("evaluate")
            raise BrowserError("Target closed")

    with pytest.raises(PageError, match="target_closed:snapshot"):  # scope 1: PageError, no vendor text
        asyncio.run(ChromePage(_Page()).snapshot())  # type: ignore[arg-type]
    assert calls == ["evaluate"]


@_sync
async def test_form_skips_refill_when_value_already_matches(tmp_path: Path) -> None:  # PR-05
    rig = _Rig(tmp_path)
    info = rig.candidate.personal_info
    f0 = FormField(id="f0", label="First name", kind="text", required=True, value=info.first_name or "")
    late = FormField(id="f1", label="Email address", kind="text", required=True, value=info.email or "")
    filled: list[str] = []

    class _Page:
        snaps = 0

        async def snapshot(self) -> PageSnapshot:
            self.snaps += 1
            return PageSnapshot(fields=(f0,) if self.snaps == 1 else (f0, late), final=True)

        async def fill(self, field_id: str, value: str) -> None:
            filled.append(field_id)

    page = _Page()
    await rig.service.fill_page(rig.job, page)  # type: ignore[arg-type]
    assert page.snaps == 2 and filled == []


def test_form_browser_error_has_no_cause_or_context(monkeypatch: pytest.MonkeyPatch) -> None:  # CR1-4
    import traceback

    seen: dict[str, Any] = {}

    def fake_stage(**kwargs: Any) -> Any:
        seen.update(kwargs)

    monkeypatch.setattr(_job_search, "form_stage", fake_stage)
    forms = SimpleNamespace(service=SimpleNamespace())
    base = _Fakes([posting("good")]).ports()
    _job_search._pipeline_form(
        SETTINGS, base, forms=forms, documents=_documents(),  # type: ignore[arg-type]
        open_page=_Opened(object(), [], fail=BrowserError("secret-vendor-text")),
    )
    job = SimpleNamespace(job_id="j")
    pair = SimpleNamespace(resume=SimpleNamespace(text="t"))
    monkeypatch.setattr(_job_search, "document_files", lambda *a, **k: {})

    async def go() -> None:
        async with seen["open_page"](job, "k", pair):
            pass

    with pytest.raises(FormError) as info:
        asyncio.run(go())
    rendered = str(info.value) + "".join(traceback.format_exception(info.value))
    assert "secret-vendor-text" not in rendered
    assert info.value.__cause__ is None and info.value.__context__ is None
