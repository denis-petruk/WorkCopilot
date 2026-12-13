"""Offline Stage 05 tests: selection, scoped answers, resume, report and recommendations on synthetic pages."""

from __future__ import annotations

import json
from pathlib import Path

from job_automation.benchmarks.forms import HtmlPage, Recorded
from job_automation.benchmarks.resolve import CASES_ROOT, run_benchmark, summarize
from job_automation.entrypoints import app
from job_automation.infrastructure.llm.recommend import LLMRecommender
from job_automation.resolve.domain.models import GapGroup, PoolJob, Question
from job_automation.resolve.ports import RecItem, RecommendAnswer, RecommendRequest
from job_automation.shared.llm_counting import CountingLLMPort
from tests.support.forms_rig import _KNOWN, _field, _form, _sync
from tests.support.resolve_rig import _Rig

_Q = '<label for="why">Why this team?</label><input id="why" type="text" required>'


_SEL = (
    '<label for="{i}">{label}</label><select id="{i}" required><option value="">-</option>'
    '<option value="Yes">Yes</option><option value="No">No</option></select>'
)


def _page(*extra: str, final: bool = True) -> HtmlPage:
    return HtmlPage([_form(*_KNOWN, *extra, final=final)])


@_sync
async def test_unselected_jobs_skip_for_this_run_and_only_selected_questions_are_asked(tmp_path: Path) -> None:
    """S05-05"""
    rig = _Rig(tmp_path, {"a": _page(_Q), "b": _page(_Q)}, {"Why this team?": "Because"})
    a, b = rig.parked("a", "Acme", "Why this team?"), rig.parked("b", "Beta", "Why this team?")
    report = await rig.run([a, b], ["a"])
    assert report.applied == ("a",) and report.skipped == {"b": ("NOT_SELECTED",)}
    assert rig.events == ["ask:Acme:Why this team?", "open:a"]
    assert rig.repo.parked("b") is None and rig.repo.parked("a") is None


@_sync
async def test_answers_are_scoped_to_the_employer_and_equivalent_questions_are_asked_once(tmp_path: Path) -> None:
    """S05-05"""
    rig = _Rig(tmp_path, {"a1": _page(_Q), "a2": _page(_Q), "b": _page(_Q)})
    rig.answers = {}
    asked: list[str] = []

    def ask(question: Question) -> str:
        asked.append(question.scope)
        return f"answer for {question.scope}"

    jobs = [rig.parked("a1", "Acme", "Why this team?"), rig.parked("a2", "Acme", "why  this team?"),
            rig.parked("b", "Beta", "Why this team?")]  # fmt: skip
    report = await rig.service.run(jobs, select=lambda _: {"a1", "a2", "b"}, ask=ask, session=rig._session)
    assert asked == ["Acme", "Beta"] and report.applied == ("a1", "a2", "b")
    values = {k: {f.id: f.value for f in (await p.snapshot()).fields}["why"] for k, p in rig.pages.items()}
    assert values == {"a1": "answer for Acme", "a2": "answer for Acme", "b": "answer for Beta"}


@_sync
async def test_country_answers_update_the_profile_once_and_fill_the_form(tmp_path: Path) -> None:
    """S05-05, S05-06"""
    auth, spon = "Are you legally authorized to work in Germany?", "Will you require visa sponsorship in Germany?"
    page = _page(_SEL.format(i="au", label=auth), _SEL.format(i="sp", label=spon))
    rig = _Rig(tmp_path, {"p": page}, {"Authorized to work in Germany?": "yes",
                                       "Will you require visa sponsorship to work in Germany?": "no"})  # fmt: skip
    item = rig.parked("p", "Acme", auth, spon)
    report = await rig.run([item], ["p"], close_countries=("DE",))
    assert len(rig.saved) == 2 and report.applied == ("p",)  # saved immediately after each answer, merged per country
    entry = next(e for e in rig.candidate.application_profile.work_authorizations if e.country_code == "DE")
    assert entry.authorized is True and entry.requires_sponsorship is False
    assert sum(e.startswith("ask:profile") for e in rig.events) == 2 and rig.llm.dispatched_calls == 0
    assert {f.id: f.value for f in (await page.snapshot()).fields}["au"] == "Yes"


@_sync
async def test_close_match_country_question_updates_profile_without_opening_a_posting(tmp_path: Path) -> None:
    """S05-06"""
    rig = _Rig(tmp_path, {})
    report = await rig.run([], [], close_countries=("FR", "FR"))
    assert [e.country_code for e in rig.candidate.application_profile.work_authorizations] == ["CA", "FR"]
    assert report.applied == () and not any(e.startswith("open") for e in rig.events)


@_sync
async def test_known_country_is_not_asked_again(tmp_path: Path) -> None:
    rig = _Rig(tmp_path, {})
    await rig.run([], [], close_countries=("CA",))
    assert rig.events == [] and rig.saved == []


