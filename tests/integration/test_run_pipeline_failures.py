"""Pipeline failure rules: extractor, search and adapter errors."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.jobs.application.pipeline import PipelinePorts, run_pipeline
from job_automation.jobs.domain.models import JobModel
from job_automation.jobs.ports import BoardSearchResult, JobChunks, LookupCoverage
from job_automation.shared.llm import LLMError, LLMUnsupportedCapability
from tests.support.pipeline_fakes import QUERY, _Fakes, posting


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
    from job_automation.infrastructure.search.jobspy_adapter import JobSpyAdapter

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
