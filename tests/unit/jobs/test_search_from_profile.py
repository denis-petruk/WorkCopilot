"""45b and 45c: the search comes from the profile; hopeless or handled postings cost no model call."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.search.location import match_location, within_reach
from job_automation.jobs.application.pipeline import (
    PrescreenProfile,
    posting_key,
    precheck_route,
    prescreen,
    unhandled,
)
from job_automation.jobs.domain.policies import CandidateBackground, apply_key
from job_automation.jobs.domain.search_plan import build_search_plan
from job_automation.jobs.ports import PROFILE_TITLE, JobChunks, SearchQuery
from job_automation.orchestration.run_edges import SeenRecord
from tests.support.pipeline_fakes import posting

_OPEN_TO_CANADA = {
    "onsite": ["Canada", "Toronto", "New York, NY or Toronto, ON", "US or Canada", "Vancouver, BC; Austin, TX"],
    "hybrid": ["Toronto, ON (Hybrid)", "Toronto, Canada (Hybrid)"],
    "remote": ["Remote", "Anywhere", "Remote - North America", "Americas", "Remote - CA", "Remote - Canada",
               "Remote (United States | Canada)"],
}  # fmt: skip
_CLOSED_TO_CANADA = (
    "San Francisco, CA", "San Francisco, CA (Remote)", "Remote - US", "US-Remote", "Anywhere in the United States",
    "Vancouver, WA", "London, UK", "Remote - EMEA", "Latin America", "New York, NY", "(Hybrid)", "Amsterdam, NL",
    "Vancouver, Washington", "Remote - CA; Remote - TX", "Hybrid", "Bengaluru, India",
)  # fmt: skip
# No country: the job description decides.
_UNDECIDED = {"Remote", "Anywhere", "Remote - North America", "Americas", "Remote - CA"}


def test_location_text_decides_what_is_open_to_canada() -> None:
    for mode, places in _OPEN_TO_CANADA.items():
        for raw in places:
            found = match_location(raw, "CA")
            assert found is not None and found.mode == mode, raw
            assert found.country == (None if raw in _UNDECIDED else "CA"), raw
    assert [raw for raw in _CLOSED_TO_CANADA if match_location(raw, "CA") is not None] == []


@pytest.mark.parametrize(("raw", "near"), [
    ("Toronto", True), ("Toronto, ON, Canada", True), ("Waterloo, Ontario, Canada", True), ("Ontario", True),
    ("Canada", True), ("Remote - Canada", True), ("Toronto, Vancouver, Canada-Remote", True),
    ("SEA, SF, NY, Toronto", True), ("New York, NY or Toronto, ON", True), ("US or Canada", True),
    ("Vancouver, British Columbia, Canada", False), ("Vancouver, BC", False), ("Montreal", False),
    ("Vancouver, BC; Austin, TX", False), ("British Columbia", False),
])  # fmt: skip
def test_an_office_in_another_province_is_not_within_reach(raw: str, near: bool) -> None:
    assert within_reach(raw, "CA", "Toronto", "ON") is near
    assert within_reach(raw, "CA", None, None)  # no home city known: nothing is left out


@pytest.mark.parametrize(
    ("raw", "city", "region", "kept"),
    [
        ("Toronto, Canada", "Toronto", "ON", True), ("Toronto", "Toronto", "ON", True),
        ("SEA, SF, NY, Toronto", "Toronto", "ON", True), ("Toronto, Vancouver, Canada-Remote", "Toronto", "ON", True),
        ("London, Canada", "London", "ON", True), ("London, UK", "London", "ON", False),
        ("London", "London", "ON", False), ("Vancouver, WA", "Vancouver", "BC", False),
        ("Toronto, BC", "Toronto", "ON", False), ("Toronto, OH", "Toronto", "ON", False),
        ("Remote - Canada", "Toronto", "ON", False),
    ],
)  # fmt: skip
def test_a_city_search_keeps_postings_that_name_the_city(raw: str, city: str, region: str, kept: bool) -> None:
    assert (match_location(raw, "CA", city, region) is not None) is kept


def test_plan_follows_the_profile_and_drops_titles_above_the_band() -> None:
    plan = build_search_plan(["Python Developer"], ["Python", "LLM", "RAG", "LangGraph"], 36)
    wanted = ["Software Engineer, Payments", "Backend Developer", "Machine Learning Engineer II", "Python Developer",
              "Member of Technical Staff, AI Engineer"]  # fmt: skip
    unwanted = ["Senior Software Engineer", "Staff AI Engineer", "Director, Machine Learning",
                "Account Executive, AI Engineer", "Sales Engineer", "Product Designer"]  # fmt: skip
    assert [t for t in wanted + unwanted if plan.accepts(t)] == wanted
    assert build_search_plan(["Software Engineer"], [], 90).accepts("Staff Software Engineer")
    other = build_search_plan(["Senior Marketing Coordinator", "Analyst"], ["Excel", "SQL"], 60)
    assert other.families == () and other.own_titles == ("marketing coordinator",)
    assert other.accepts("Marketing Coordinator, Events") and not other.accepts("Software Engineer")


def test_apply_key_is_the_same_on_every_form_of_a_link_and_old_keys_are_still_seen() -> None:
    page = "https://job-boards.greenhouse.io/example/jobs/1"
    for same in ("https://boards.greenhouse.io/example/jobs/1?utm_source=x",
                 "https://job-boards.greenhouse.io/embed/job_app?for=example&token=1"):  # fmt: skip
        assert apply_key(same, "Example", None) == apply_key(page, "Example", None)
    post = posting("one").model_copy(update={"apply_url": page})
    stored = posting_key(post).replace("job-boards.greenhouse.io", "boards.greenhouse.io")
    seen = {stored: SeenRecord("applied", None, None)}
    assert precheck_route(post, set(), seen, lambda _: False, None).route == "applied"


def test_handled_postings_leave_before_the_page_is_cut() -> None:
    def board(request: httpx.Request) -> httpx.Response:
        rows = [
            {"id": n, "title": "Software Engineer", "location": {"name": "Toronto"},
             "absolute_url": f"https://example.com/careers?gh_jid={n}"}
            for n in range(1, 31)
        ]  # fmt: skip
        return httpx.Response(200, json={"jobs": rows})

    handled: dict[str, SeenRecord] = {}
    query = SearchQuery(
        query_ordinal=0, title=PROFILE_TITLE, country_code="CA", work_mode="remote", providers=("greenhouse",),
        greenhouse_board="example",
    )

    def search() -> list[str]:
        adapter = GreenhouseAdapter(
            transport=httpx.MockTransport(board), page_size=20,
            plan=build_search_plan(["Software Engineer"], [], 36),
            unhandled=lambda found: unhandled(found, handled, lambda _: False, None),
        )  # fmt: skip
        result = asyncio.run(adapter.search(query))
        assert result.matched == 30
        for item in result.postings:
            handled.setdefault(posting_key(item), SeenRecord("skipped", "jd_not_found", None))
        return [item.alias.source.provider_job_id for item in result.postings]

    assert len(search()) == 20
    assert search() == [f"example:{n}" for n in range(21, 31)]
    assert search() == []
    handled[next(iter(handled))] = SeenRecord("failed", "jd_unavailable", None)
    assert search() == ["example:1"]  # a failed posting is retried


@pytest.mark.parametrize(
    ("line", "skipped"),
    [
        ("5+ years of experience", True),
        ("Minimum of 6 years of professional software engineering experience.", True),
        ("2-5 years of experience", False),
        ("5+ years of experience with Kubernetes", False),
        ("5+ years of experience or a master's degree", False),
        ("5+ years of experience preferred", False),
        ("For 20 years we have built experience platforms", False),
    ],
)
def test_total_years_are_checked_before_any_model_call(line: str, skipped: bool) -> None:
    chunks = JobChunks(requirements=f"Requirements\n- {line}")
    profile = PrescreenProfile(frozenset(), False, False)
    assert (prescreen(chunks, profile, CandidateBackground(36, ())) == "hard_years") is skipped
    assert prescreen(chunks, profile, CandidateBackground(None, ())) is None


def test_alternatives_count_once_and_clearance_needs_a_confirmed_fact() -> None:
    nobody = PrescreenProfile(frozenset({"Python"}), False, False)
    listed = JobChunks(
        requirements="Requirements\n- Python, Java or Go\n- Office in Columbia, SC", keywords="Python, Java, Go"
    )
    assert prescreen(listed, nobody) is None
    for line, cleared in (("Active SC clearance", PrescreenProfile(frozenset(), True, False)),
                          ("Must be a Canadian citizen", PrescreenProfile(frozenset(), False, True))):  # fmt: skip
        chunks = JobChunks(requirements=f"Requirements\n- {line}")
        assert prescreen(chunks, nobody) == "hard_clearance"
        assert prescreen(chunks, cleared) is None