@_sync
async def test_newly_revealed_questions_are_asked_at_once_and_the_next_job_waits(tmp_path: Path) -> None:
    """S05-07, S05-06"""
    two = HtmlPage(
        [_form(*_KNOWN, final=False),
         _form(_field("s1", "Salary expectation"), _field("s2", "Preferred city"), final=True)]
    )  # fmt: skip
    rig = _Rig(tmp_path, {"x": two, "y": _page()}, {"Salary expectation": "90k", "Preferred city": "Berlin"})
    report = await rig.run([rig.parked("x", "Acme"), rig.parked("y", "Beta")], ["x", "y"])
    assert rig.events == ["open:x", "ask:Acme:Salary expectation", "ask:Acme:Preferred city", "open:y"]
    assert report.applied == ("x", "y") and rig.llm.dispatched_calls == 1  # one answer call for the revealed page


@_sync
async def test_report_counts_only_confirmed_applications_and_lists_skip_reasons(tmp_path: Path) -> None:
    """S05-08"""
    bad = HtmlPage([_form(*_KNOWN, _field("x", "Portfolio", bad=True), final=True)])
    unconfirmed = HtmlPage([_form(*_KNOWN, final=True)], confirms=False)
    rig = _Rig(tmp_path, {"ok": _page(), "un": unconfirmed, "bad": bad})
    jobs = [rig.parked(j, "Acme") for j in ("ok", "un", "bad")]
    report = await rig.run(jobs, ["ok", "un", "bad"])
    assert report.applied == ("ok",)
    assert report.skipped == {"un": ("UNCONFIRMED",), "bad": ("ERROR:Portfolio",)}


@_sync
async def test_shared_gaps_rank_first_and_recommendations_link_their_jobs(tmp_path: Path) -> None:
    """S05-08, S05-09"""
    answer = RecommendAnswer(items=(
        RecItem(kind="project", title="Terraform lab", gaps=("Terraform",)),
        RecItem(kind="project", title="K8s app", gaps=("Kubernetes",)),
        RecItem(kind="certification", title="CKA", gaps=("Kubernetes", "Go")),
        RecItem(kind="project", title="p3", gaps=("Go",)),
        RecItem(kind="project", title="p4", gaps=("Rust",)),
        RecItem(kind="project", title="p5", gaps=("Rust",)),
        RecItem(kind="certification", title="Made up", gaps=("Unknown",)),
    ))  # fmt: skip
    rig = _Rig(tmp_path, {"a": _page()})
    rig.recommender.answer = answer
    pool = [PoolJob("c1", "T1", ("Kubernetes", "Go")), PoolJob("c2", "T2", ("Kubernetes", "Rust")),
            PoolJob("c3", "T3", ("Terraform",))]  # fmt: skip
    report = await rig.run([rig.parked("a", "Acme", gaps=("Kubernetes",))], ["a"], pool=pool)
    (request,) = rig.recommender.requests
    assert [(g.gap, g.jobs) for g in request.gaps][:2] == [("Kubernetes", ("c1", "c2", "a")), ("Go", ("c1",))]
    kinds = [r.kind for r in report.recommendations]
    assert kinds.count("project") <= 3 and kinds.count("certification") <= 3
    titles = {r.title for r in report.recommendations}
    assert report.recommendations[0].title in ("CKA", "K8s app") and "Made up" not in titles
    top = next(r for r in report.recommendations if r.title == "CKA")
    assert top.jobs == ("c1", "c2", "a")


@_sync
async def test_empty_pool_uses_no_calls(tmp_path: Path) -> None:
    """S05-09"""
    rig = _Rig(tmp_path, {"a": _page()})
    report = await rig.run([rig.parked("a", "Acme")], ["a"], pool=[PoolJob("c", "T", ())])
    assert rig.recommender.requests == [] and report.recommendations == () and rig.llm.dispatched_calls == 0


@_sync
async def test_recommender_adapter_makes_one_call_and_returns_the_items() -> None:
    """S05-09"""
    recorded = Recorded([{"items": [{"kind": "project", "title": "K8s app", "gaps": ["Kubernetes"]}]}])
    counting = CountingLLMPort(recorded, record_requests=True)
    request = RecommendRequest(gaps=(GapGroup("Kubernetes", ("c1", "c2")),))
    answer = await LLMRecommender(counting).recommend(request)
    assert counting.dispatched_calls == 1 and answer.items[0].title == "K8s app"
    assert "Kubernetes" in counting.recorded_requests[0].messages[-1].content


def test_benchmark_cases_pass_offline() -> None:
    """S05-10"""
    for split in ("tuning", "held-out"):
        assert (CASES_ROOT / split / "cases-v1.json").is_file()
        summary = summarize(run_benchmark(split))
        assert summary["resume_accuracy"] == 1.0 and summary["scope_leaks"] == 0 and summary["gap_ranking"] == 1.0
    assert app.main(["bench", "05-resolve"]) == 0
    assert json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["cases"]
