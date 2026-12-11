"""Synthetic tests for the stage-17 review fixes."""

from __future__ import annotations

import asyncio
import getpass
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from test_jd_page import _Launcher
from test_job_model_extractor import CHUNKS, _Port, payload
from test_run_pipeline import QUERY, _Fakes, posting

from job_automation import bootstrap, job_search_cli
from job_automation.config import AppSettings
from job_automation.infrastructure.browser import playwright_page
from job_automation.infrastructure.browser.jd_page import PlaywrightJDPage
from job_automation.infrastructure.browser.playwright_page import PlaywrightPage, _settle
from job_automation.infrastructure.credentials import KeyringStore
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor
from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.jobs.contracts import BoardSearchResult, LookupCoverage
from job_automation.jobs.pipeline import JobChunks, JobModel, PipelinePorts, run_pipeline
from job_automation.resolve.service import Question
from job_automation.shared import llm_trace
from job_automation.shared.errors import ExtractionInvalid, error_text
from job_automation.shared.llm import LLMContextOverflow, LLMError, LLMTimeout, LLMUnsupportedCapability
from job_automation.shared.llm_trace import Identity, RequestedOptions


def _identity(schema_id: str, prompt_id: str) -> Identity:
    return Identity(
        model_role="MODEL_EXTRACT",
        requested_model="qwen3:8b",
        prompt_id=prompt_id,  # type: ignore[arg-type]
        schema_id=schema_id,  # type: ignore[arg-type]
        requested_options=RequestedOptions(),
    )


def test_llm_trace_accepts_jobmodel() -> None:
    schema_id, prompt_id = llm_trace._SCHEMA_PROMPTS["JobModel"]
    assert (schema_id, prompt_id) == ("JobModel", "jobs.extract_requirements")
    assert _identity(schema_id, prompt_id).schema_id == "JobModel"


def test_llm_trace_unknown_schema_is_unregistered() -> None:
    assert "NoSuchSchema" not in llm_trace._SCHEMA_PROMPTS
    assert _identity("unregistered", "unregistered").schema_id == "unregistered"
    with pytest.raises(ValidationError):
        _identity("NoSuchSchema", "unregistered")


# --- S4: pipeline failure rule -------------------------------------------------------------------


@pytest.mark.parametrize("error", [LLMUnsupportedCapability("model_missing"), LLMError("unreachable")])
def test_llm_infra_error_stops_unrecorded(error: LLMError) -> None:
    fakes = _Fakes([posting("good")])
    closed: list[int] = []

    ports = replace(fakes.ports(), extractor=SimpleExtractor(error), close=lambda: closed.append(1))
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert (report.stopped, report.last_step, fakes.recorded, closed) == ("error", "extract", [], [1])
    assert type(error).__name__ in report.error


class SimpleExtractor:
    def __init__(self, error: LLMError) -> None:
        self.error = error

    async def extract(self, chunks: JobChunks) -> JobModel:
        raise self.error


def test_context_overflow_skips_as_extraction_invalid() -> None:
    port = _Port(payload())
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port, max_tokens=1500, context_limit=300).extract(CHUNKS))
    assert (error.value.code, port.requests) == ("context_overflow", [])
    port = _Port(error=LLMContextOverflow("too big"))
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert error.value.code == "context_overflow"


def test_extractor_reraises_timeout() -> None:
    for error in (LLMTimeout("slow"), LLMError("down")):
        with pytest.raises(type(error)):
            asyncio.run(LLMJobModelExtractor(_Port(error=error)).extract(CHUNKS))


def test_error_text_masks_url_and_email() -> None:
    text = error_text(RuntimeError("fail https://jobs.example.test/a?x=1 for me@example.test\nsecond line"))
    assert text == "RuntimeError: fail <url> for <email> second line"
    assert len(error_text(ValueError("x" * 500))) <= 200


# --- S5: one search adapter per run --------------------------------------------------------------


class _Adapter:
    made: list[_Adapter] = []
    next_result: BoardSearchResult

    def __init__(self, **kwargs: object) -> None:
        self.closed, self.last_error = 0, "RuntimeError: provider down"
        self.result = _Adapter.next_result
        _Adapter.made.append(self)

    async def search(self, request: object) -> BoardSearchResult:
        return self.result

    def close(self) -> None:
        self.closed += 1


