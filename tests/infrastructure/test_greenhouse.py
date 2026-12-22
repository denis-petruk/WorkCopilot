"""Offline checks for the public board path, from CLI selection to sanitized postings."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.search import greenhouse
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.storage.board_catalog import SQLiteBoardCatalog
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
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


async def _no_sleep(seconds: float) -> None:
    return None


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
    pages = [asyncio.run(adapter.search(_query(offset=n))).postings for n in range(5)]
    assert [r.method for r in requests] == ["GET"]
    assert str(requests[0].url) == "https://boards-api.greenhouse.io/v1/boards/example/jobs"
    # an employer-domain link is replaced by the hosted page; a country search also keeps onsite Toronto
    hosted = "https://job-boards.greenhouse.io/"
    assert [page[0].apply_url for page in pages if page] == [
        f"{hosted}embed/job_app?for=example&token=3", *(f"{hosted}example/jobs/{n}" for n in (6, 7, 8))
    ]
    a, b = pages[1][0], pages[2][0]
    assert a.apply_url == a.alias.url
    assert a.alias.source.provider == "greenhouse" and posting_key(a) != posting_key(b)
    assert a.facts.company == "Example Inc." and a.facts.remote_country_codes == ("CA",)
    assert a.description and "Build tools." in a.description
    assert not any(s in a.description for s in ("<p>", "ignored", "hr@example.com"))
    local = asyncio.run(adapter.search(_query(city="Toronto", region="ON", work_mode="onsite")))
    assert [p.apply_url for p in local.postings] == ["https://job-boards.greenhouse.io/example/jobs/8"]


@pytest.mark.parametrize(
    ("status", "expected", "tries"), [(429, "rate_limited", 3), (302, "bad_response", 1), (200, "bad_response", 1)]
)
def test_bad_board_response_is_not_reported_as_a_successful_empty_search(
    status: int, expected: str, tries: int
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        headers = {"Location": "https://invalid.example/", "Retry-After": "0"}
        return httpx.Response(status, headers=headers, json={"jobs": None})

    result = asyncio.run(GreenhouseAdapter(transport=httpx.MockTransport(respond), sleep=_no_sleep).search(_query()))
    assert not result.postings and result.coverage[0].status == expected
    assert len(requests) == tries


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
            return httpx.Response(503, headers={"Retry-After": "0"})
        jobs = [
            _job(n, "Remote (Canada)", title="Software Developer",
                 absolute_url=f"https://job-boards.greenhouse.io/{token}/jobs/{n}")
            for n in (1, 2)
        ]
        return httpx.Response(200, json={"jobs": jobs})

    adapter = GreenhouseAdapter(transport=httpx.MockTransport(board), page_size=2, sleep=_no_sleep)
    result = asyncio.run(adapter.search(_query(greenhouse_board="example,offline,other,other")))
    assert sorted(requests) == ["example", "offline", "offline", "offline", "other"]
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
        ((200, 200), ([], [_job(2, absolute_url="https://job-boards.greenhouse.io/zzz/jobs/2")]), "coverage_unknown"),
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
        return httpx.Response(statuses[board_index], headers={"Retry-After": "0"}, json={"jobs": jobs[board_index]})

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
            return httpx.Response(429, headers={"Retry-After": "0"})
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
    monkeypatch.setenv("JOB_AGENT_SEARCH_MAX_REQUESTS", "1")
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
    assert sorted(reads) == ["example", "offline", "offline", "offline", "other"] and "rate_limited" in err


# --- 45a: catalog mode, listing without content, bounded retries, lazy describe ------------------------------


def _listed(number: int, board: str, title: str = "Senior Software Engineer") -> dict[str, object]:
    row = _job(number, absolute_url=f"https://job-boards.greenhouse.io/{board}/jobs/{number}", title=title)
    del row["content"]
    return row


def _catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slugs: tuple[str, ...]) -> SQLiteBoardCatalog:
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    monkeypatch.setattr(greenhouse, "shipped_boards", lambda: slugs)  # synthetic seed, not the shipped list
    return SQLiteBoardCatalog(db)


class _Boards:
    """300 synthetic boards; every 25th lists one title+location survivor and one filtered row, no content."""

    def __init__(self, count: int = 300) -> None:
        self.slugs = tuple(f"board{n:03d}" for n in range(count))
        self.listings: list[str] = []
        self.details: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")  # "", v1, boards, slug, jobs[, id]
        if len(parts) == 6:
            self.details.append(str(request.url))
            return httpx.Response(200, json={"id": int(parts[5]), "content": "&lt;p&gt;Build tools.&lt;/p&gt;"})
        self.listings.append(str(request.url))
        index = self.slugs.index(parts[3])
        rows = [_listed(index * 10 + 1, parts[3]), _listed(index * 10 + 2, parts[3], title="Designer")]
        return httpx.Response(200, json={"jobs": rows if index % 25 == 0 else []})


def test_catalog_lists_each_active_board_once_without_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    boards = _Boards()
    catalog = _catalog(tmp_path, monkeypatch, boards.slugs)
    adapter = GreenhouseAdapter(transport=httpx.MockTransport(boards), catalog=catalog, page_size=50)
    result = asyncio.run(adapter.search(_query(greenhouse_board="*")))
    assert len(boards.listings) == 300 and len(set(boards.listings)) == 300
    assert not any("content" in url or "?" in url for url in boards.listings)
    assert boards.details == [] and len(result.postings) == 12
    assert all(p.description is None and p.description_issue == "deferred" for p in result.postings)
    assert {c.status for c in result.coverage} == {"exhausted_supported_search"}
    text = asyncio.run(adapter.describe(result.postings[0]))
    assert text == "Build tools." and boards.details == ["https://boards-api.greenhouse.io/v1/boards/board000/jobs/1"]
    assert adapter.stats().model_dump() == {"boards_listed": 300, "boards_failed": 0, "descriptions_fetched": 1}


def test_second_cycle_reuses_board_listing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    boards = _Boards()
    adapter = GreenhouseAdapter(
        transport=httpx.MockTransport(boards), catalog=_catalog(tmp_path, monkeypatch, boards.slugs), page_size=50
    )
    first = asyncio.run(adapter.search(_query(greenhouse_board="*")))
    second = asyncio.run(adapter.search(_query(greenhouse_board="*", title="Designer")))
    assert len(boards.listings) == 300
    assert {p.facts.title for p in first.postings} == {"Senior Software Engineer"}
    assert {p.facts.title for p in second.postings} == {"Designer"} and len(second.postings) == 12


def test_inline_content_row_never_triggers_detail() -> None:
    requests: list[str] = []

    def board(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(200, json={"jobs": [_job(1)]})

    adapter = GreenhouseAdapter(transport=httpx.MockTransport(board))
    posting = asyncio.run(adapter.search(_query())).postings[0]
    text = asyncio.run(adapter.describe(posting))
    assert isinstance(text, str) and "Build tools." in text and posting.description_issue is None
    assert requests == ["/v1/boards/example/jobs"]


def test_open_requests_never_exceed_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    boards = _Boards()
    open_now, peak = 0, 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal open_now, peak
        open_now += 1
        peak = max(peak, open_now)
        for _ in range(3):
            await asyncio.sleep(0)
        open_now -= 1
        return boards(request)

    catalog = _catalog(tmp_path, monkeypatch, boards.slugs)
    adapter = GreenhouseAdapter(transport=httpx.MockTransport(handle), catalog=catalog, concurrency=4)
    asyncio.run(adapter.search(_query(greenhouse_board="*")))
    assert len(boards.listings) == 300 and peak == 4


def _scripted(statuses: list[tuple[int, dict[str, str]]], requests: list[str]) -> httpx.MockTransport:
    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        status, headers = statuses.pop(0) if statuses else (200, {})
        return httpx.Response(status, headers=headers, json={"jobs": [_job(1)]} if status == 200 else {})

    return httpx.MockTransport(respond)


def test_429_with_retry_after_is_retried() -> None:
    sleeps: list[float] = []
    requests: list[str] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    transport = _scripted([(429, {"Retry-After": "2"})], requests)
    result = asyncio.run(GreenhouseAdapter(transport=transport, sleep=sleep).search(_query()))
    assert len(result.postings) == 1 and result.coverage[0].status == "exhausted_supported_search"
    assert sleeps == [2] and len(requests) == 2


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, [1.0, 2.0]),  # absent: bounded backoff
        ("99999", [10.0, 10.0]),  # capped
        ("-5", [1.0, 2.0]),  # negative: backoff
        ("soon", [1.0, 2.0]),  # unparsable: backoff
        ("0", [0.0, 0.0]),  # valid: wait 0
        ("date", None),  # HTTP date: delta, bounded
    ],
)
def test_retry_after_variants_are_bounded(header: str | None, expected: list[float] | None) -> None:
    sleeps: list[float] = []
    requests: list[str] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    if header == "date":
        header = format_datetime(datetime.now(UTC) + timedelta(seconds=5), usegmt=True)
    headers = {} if header is None else {"Retry-After": header}
    transport = _scripted([(429, headers)] * 5, requests)
    result = asyncio.run(GreenhouseAdapter(transport=transport, sleep=sleep).search(_query()))
    assert result.coverage[0].status == "rate_limited" and len(requests) == 3
    if expected is None:
        assert len(sleeps) == 2 and all(0 < wait <= 5 for wait in sleeps)
    else:
        assert sleeps == expected


def test_three_5xx_fail_one_board_others_return() -> None:
    requests: list[str] = []

    async def sleep(seconds: float) -> None:
        return None

    def board(request: httpx.Request) -> httpx.Response:
        token = request.url.path.split("/")[-2]
        requests.append(token)
        if token == "down":
            return httpx.Response(503)
        return httpx.Response(200, json={"jobs": [_listed(1, token)]})

    adapter = GreenhouseAdapter(transport=httpx.MockTransport(board), sleep=sleep)
    result = asyncio.run(adapter.search(_query(greenhouse_board="good,down")))
    assert [c.status for c in result.coverage] == ["exhausted_supported_search", "unavailable"]
    assert [p.alias.source.provider_job_id for p in result.postings] == ["good:1"]
    assert sorted(requests) == ["down", "down", "down", "good"]
    assert adapter.stats().model_dump() == {"boards_listed": 1, "boards_failed": 1, "descriptions_fetched": 0}


def test_board_404_is_disabled_and_skipped_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[str] = []

    def board(request: httpx.Request) -> httpx.Response:
        token = request.url.path.split("/")[-2]
        requests.append(token)
        if token == "ghost":
            return httpx.Response(404)
        return httpx.Response(200, json={"jobs": [_listed(1, token)]})

    catalog = _catalog(tmp_path, monkeypatch, ("alive", "ghost"))
    first = asyncio.run(GreenhouseAdapter(transport=httpx.MockTransport(board), catalog=catalog).search(
        _query(greenhouse_board="*")
    ))
    assert [c.status for c in first.coverage] == ["exhausted_supported_search", "bad_response"]
    assert catalog.active() == ("alive",) and sorted(requests) == ["alive", "ghost"]
    requests.clear()
    second = asyncio.run(GreenhouseAdapter(transport=httpx.MockTransport(board), catalog=catalog).search(
        _query(greenhouse_board="*")
    ))
    assert requests == ["alive"] and len(second.coverage) == 1


def test_detail_404_never_disables_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def board(request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")
        if len(parts) == 6:
            return httpx.Response(404 if parts[5] == "1" else 503)
        return httpx.Response(200, json={"jobs": [_listed(1, "alive"), _listed(2, "alive")]})

    async def sleep(seconds: float) -> None:
        return None

    catalog = _catalog(tmp_path, monkeypatch, ("alive",))
    adapter = GreenhouseAdapter(transport=httpx.MockTransport(board), catalog=catalog, sleep=sleep)
    gone, flaky = asyncio.run(adapter.search(_query(greenhouse_board="*"))).postings
    assert asyncio.run(adapter.describe(gone)) == "jd_not_found"
    assert asyncio.run(adapter.describe(flaky)) == "jd_unavailable"
    assert catalog.active() == ("alive",) and adapter.stats().descriptions_fetched == 0


def test_debug_list_404_does_not_touch_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    catalog = SQLiteBoardCatalog(db)
    catalog.seed(("ghost",))
    transport = httpx.MockTransport(lambda request: httpx.Response(404))
    adapter = GreenhouseAdapter(transport=transport, catalog=catalog)
    result = asyncio.run(adapter.search(_query(greenhouse_board="ghost")))
    assert result.coverage[0].status == "bad_response"
    assert catalog.active() == ("ghost",)
    with db.transaction(write=False) as conn:
        assert tuple(conn.execute("SELECT status, listed_at, last_error FROM board_catalog").fetchone()) == (
            "active", None, None
        )


@pytest.mark.parametrize("board", ["*,affirm", "first,second,third,fourth,fifth,sixth", "../x", "**", ""])
def test_board_list_rules(board: str) -> None:
    with pytest.raises(ValueError):
        _query(greenhouse_board=board)


def test_catalog_mode_fails_closed_without_a_usable_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _query(greenhouse_board="*").greenhouse_board == "*"
    with pytest.raises(ValueError, match="jobs:board_catalog_unavailable"):
        asyncio.run(GreenhouseAdapter().search(_query(greenhouse_board="*")))
    catalog = _catalog(tmp_path, monkeypatch, ())
    with pytest.raises(ValueError, match="jobs:board_catalog_empty"):
        asyncio.run(GreenhouseAdapter(catalog=catalog).search(_query(greenhouse_board="*")))
