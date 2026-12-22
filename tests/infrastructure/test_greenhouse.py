"""Offline checks for the public board path, from CLI selection to sanitized postings."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.search import greenhouse
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.storage.board_catalog import SQLiteBoardCatalog
from job_automation.jobs.application.pipeline import posting_key, resolve_jd, tailoring_job
from job_automation.jobs.domain.models import JobModel, ProviderPosting
from job_automation.jobs.ports import BoardSearchResult, SearchQuery
from tests.support.pipeline_fakes import _Fakes
from tests.unit.jobs.builders import database, no_sleep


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


def _adapter(handler: Any, **options: Any) -> GreenhouseAdapter:
    options.setdefault("sleep", no_sleep)
    return GreenhouseAdapter(transport=httpx.MockTransport(handler), **options)


def _search(adapter: GreenhouseAdapter, **changes: object) -> BoardSearchResult:
    return asyncio.run(adapter.search(_query(**changes)))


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

    adapter = _adapter(board, page_size=1)
    pages = [_search(adapter, offset=n).postings for n in range(5)]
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
    assert asyncio.run(adapter.describe(a)) == a.description and len(requests) == 1  # inline content: no detail GET
    assert tailoring_job(a, a.description, JobModel()).apply_page == a.alias.url  # the form opens on Greenhouse
    local = _search(adapter, city="Toronto", region="ON", work_mode="onsite")
    assert [p.apply_url for p in local.postings] == ["https://job-boards.greenhouse.io/example/jobs/8"]


@pytest.mark.parametrize(
    ("status", "expected", "tries"),
    [(429, "rate_limited", 3), (503, "unavailable", 3), (401, "needs_human", 1), (302, "bad_response", 1),
     (200, "bad_response", 1)],
)  # fmt: skip
def test_bad_board_response_is_not_reported_as_a_successful_empty_search(
    status: int, expected: str, tries: int
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        headers = {"Location": "https://invalid.example/", "Retry-After": "0"}
        return httpx.Response(status, headers=headers, json={"jobs": None})

    result = _search(_adapter(respond))
    assert not result.postings and result.coverage[0].status == expected
    assert len(requests) == tries


@pytest.mark.parametrize(("flags", "board"), [(["--greenhouse-board", "example"], "example"), ([], "*")])
def test_cli_board_query_survives_restart_without_new_search_inputs(
    tmp_path: Path, flags: list[str], board: str
) -> None:
    cli = app.build_parser().parse_args(
        ["run", *flags, "--title", "Software Engineer", "--location", "CA", "--no-submit"]
    )
    settings = AppSettings(app_data_root=tmp_path / "board")
    ports = bootstrap.build_pipeline_ports(
        settings, title=cli.title, location=cli.location, greenhouse_board=cli.greenhouse_board, no_submit=cli.no_submit
    )
    try:
        assert ports.query == _query(greenhouse_board=board)  # no board named: the catalog, never another site
        assert ports.run_max_postings == 1 and ports.no_submit
        ports.write("", "report.json", {})
    finally:
        ports.close()
    restored = bootstrap.build_pipeline_ports(settings, title="", location="", run_id=ports.run_id, no_submit=True)
    try:
        assert restored.query == ports.query
    finally:
        restored.close()


def test_multiple_boards_interleave_and_keep_healthy_results_when_one_is_down() -> None:
    requests: list[str] = []

    def board(request: httpx.Request) -> httpx.Response:
        token = request.url.path.split("/")[-2]
        requests.append(token)
        if token == "offline":
            return httpx.Response(503)
        return httpx.Response(200, json={"jobs": [_listed(n, token, title="Software Developer") for n in (1, 2)]})

    adapter = _adapter(board, page_size=2)
    result = _search(adapter, greenhouse_board="example,offline,other,other")
    assert sorted(requests) == ["example", "offline", "offline", "offline", "other"]
    assert [p.alias.source.provider_job_id for p in result.postings] == ["example:1", "other:1"]
    assert result.coverage[1].status == "unavailable"
    assert adapter.stats().model_dump() == {"boards_listed": 2, "boards_failed": 1, "descriptions_fetched": 0}


@pytest.mark.parametrize(
    ("second_status", "rows", "issue"),
    [
        (200, [_job(1, title="Analyst")], None),
        (429, [], "rate_limited"),
        (200, [{"id": 1, "title": "Software Engineer"}], "coverage_unknown"),
    ],
)
def test_pipeline_distinguishes_empty_search_from_incomplete_board_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    second_status: int, rows: list[object], issue: str | None,
) -> None:
    async def response(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        first = "/example/" in request.url.path
        body = {"jobs": [] if first else rows}
        return httpx.Response(200 if first else second_status, headers={"Retry-After": "0"}, json=body)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", response)
    ports = bootstrap.build_pipeline_ports(
        AppSettings(app_data_root=tmp_path / "board"),
        title="Software Engineer", location="CA", greenhouse_board="example,other",
    )

    async def search() -> tuple[ProviderPosting, ...]:
        return tuple(await ports.search(ports.query))

    try:
        if issue:
            with pytest.raises(ValueError, match=f"run:greenhouse_search_incomplete:{issue}"):
                asyncio.run(search())
        else:
            assert asyncio.run(search()) == ()
        assert (issue or "") in capsys.readouterr().err
    finally:
        ports.close()


def _listed(number: int, board: str, title: str = "Senior Software Engineer") -> dict[str, object]:
    row = _job(number, absolute_url=f"https://job-boards.greenhouse.io/{board}/jobs/{number}", title=title)
    del row["content"]
    return row


def _catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slugs: tuple[str, ...]) -> SQLiteBoardCatalog:
    db = database(tmp_path)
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


def test_catalog_lists_each_board_once_without_content_and_at_most_concurrency_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    adapter = _adapter(handle, catalog=catalog, page_size=50, concurrency=4)
    result = _search(adapter, greenhouse_board="*")
    assert len(boards.listings) == 300 and len(set(boards.listings)) == 300 and peak == 4
    assert not any("content" in url or "?" in url for url in boards.listings)
    assert boards.details == [] and len(result.postings) == 12
    assert all(p.description is None and p.description_issue == "deferred" for p in result.postings)
    assert asyncio.run(adapter.describe(result.postings[0])) == "Build tools."
    assert boards.details == ["https://boards-api.greenhouse.io/v1/boards/board000/jobs/1"]
    assert adapter.stats().model_dump() == {"boards_listed": 300, "boards_failed": 0, "descriptions_fetched": 1}
    assert {p.facts.title for p in _search(adapter, greenhouse_board="*", title="Designer").postings} == {"Designer"}
    assert len(boards.listings) == 300  # a second search reuses the listings


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, [1.0, 2.0]),  # absent: bounded backoff
        ("99999", [10.0, 10.0]),  # capped
        ("soon", [1.0, 2.0]),  # unparsable: backoff
        ("date", None),  # HTTP date: delta, bounded
    ],
)
def test_retry_after_variants_are_bounded(header: str | None, expected: list[float] | None) -> None:
    sleeps: list[float] = []
    if header == "date":
        header = format_datetime(datetime.now(UTC) + timedelta(seconds=5), usegmt=True)
    headers = {} if header is None else {"Retry-After": header}

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    result = _search(_adapter(lambda request: httpx.Response(429, headers=headers), sleep=sleep))
    assert result.coverage[0].status == "rate_limited"
    if expected is None:
        assert len(sleeps) == 2 and all(0 < wait <= 5 for wait in sleeps)
    else:
        assert sleeps == expected


def test_only_a_listing_404_disables_a_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[str] = []

    def board(request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")
        if len(parts) == 6:
            return httpx.Response(int(parts[5]))  # the posting number is the detail status
        requests.append(parts[3])
        if parts[3] == "ghost":
            return httpx.Response(404)
        return httpx.Response(200, json={"jobs": [_listed(n, "alive") for n in (401, 404, 503)]})

    catalog = _catalog(tmp_path, monkeypatch, ("alive", "ghost"))
    adapter = _adapter(board, catalog=catalog)
    first = _search(adapter, greenhouse_board="*")
    assert [c.status for c in first.coverage] == ["exhausted_supported_search", "bad_response"]
    reasons = [asyncio.run(adapter.describe(posting)) for posting in first.postings]
    assert reasons == ["jd_blocked", "jd_not_found", "jd_unavailable"]
    assert catalog.active() == ("alive",) and adapter.stats().descriptions_fetched == 0
    requests.clear()
    assert len(_search(_adapter(board, catalog=catalog), greenhouse_board="*").coverage) == 1
    assert requests == ["alive"]
    catalog.seed(("typed",))
    _search(_adapter(lambda request: httpx.Response(404), catalog=catalog), greenhouse_board="typed")
    assert catalog.active() == ("alive", "typed")  # a typed debug list never changes the catalog


@pytest.mark.parametrize("board", ["*,affirm", "first,second,third,fourth,fifth,sixth", "../x", "**", ""])
def test_board_list_rules(board: str) -> None:
    with pytest.raises(ValueError):
        _query(greenhouse_board=board)


def test_catalog_mode_fails_closed_without_a_usable_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = _catalog(tmp_path, monkeypatch, ())
    for kwargs, error in (({}, "unavailable"), ({"catalog": catalog}, "empty")):
        with pytest.raises(ValueError, match=f"jobs:board_catalog_{error}"):
            asyncio.run(GreenhouseAdapter(**kwargs).search(_query(greenhouse_board="*")))  # type: ignore[arg-type]


def test_a_listed_posting_without_a_detail_reader_fails_closed() -> None:
    posting = _search(_adapter(lambda request: httpx.Response(200, json={"jobs": [_listed(1, "example")]}))).postings[0]
    ports = _Fakes([]).ports()
    assert asyncio.run(resolve_jd(posting, None, ports.locate_jd)) == "jd_not_found"  # never an empty description

    async def describe(item: ProviderPosting) -> str:
        return "Full description."

    assert asyncio.run(resolve_jd(posting, None, ports.locate_jd, describe)) == "Full description."