def _coverage(status: str) -> tuple[LookupCoverage, ...]:
    return (LookupCoverage(query_ordinal=0, provider="indeed", status=status),)  # type: ignore[arg-type]


_COVERAGE = {"unavailable": _coverage("unavailable"), "exhausted": _coverage("exhausted_supported_search")}


async def _search(ports: PipelinePorts) -> tuple[object, ...]:
    return tuple(await ports.search(ports.query))


def _ports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PipelinePorts:
    _Adapter.made.clear()
    _Adapter.next_result = BoardSearchResult(postings=(), coverage=_COVERAGE["unavailable"])
    monkeypatch.setattr(bootstrap, "JobSpyAdapter", _Adapter)
    ports = bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path), title="Dev", location="CA")
    return replace(ports, ready=lambda: None)


def test_search_unavailable_stops_with_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _ports(tmp_path, monkeypatch)
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert (report.stopped, report.last_step) == ("error", "search")
    assert "run:search_unavailable:unavailable" in report.error
    written = json.loads((tmp_path / "output" / ports.run_id / "report.json").read_text(encoding="utf-8"))
    assert "run:search_unavailable" in written["error"]
    assert [a.closed for a in _Adapter.made] == [1]


def test_search_partial_postings_continue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ports = _ports(tmp_path, monkeypatch)
    found = (posting("good"),)

    _Adapter.next_result = BoardSearchResult(postings=found, coverage=_COVERAGE["unavailable"])
    assert asyncio.run(_search(ports)) == (found[0],)
    _Adapter.made[0].result = BoardSearchResult(postings=(), coverage=_COVERAGE["exhausted"])
    assert asyncio.run(_search(ports)) == ()
    assert len(_Adapter.made) == 1


def test_two_ports_same_second_distinct_run_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _ports(tmp_path, monkeypatch), _ports(tmp_path, monkeypatch)
    assert first.run_id != second.run_id and first.run_id.endswith("Z")
    monkeypatch.setattr(bootstrap, "utc_now", lambda: datetime(2026, 1, 1, 12, 0, 0, 5, tzinfo=UTC))
    clash = [bootstrap.build_pipeline_ports(AppSettings(app_data_root=tmp_path), title="Dev", location="CA")
             for _ in range(2)]
    clash[0].write("", "a.txt", "one")
    with pytest.raises(FileExistsError):
        clash[1].write("", "b.txt", "two")
    with pytest.raises(FileExistsError):
        private_directory(tmp_path / "output" / clash[0].run_id, exist_ok=False)


def test_adapter_failure_logged_and_message_in_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from job_automation.infrastructure.jobspy_adapter import JobSpyAdapter

    class _Boom:
        def run(self, request: object) -> object:
            raise RuntimeError("blocked https://example.test/x")

        def close(self) -> None:
            return None

    adapter = JobSpyAdapter(runner=_Boom())  # type: ignore[arg-type]
    result = asyncio.run(adapter.search(QUERY))
    assert [c.status for c in result.coverage] == ["unavailable"]
    assert adapter.last_error == "RuntimeError: blocked <url>"
    assert "jobspy:indeed:RuntimeError: blocked <url>" in capsys.readouterr().err
    ports = _ports(tmp_path, monkeypatch)
    _Adapter.made.clear()
    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0.0))
    assert "provider down" in report.error


# --- S6: browser waits, JD read narrowing, launch leak -------------------------------------------


JD_URL = "https://jobs.example.test/1"


@pytest.mark.parametrize("error", [ModuleNotFoundError("playwright"), RuntimeError("bug")])
def test_jd_launcher_import_error_propagates(error: Exception) -> None:
    class _Bad(_Launcher):
        async def launch(self, **kwargs: object) -> Any:
            raise error

    with pytest.raises(type(error)):
        asyncio.run(PlaywrightJDPage(launcher=_Bad()).read(JD_URL))


