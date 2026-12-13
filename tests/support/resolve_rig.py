"""Shared test helpers extracted from the former test_resolve."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from job_automation.benchmarks.forms import HtmlPage, Recorded, make_pair
from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.candidate.domain.models import ApplicationProfile, Candidate
from job_automation.forms.application.service import FormService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.ports import PagePort
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.resolve.application.service import ResolveService
from job_automation.resolve.domain.models import Parked, Question
from job_automation.resolve.ports import RecommendAnswer, RecommendRequest
from job_automation.shared.llm_counting import CountingLLMPort
from tests.support.forms_rig import _DATA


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
        database = SQLiteDatabase(tmp_path / "application.db")
        database.apply_migrations()
        self.service = ResolveService(
            forms=forms, repository=self.repo, candidate=lambda: self.candidate, save_profile=self._save,
            port=self.recommender, outcomes=SQLiteOutcomeStore(database, applied_identity=lambda key: False),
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
