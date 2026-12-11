"""Offline Stage 05 tests: selection, scoped answers, resume, report and recommendations on synthetic pages."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from test_forms import _DATA, _KNOWN, _field, _form, _sync

from job_automation.benchmarks.forms import HtmlPage, Recorded, make_pair
from job_automation.benchmarks.resolve import CASES_ROOT, main, run_benchmark, summarize
from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.candidate.models import ApplicationProfile, Candidate
from job_automation.forms.page import PagePort
from job_automation.forms.service import FormService
from job_automation.forms.submit import SubmissionGate
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.recommend import LLMRecommender
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.resolve.service import (
    GapGroup,
    Parked,
    PoolJob,
    Question,
    RecItem,
    RecommendAnswer,
    RecommendRequest,
    ResolveService,
)
from job_automation.shared.llm_counting import CountingLLMPort

_Q = '<label for="why">Why this team?</label><input id="why" type="text" required>'
_SEL = (
    '<label for="{i}">{label}</label><select id="{i}" required><option value="">-</option>'
    '<option value="Yes">Yes</option><option value="No">No</option></select>'
)


class _Recommender:
    def __init__(self, answer: RecommendAnswer | None = None) -> None:
        self.requests: list[RecommendRequest] = []
        self.answer = answer or RecommendAnswer(items=())

    async def recommend(self, request: RecommendRequest) -> RecommendAnswer:
        self.requests.append(request)
        return self.answer


class _Rig:
    def __init__(self, tmp_path: Path, pages: dict[str, HtmlPage], answers: dict[str, str] | None = None) -> None:
        self.candidate: Candidate = build_candidate(_DATA["candidate"])
        self.repo = FileFormRepository(tmp_path / "data")
        self.llm = CountingLLMPort(Recorded([]), record_requests=True)
        self.pages, self.answers = pages, answers or {}
        self.events: list[str] = []
        self.saved: list[ApplicationProfile] = []
        self.recommender = _Recommender()

        async def pause(_: str) -> bool:
            return False

        async def review(_: Any) -> Any:
            return "submit"

        forms = FormService(
            port=LLMFormAnswerer(self.llm), candidate=lambda: self.candidate, repository=self.repo,
            gate=SubmissionGate(self.repo), pause=pause, review=review, answers=self.repo.answer,
        )  # fmt: skip
        self.service = ResolveService(
            forms=forms, repository=self.repo, candidate=lambda: self.candidate, save_profile=self._save,
            port=self.recommender,
        )  # fmt: skip

    def _save(self, profile: ApplicationProfile) -> None:
        self.saved.append(profile)
        self.candidate = self.candidate.model_copy(update={"application_profile": profile})

    def _ask(self, question: Question) -> str:
        self.events.append(f"ask:{question.scope}:{question.label}")
        return self.answers.get(question.label, "yes")

    @asynccontextmanager
    async def _session(self, item: Parked) -> AsyncIterator[tuple[PagePort, str]]:
        self.events.append(f"open:{item.job.job_id}")
        yield self.pages[item.job.job_id], "resume.docx"

    def parked(self, job_id: str, company: str, *questions: str, gaps: Sequence[str] = ()) -> Parked:
        job = build_job(job_id, {"title": "Engineer", "company": company, "description": "x", "terms": ["Python"]})
        self.repo.park(job_id, {"step": 0, "questions": list(questions)})
        return Parked(job=job, pair=make_pair(job_id), questions=questions, gaps=tuple(gaps))

    async def run(self, parked: Sequence[Parked], select: Sequence[str], **kw: Any) -> Any:
        return await self.service.run(
            parked, select=lambda _: set(select), ask=self._ask, session=self._session, **kw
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
    assert main([]) == 0
    assert json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["cases"]


def test_country_answer_is_persisted_on_the_stored_candidate(tmp_path: Path) -> None:
    """S05-05"""
    from job_automation.bootstrap import build_forms_container, build_resolve_service  # noqa: PLC0415
    from job_automation.candidate.intake_contracts import IntakeReviewState  # noqa: PLC0415
    from job_automation.config import AppSettings  # noqa: PLC0415
    from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository  # noqa: PLC0415
    from job_automation.infrastructure.storage.sqlite import SQLiteDatabase  # noqa: PLC0415

    settings, database = AppSettings(app_data_root=tmp_path / "app"), SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    candidate = build_candidate({**_DATA["candidate"], "intake_status": "draft"})
    repo = SQLiteCandidateRepository(database)
    repo.upsert_upfront_candidate(candidate, IntakeReviewState(base_revision=0), expected_revision=None)

    async def _no(*_: Any) -> Any:
        return False

    forms = build_forms_container(settings, database, pause=_no, review=_no)
    service = build_resolve_service(settings, database, forms)
    service._ask_country("FR", lambda q: "yes")
    stored = repo.get_active_candidate()
    assert stored is not None
    entry = next(e for e in stored[0].application_profile.work_authorizations if e.country_code == "FR")
    assert entry.authorized and entry.requires_sponsorship is True
