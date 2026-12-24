"""Offline checks for the public board path, from the board list to sanitized postings."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from job_automation.infrastructure.search import greenhouse
from job_automation.infrastructure.search.description import sanitize_description
from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter, shipped_boards
from job_automation.jobs.domain.models import ProviderPosting
from job_automation.jobs.domain.search_plan import SearchQuery, plan_from_titles
from tests.unit.jobs.builders import no_sleep


def _job(number: int, location: str = "Remote - Canada", **changes: object) -> dict[str, object]:
    return {
        "id": number,
        "internal_job_id": 504,
        "title": "Senior Software Engineer",
        "company_name": "Example Inc.",
        "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{number}?utm_source=ignore",
        "location": {"name": location},
        **changes,
    }


def _adapter(handler: Any, **options: Any) -> GreenhouseAdapter:
    options.setdefault("sleep", no_sleep)
    options.setdefault("boards", ["example"])
    return GreenhouseAdapter(transport=httpx.MockTransport(handler), **options)


def _search(adapter: GreenhouseAdapter, **changes: object) -> tuple[ProviderPosting, ...]:
    return asyncio.run(adapter.search(_query(**changes)))


def _query(**changes: object) -> SearchQuery:
    title = str(changes.pop("title", "Software Engineer"))
    return SearchQuery(**{  # type: ignore[arg-type]
        "plan": plan_from_titles([title, "Software Developer"] if title == "Software Engineer" else [title]),
        "country_code": "CA",
        **changes,
    })


def test_board_filters_and_never_follows_external_urls() -> None:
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

    adapter = _adapter(board, page_size=4)
    found = _search(adapter)
    assert [r.method for r in requests] == ["GET"]
    assert str(requests[0].url) == "https://boards-api.greenhouse.io/v1/boards/example/jobs"
    # an employer-domain link is replaced by the hosted page; a country search also keeps onsite Toronto
    hosted = "https://job-boards.greenhouse.io/"
    assert [item.url for item in found] == [
        f"{hosted}embed/job_app?for=example&token=3", *(f"{hosted}example/jobs/{n}" for n in (6, 7, 8))
    ]
    a, b = found[1], found[2]
    assert a.identity != b.identity
    assert a.company == "Example Inc." and a.country == "CA"
    toronto = found[3]
    assert toronto.place == "Toronto, Ontario, Canada"
    local = _search(adapter, city="Toronto", region="ON")
    assert [p.url for p in local][-1:] == ["https://job-boards.greenhouse.io/example/jobs/8"]


@pytest.mark.parametrize(("status", "tries"), [(429, 2), (503, 2), (401, 1), (302, 1), (200, 1)])
def test_bad_board_response_is_not_reported_as_a_successful_empty_search(status: int, tries: int) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://invalid.example/"}, json={"jobs": None})

    with pytest.raises(ValueError, match="^run:greenhouse_search_failed$"):
        _search(_adapter(respond))
    assert len(requests) == tries


def test_multiple_boards_interleave_and_keep_healthy_results_when_one_is_down() -> None:
    requests: list[str] = []

    def board(request: httpx.Request) -> httpx.Response:
        token = request.url.path.split("/")[-2]
        requests.append(token)
        if token == "offline":
            return httpx.Response(503)
        return httpx.Response(200, json={"jobs": [_listed(n, token, title="Software Developer") for n in (1, 2)]})

    result = _search(_adapter(board, page_size=2, boards=["example", "offline", "other", "other"]))
    assert sorted(requests) == ["example", "offline", "offline", "other"]
    assert [p.source_id for p in result] == ["example:1", "other:1"]


def _listed(number: int, board: str, title: str = "Senior Software Engineer") -> dict[str, object]:
    return _job(number, absolute_url=f"https://job-boards.greenhouse.io/{board}/jobs/{number}", title=title)


class _Boards:
    """300 synthetic boards; every 25th lists one title+location survivor and one filtered row."""

    def __init__(self, count: int = 300) -> None:
        self.slugs = tuple(f"board{n:03d}" for n in range(count))
        self.listings: list[str] = []
        self.details: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")  # "", v1, boards, slug, jobs[, id]
        if len(parts) == 6:
            self.details.append(str(request.url))
            content = "&lt;p&gt;Build tools.&lt;/p&gt;&lt;script&gt;ignored&lt;/script&gt; hr@example.com"
            return httpx.Response(200, json={"id": int(parts[5]), "content": content})
        self.listings.append(str(request.url))
        index = self.slugs.index(parts[3])
        rows = [_listed(index * 10 + 1, parts[3]), _listed(index * 10 + 2, parts[3], title="Designer")]
        return httpx.Response(200, json={"jobs": rows if index % 25 == 0 else []})


def test_catalog_lists_each_board_once_without_content_and_at_most_concurrency_at_a_time() -> None:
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

    adapter = _adapter(handle, boards=boards.slugs, page_size=50)
    result = _search(adapter)
    assert len(boards.listings) == 300 and len(set(boards.listings)) == 300 and peak == 8
    assert not any("content" in url or "?" in url for url in boards.listings)
    assert boards.details == [] and len(result) == 12
    text = asyncio.run(adapter.describe(result[0]))
    assert "Build tools." in text and not any(s in text for s in ("<p>", "ignored", "hr@example.com"))
    assert boards.details == ["https://boards-api.greenhouse.io/v1/boards/board000/jobs/1"]
    assert {p.title for p in _search(adapter, title="Designer")} == {"Designer"}
    assert len(boards.listings) == 300  # a second search reuses the listings


def test_a_busy_server_is_asked_once_more_after_a_wait() -> None:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    with pytest.raises(ValueError):
        _search(_adapter(lambda request: httpx.Response(429), sleep=sleep))
    assert sleeps == [2.0]


def test_a_board_that_is_gone_is_empty_and_only_a_404_says_so() -> None:
    requests: list[str] = []

    def board(request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")
        if len(parts) == 6:
            return httpx.Response(int(parts[5]))  # the posting number is the detail status
        requests.append(parts[3])
        if parts[3] == "ghost":
            return httpx.Response(404)
        return httpx.Response(200, json={"jobs": [_listed(n, "alive") for n in (401, 404, 503)]})

    adapter = _adapter(board, boards=["alive", "ghost"])
    first = _search(adapter)
    for posting, reason in zip(first, ("jd_unavailable", "jd_not_found", "jd_unavailable"), strict=True):
        with pytest.raises(ValueError, match=f"^{reason}$"):
            asyncio.run(adapter.describe(posting))
    assert _search(adapter, title="Astronaut") == () and requests == ["alive", "ghost"]


def test_the_shipped_boards_are_valid_names() -> None:
    slugs = shipped_boards()
    assert len(slugs) >= 230 and all(greenhouse.BOARD_SLUG.fullmatch(slug) for slug in slugs)


@pytest.mark.parametrize("stored", ["../users:1", "example/x:1", "example:0", "example:1?x=2", "example:", "1"])
def test_only_a_board_name_and_a_number_become_an_address(stored: str) -> None:
    listed = _search(_adapter(lambda request: httpx.Response(200, json={"jobs": [_listed(1, "example")]})))[0]
    posting = listed.model_copy(update={"source_id": stored})

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(request.url)

    with pytest.raises(ValueError, match="^jd_not_found$"):
        asyncio.run(_adapter(refuse).describe(posting))


@pytest.mark.parametrize("opening", ["Born from a university lab, we build robots.", "Born out of a hackathon."])
def test_a_company_born_from_something_keeps_the_text_after_it(opening: str) -> None:
    text = f"{opening}\nRequirements\n- 3 years of Python"
    assert sanitize_description(text, max_bytes=10_000) == text


def test_a_birth_date_in_a_posting_is_still_hidden() -> None:
    shown = sanitize_description("Contact: J. Doe\nBorn 4 May 1990\nin Testville", max_bytes=10_000)
    assert "1990" not in (shown or "")