def test_jd_timeout_reads_status_zero(capsys: pytest.CaptureFixture[str]) -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    launcher = _Launcher()

    async def slow(url: str, **kwargs: object) -> None:
        raise PlaywrightTimeout("Timeout 30000ms exceeded")

    launcher.context.page.goto = slow  # type: ignore[method-assign]
    read = asyncio.run(PlaywrightJDPage(launcher=launcher, timeout_s=1).read(JD_URL))
    assert (read.status, read.blocks) == (0, ())
    assert launcher.context.closed
    assert "TimeoutError" in capsys.readouterr().err


def test_jd_read_logs_error_class(capsys: pytest.CaptureFixture[str]) -> None:
    asyncio.run(PlaywrightJDPage(launcher=_Launcher(fail=True)).read(JD_URL))
    assert capsys.readouterr().err.strip() == "jd_page:Error"


def test_settle_never_uses_networkidle() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    waits: list[tuple[str, float | None]] = []

    class _Page:
        async def wait_for_load_state(self, state: str, *, timeout: float | None = None) -> None:
            waits.append((state, timeout))
            if state == "networkidle":
                raise AssertionError("networkidle")
            raise PlaywrightTimeout("slow dom")

    asyncio.run(_settle(_Page()))  # type: ignore[arg-type]
    assert waits == [("domcontentloaded", 5_000)]


def test_launch_stops_runtime_when_context_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    class _Runtime:
        async def start(self) -> _Runtime:
            self.chromium = SimpleNamespace(launch_persistent_context=self._launch)
            return self

        async def _launch(self, *_: object, **__: object) -> object:
            raise RuntimeError("profile locked")

        async def stop(self) -> None:
            events.append("runtime")

    monkeypatch.setattr(playwright_page, "async_playwright", _Runtime)
    with pytest.raises(RuntimeError, match="profile locked"):
        asyncio.run(PlaywrightPage.launch(JD_URL, Path("profile")))
    assert events == ["runtime"]


# --- S10: CLI prompts and public names -----------------------------------------------------------


def test_tailor_builds_no_jobspy_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))

    def forbidden(**kwargs: object) -> None:
        raise AssertionError("JobSpy adapter built")

    monkeypatch.setattr(bootstrap, "JobSpyAdapter", forbidden)
    assert job_search_cli.main(["tailor"]) == 1  # no saved search: a typed error, after the container was built
    assert "NoPreferencesError" in capsys.readouterr().err
    with pytest.raises(RuntimeError, match="tailor:search_unused"):
        asyncio.run(job_search_cli._NoSearch().search(QUERY))


def test_setup_ask_loops_and_eof_cancels(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter(["maybe", "", "Y"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert job_search_cli._setup_ask(Question("profile", "Authorized to work in France?")) == "y"
    canada = iter([""])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(canada))
    assert job_search_cli._setup_ask(Question("profile", "Will you require sponsorship in Canada?")) == "n"

    def eof(prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    with pytest.raises(EOFError):
        job_search_cli._setup_ask(Question("profile", "Authorized to work in France?"))


def test_terminal_pause_uses_given_user(monkeypatch: pytest.MonkeyPatch) -> None:
    stored: dict[str, str] = {}
    prompts: list[str] = []

    def secret(prompt: str) -> str:
        prompts.append(prompt)
        return "app-password"

    monkeypatch.setattr(getpass, "getpass", secret)
    monkeypatch.setattr(KeyringStore, "set", lambda self, key, value: stored.__setitem__(key, value))
    assert asyncio.run(job_search_cli._terminal_pause("MAIL_AUTHORIZATION", user="me@example.test")) is True
    assert stored == {"job-automation:mail:me@example.test": "app-password"} and "me@example.test" in prompts[0]


def test_terminal_pause_empty_user_cancels(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stored: dict[str, str] = {}
    monkeypatch.setattr(KeyringStore, "set", lambda self, key, value: stored.__setitem__(key, value))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: pytest.fail("asked for a password"))
    assert asyncio.run(job_search_cli._terminal_pause("MAIL_AUTHORIZATION", user="")) is False
    assert stored == {} and "mail:user_missing" in capsys.readouterr().err


def test_public_names_and_cached_count() -> None:
    assert job_search_cli.ROLES == ("MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM")
    assert callable(job_search_cli.run_payload)
    from job_automation import intake_cli
    from job_automation.jobs.service import JobSearchService

    assert callable(intake_cli.read_file) and callable(JobSearchService.cached_count)
