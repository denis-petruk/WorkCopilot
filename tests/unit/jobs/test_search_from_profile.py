"""Which places are open to the owner, and that handled postings leave before the page is cut."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.search.location import open_to
from job_automation.jobs.application.pipeline import unhandled
from job_automation.jobs.domain.search_plan import SearchQuery, plan_from_titles
from job_automation.orchestration.run_edges import SeenRecord, VersionStamp

_OPEN_TO_CANADA = (
    "Canada", "Toronto", "New York, NY or Toronto, ON", "US or Canada", "Vancouver, BC; Austin, TX",
    "Toronto, ON (Hybrid)", "Toronto, Canada (Hybrid)", "Remote", "Anywhere", "Remote - North America", "Americas",
    "Remote - CA", "Remote - Canada", "Remote (United States | Canada)",
)  # fmt: skip
_CLOSED_TO_CANADA = (
    "San Francisco, CA", "San Francisco, CA (Remote)", "Remote - US", "US-Remote", "Anywhere in the United States",
    "London, UK", "Remote - EMEA", "Latin America", "New York, NY", "(Hybrid)", "Amsterdam, NL",
    "Remote - CA; Remote - TX", "Hybrid", "Bengaluru, India",
)  # fmt: skip


def test_location_text_decides_what_is_open_to_canada() -> None:
    assert [raw for raw in _OPEN_TO_CANADA if not open_to(raw, "CA")] == []
    assert [raw for raw in _CLOSED_TO_CANADA if open_to(raw, "CA")] == []


@pytest.mark.parametrize(("raw", "near"), [
    ("Toronto", True), ("Toronto, ON, Canada", True), ("Waterloo, Ontario, Canada", True), ("Ontario", True),
    ("Canada", True), ("Remote - Canada", True), ("Toronto, Vancouver, Canada-Remote", True),
    ("SEA, SF, NY, Toronto", True), ("New York, NY or Toronto, ON", True), ("US or Canada", True), ("Remote", True),
    ("Vancouver, British Columbia, Canada", False), ("Vancouver, BC", False), ("Montreal", False),
    ("Vancouver, BC; Austin, TX", False), ("British Columbia", False), ("London, UK", False),
])  # fmt: skip
def test_an_office_in_another_province_is_not_within_reach(raw: str, near: bool) -> None:
    assert open_to(raw, "CA", "Toronto", "ON") is near


@pytest.mark.parametrize(("raw", "country", "city", "region", "near"), [
    ("Austin", "US", "Austin", "TX", True), ("Austin, TX", "US", "Austin", "TX", True),
    ("San Francisco", "US", "Austin", "TX", False), ("New York City", "US", None, None, True),
    ("Toronto", "US", None, None, False), ("Remote - US", "US", "Austin", "TX", True),
    ("Lisbon", "PT", "Lisbon", None, True), ("Porto, Portugal", "PT", "Lisbon", None, True),
    ("London, ON", "GB", "London", None, False),
])  # fmt: skip
def test_the_same_holds_for_a_home_in_another_country(
    raw: str, country: str, city: str | None, region: str | None, near: bool
) -> None:
    assert open_to(raw, country, city, region) is near


def test_handled_postings_leave_before_the_page_is_cut() -> None:
    def board(request: httpx.Request) -> httpx.Response:
        rows = [
            {"id": n, "title": "Software Engineer", "location": {"name": "Toronto"},
             "absolute_url": f"https://example.com/careers?gh_jid={n}"}
            for n in range(1, 31)
        ]  # fmt: skip
        return httpx.Response(200, json={"jobs": rows})

    handled, now = dict[str, SeenRecord](), VersionStamp("e", "p")
    query = SearchQuery(plan=plan_from_titles(["Software Engineer"]), country_code="CA")

    def search() -> list[str]:
        adapter = GreenhouseAdapter(
            ["example"], transport=httpx.MockTransport(board), page_size=20,
            unhandled=lambda found: unhandled(found, handled, now),
        )
        result = asyncio.run(adapter.search(query))
        for item in result:
            handled.setdefault(item.identity, SeenRecord("skipped", "jd_not_found", now))
        return [item.source_id for item in result]

    assert len(search()) == 20
    assert search() == [f"example:{n}" for n in range(21, 31)]
    assert search() == []
    handled[next(iter(handled))] = SeenRecord("failed", "jd_unavailable", now)
    assert search() == ["example:1"]  # a failed posting is retried
