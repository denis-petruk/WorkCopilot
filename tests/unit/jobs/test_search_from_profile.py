"""45b and 45c: the search comes from the profile; hopeless or handled postings cost no model call."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from job_automation.infrastructure.search.greenhouse import GreenhouseAdapter
from job_automation.infrastructure.search.location import match_location
from job_automation.jobs.application.pipeline import (
    PrescreenProfile,
    posting_key,
    precheck_route,
    prescreen,
    run_pipeline,
    unhandled,
)
from job_automation.jobs.domain.models import JobModel, SkillReq
from job_automation.jobs.domain.policies import CandidateBackground, apply_key, match_job
from job_automation.jobs.domain.search_plan import build_search_plan
from job_automation.jobs.ports import PROFILE_TITLE, JobChunks, SearchQuery
from job_automation.orchestration.run_edges import SeenRecord
from tests.support.pipeline_fakes import FULL, _Auth, _Fakes, posting


@pytest.mark.parametrize(
    ("raw", "country", "mode"),
    [
        ("Canada", "CA", "onsite"), ("Toronto", "CA", "onsite"), ("Toronto, ON (Hybrid)", "CA", "hybrid"),
        ("Toronto, Canada (Hybrid)", "CA", "hybrid"), ("Remote", None, "remote"), ("Anywhere", None, "remote"),
        ("Remote - North America", None, "remote"), ("Americas", None, "remote"), ("Remote - Canada", "CA", "remote"),
        ("Remote (United States | Canada)", "CA", "remote"), ("New York, NY or Toronto, ON", "CA", "onsite"),
        ("US or Canada", "CA", "onsite"), ("Vancouver, BC; Austin, TX", "CA", "onsite"),
        ("Remote - CA", None, "remote"),
    ],
)  # fmt: skip
def test_canadian_search_keeps_places_open_to_canada(raw: str, country: str | None, mode: str) -> None:
    found = match_location(raw, "CA")
    assert found is not None
    assert (found.country, found.mode) == (country, mode)


@pytest.mark.parametrize(
    "raw",
    ["San Francisco, CA", "San Francisco, CA (Remote)", "Remote - US", "Remote (United States)", "US-Remote",
     "Anywhere in the United States", "Vancouver, WA", "London, UK", "Remote - EMEA", "Latin America",
     "New York, NY", "(Hybrid)", "Amsterdam, NL", "Vancouver, Washington", "Remote - CA; Remote - TX",
     "Hybrid", "Bengaluru, India"],
)  # fmt: skip
def test_canadian_search_rejects_places_closed_to_canada(raw: str) -> None:
    assert match_location(raw, "CA") is None


def test_plan_covers_the_profile_families_and_drops_titles_above_the_band() -> None:
    plan = build_search_plan(["Python Developer"], ["Python", "LLM", "RAG", "LangGraph"], 36)
    for title in ("Software Engineer, Payments", "Backend Developer", "AI Engineer", "Machine Learning Engineer II",
                  "Python Developer", "Member of Technical Staff, AI Engineer"):  # fmt: skip
        assert plan.accepts(title), title
    for title in ("Senior Software Engineer", "Staff AI Engineer", "Principal Engineer, Software Engineer",
                  "Director, Machine Learning", "Account Executive, AI Engineer", "Sales Engineer",
                  "Product Designer"):  # fmt: skip
        assert not plan.accepts(title), title
    assert build_search_plan(["Software Engineer"], [], 90).accepts("Staff Software Engineer")


def test_non_software_profile_falls_back_to_its_own_titles() -> None:
    plan = build_search_plan(["Senior Marketing Coordinator", "Analyst"], ["Excel", "SQL"], 60)
    assert plan.families == () and plan.own_titles == ("marketing coordinator",)
    assert plan.accepts("Marketing Coordinator, Events") and not plan.accepts("Software Engineer")


def test_apply_key_is_the_same_on_both_hosts_and_old_keys_are_still_seen() -> None:
    old = apply_key("https://boards.greenhouse.io/example/jobs/1", "Example", None)
    assert old == apply_key("https://job-boards.greenhouse.io/example/jobs/1", "Example", None)
    post = posting("one").model_copy(update={"apply_url": "https://job-boards.greenhouse.io/example/jobs/1"})
    stored = posting_key(post).replace("job-boards.greenhouse.io", "boards.greenhouse.io")
    seen = {stored: SeenRecord("applied", None, None, 0, ())}
    assert precheck_route(post, set(), seen, lambda _: False, None).route == "applied"


def test_handled_postings_leave_before_the_page_is_cut() -> None:
    def board(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jobs": [
            {"id": n, "title": "Software Engineer", "location": {"name": "Toronto"},
             "absolute_url": f"https://example.com/careers?gh_jid={n}"}
            for n in range(1, 31)
        ]})  # fmt: skip

    embed = "https://job-boards.greenhouse.io/embed/job_app?for=example&token=1"
    assert apply_key(embed, "Example", None) == apply_key(
        "https://job-boards.greenhouse.io/example/jobs/1", "Example", None
    )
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
            handled.setdefault(posting_key(item), SeenRecord("skipped", "jd_not_found", None, 0, ()))
        return [item.alias.source.provider_job_id for item in result.postings]

    assert len(search()) == 20
    assert search() == [f"example:{n}" for n in range(21, 31)]
    assert search() == []
    failed = next(iter(handled))
    handled[failed] = SeenRecord("failed", "jd_unavailable", None, 1, ())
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


def test_alternatives_count_once_and_a_state_is_not_a_clearance() -> None:
    chunks = JobChunks(
        requirements="Requirements\n- Python, Java or Go\n- Office in Columbia, SC", keywords="Python, Java, Go"
    )
    assert prescreen(chunks, PrescreenProfile(frozenset({"Python"}), False, False)) is None
    cleared = JobChunks(requirements="Requirements\n- Active SC clearance")
    assert prescreen(cleared, PrescreenProfile(frozenset(), False, False)) == "hard_clearance"


def test_one_authorized_country_among_the_listed_ones_is_enough() -> None:
    model = JobModel(countries=("US", "Canada"), sponsorship="not_offered", required_skills=(SkillReq(name="Python"),))
    assert match_job(model, (lambda _: True, (_Auth("CA"),))).route == "proceed"
    needs_visa = (lambda _: True, (_Auth("CA", True, True),))
    assert match_job(model, needs_visa).reason == "hard_visa"


@pytest.mark.parametrize(("postings", "nothing_left"), [([], True), ([posting("x", FULL + " match-fail")], False)])
def test_report_tells_an_empty_search_from_a_batch_with_nothing_eligible(
    tmp_path: Path, postings: list[object], nothing_left: bool
) -> None:
    fake = _Fakes(postings)  # type: ignore[arg-type]
    report = asyncio.run(run_pipeline(fake.ports(), max_requests=1, backoff=0))
    assert report.stopped == "no_postings"
    assert report.nothing_left is nothing_left
    assert json.loads(report.model_dump_json())["nothing_left"] is nothing_left
