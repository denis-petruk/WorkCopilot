"""Offline checks for the public board path, from CLI selection to sanitized postings."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.jobs.application.pipeline import GREENHOUSE_CANDIDATE_LIMIT, PipelinePorts, posting_key
from job_automation.jobs.domain.models import Job, JobModel, ProviderPosting, SkillReq
from job_automation.jobs.ports import JobChunks, SearchQuery
from tests.support.pipeline_fakes import _Auth


def _job(number: int, location: str = "Remote - Canada", **changes: object) -> dict[str, object]:
    return {
        "id": number,
        "internal_job_id": 504,
        "title": "Senior Software Engineer",
        "company_name": "Example Inc.",
        "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{number}?utm_source=ignore",
        "location": {"name": location},
        "content": "&lt;p&gt;Build tools.&lt;/p&gt;&lt;script&gt;ignored&lt;/script&gt; hr@example.com",
        **changes,
    }


def _query(**changes: object) -> SearchQuery:
    return SearchQuery.model_validate({
        "query_ordinal": 0,
        "title": "Software Engineer",
        "country_code": "CA",
        "work_mode": "remote",
        "providers": ("greenhouse",),
        "greenhouse_board": "example",
        **changes,
    })


def test_board_filters_before_paging_and_never_follows_external_urls() -> None:
    requests: list[httpx.Request] = []

    def board(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"jobs": [
            _job(1, "San Francisco, CA (Remote)"),
            _job(2, title="Designer"),
            _job(3, absolute_url="https://job-boards.greenhouse.io.evil.invalid/example/jobs/3"),
            _job(4, internal_job_id=None),
            _job(5, absolute_url="https://job-boards.greenhouse.io/other/jobs/5"),
            _job(6), _job(6), _job(7, "Canada (Remote)"),
            _job(8, "Toronto, Ontario, Canada"),
        ]})

    adapter = GreenhouseAdapter(transport=httpx.MockTransport(board), page_size=1)
    first = asyncio.run(adapter.search(_query()))
    second = asyncio.run(adapter.search(_query(offset=1)))
    assert asyncio.run(adapter.search(_query(offset=2))).postings == ()
    assert [r.method for r in requests] == ["GET"]
    assert str(requests[0].url) == "https://boards-api.greenhouse.io/v1/boards/example/jobs?content=true"
    assert len(first.postings) == len(second.postings) == 1
    a, b = first.postings[0], second.postings[0]
    assert a.apply_url == a.alias.url == "https://job-boards.greenhouse.io/example/jobs/6"
    assert b.apply_url == "https://job-boards.greenhouse.io/example/jobs/7"
    assert a.alias.source.provider == "greenhouse" and posting_key(a) != posting_key(b)
    assert a.facts.company == "Example Inc." and a.facts.remote_country_codes == ("CA",)
    assert a.description and "Build tools." in a.description
    assert not any(s in a.description for s in ("<p>", "ignored", "hr@example.com"))
    local = asyncio.run(adapter.search(_query(city="Toronto", region="ON", work_mode="onsite")))
    assert [p.apply_url for p in local.postings] == ["https://job-boards.greenhouse.io/example/jobs/8"]


@pytest.mark.parametrize(("status", "expected"), [(429, "rate_limited"), (302, "bad_response"), (200, "bad_response")])
def test_bad_board_response_is_not_reported_as_a_successful_empty_search(status: int, expected: str) -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(status, headers={"Location": "https://invalid.example/"}, json={"jobs": None})
    )
    result = asyncio.run(GreenhouseAdapter(transport=transport).search(_query()))
    assert not result.postings and result.coverage[0].status == expected


def test_cli_board_query_survives_restart_without_new_search_inputs(tmp_path: Path) -> None:
    cli = app.build_parser().parse_args([
        "run", "--greenhouse-board", "example", "--title", "Software Engineer",
        "--location", "CA", "--form-site", "greenhouse", "--no-submit",
    ])
    settings = AppSettings(app_data_root=tmp_path / "board")
    ports = bootstrap.build_pipeline_ports(
        settings, title=cli.title, location=cli.location, greenhouse_board=cli.greenhouse_board, no_submit=cli.no_submit
    )
    try:
        assert ports.query == _query()
        assert ports.run_max_postings == 1 and ports.no_submit
        ports.write("", "report.json", {})
    finally:
        ports.close()
    restored = bootstrap.build_pipeline_ports(settings, title="", location="", run_id=ports.run_id, no_submit=True)
    try:
        assert restored.query == ports.query
    finally:
        restored.close()
    with pytest.raises(ValueError):
        bootstrap.build_pipeline_ports(settings, title=cli.title, location=cli.location, greenhouse_board="../escape")


def test_multiple_boards_interleave_and_keep_healthy_results_when_one_is_unavailable() -> None:
    requests: list[str] = []

    def board(request: httpx.Request) -> httpx.Response:
        token = request.url.path.split("/")[-2]
        requests.append(token)
        if token == "offline":
            return httpx.Response(503)
        jobs = [
            _job(n, "Remote (Canada)", title="Software Developer",
                 absolute_url=f"https://job-boards.greenhouse.io/{token}/jobs/{n}")
            for n in (1, 2)
        ]
        return httpx.Response(200, json={"jobs": jobs})

    adapter = GreenhouseAdapter(transport=httpx.MockTransport(board), page_size=2)
    result = asyncio.run(adapter.search(_query(greenhouse_board="example,offline,other,other")))
    assert sorted(requests) == ["example", "offline", "other"]
    assert [p.alias.source.provider_job_id for p in result.postings] == ["example:1", "other:1"]
    assert result.coverage[1].status == "unavailable"
    with pytest.raises(ValueError):
        _query(greenhouse_board="first,second,third,fourth,fifth,sixth")


@pytest.mark.parametrize(
    ("statuses", "jobs", "expected_issue"),
    [
        ((200, 200), ([], [_job(1, title="Analyst")]), None),
        ((200, 429), ([], []), "rate_limited"),
        ((200, 200), ([], [{"id": 1, "title": "Software Engineer"}]), "coverage_unknown"),
        ((200, 200), ([], [_job(2, absolute_url="https://example.com/job")]), "coverage_unknown"),
    ],
)
def test_pipeline_distinguishes_empty_search_from_incomplete_board_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    statuses: tuple[int, int],
    jobs: tuple[list[object], list[object]],
    expected_issue: str | None,
) -> None:
    async def response(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        board_index = 0 if "/example/" in request.url.path else 1
        return httpx.Response(statuses[board_index], json={"jobs": jobs[board_index]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", response)
    ports = bootstrap.build_pipeline_ports(
        AppSettings(app_data_root=tmp_path / "board"),
        title="Software Engineer", location="CA", greenhouse_board="example,other",
    )
    async def search() -> tuple[ProviderPosting, ...]:
        return tuple(await ports.search(ports.query))

    try:
        if expected_issue:
            with pytest.raises(ValueError, match=f"run:greenhouse_search_incomplete:{expected_issue}"):
                asyncio.run(search())
            assert expected_issue in capsys.readouterr().err
        else:
            assert asyncio.run(search()) == ()
            assert capsys.readouterr().err == ""
    finally:
        ports.close()


def test_cli_ranks_past_old_first_page_then_prepares_only_the_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    selected: list[Job] = []
    rated: list[str] = []
    reads: list[str] = []

    async def response(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        token = request.url.path.split("/")[-2]
        reads.append(token)
        if token == "offline":
            return httpx.Response(429)
        rows = [
            _job(number, content=(
                ("Python SQL" if number == 14 else "Python SQL Java" if number > 20 else "Python")
                + f" opportunity {number}"
            ))
            for number in range(1, 24)
        ] if token == "example" else [_job(30, absolute_url="https://job-boards.greenhouse.io/other/jobs/30")]
        return httpx.Response(200, json={"jobs": rows})

    class Extractor:
        async def extract(self, chunks: JobChunks) -> JobModel:
            rated.append(chunks.requirements)
            skills = tuple(skill for skill in ("Python", "SQL", "Java") if skill in chunks.requirements)
            return JobModel(required_skills=tuple(SkillReq(name=skill) for skill in skills or ("Python",)))

    async def tailor(job: Job) -> dict[str, str]:
        selected.append(job)
        return {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}

    def build(settings: AppSettings, **kwargs: Any) -> PipelinePorts:
        ports = bootstrap.build_pipeline_ports(settings, **kwargs)
        return replace(
            ports, ready=lambda: None, profile=None, background=None,
            evidence=lambda: (lambda qualification: True, (_Auth("CA"),)),
            chunk=lambda text: JobChunks(requirements=text), extractor=Extractor(), tailor=tailor,
        )

    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "run"))
    monkeypatch.setenv("JOB_AGENT_JOBSPY_MAX_REQUESTS", "1")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", response)
    monkeypatch.setattr(_job_search, "build_pipeline_ports", build)
    assert app.main([
        "run", "--greenhouse-board", "example,other,offline", "--title", "Software Engineer",
        "--location", "CA", "--form-site", "greenhouse", "--no-form",
    ]) == 0
    out, err = capsys.readouterr()
    summary = json.loads(out.splitlines()[-1])
    assert summary["counts"]["eligible"] == GREENHOUSE_CANDIDATE_LIMIT
    assert summary["counts"]["tailored"] == 1 and summary["counts"]["applied"] == 0
    assert rated.index("Python SQL opportunity 14") >= 10 and not any("Java" in text for text in rated)
    assert [job.apply_page for job in selected] == ["https://job-boards.greenhouse.io/example/jobs/14"]
    assert sorted(reads) == ["example", "offline", "other"] and "rate_limited" in err
