"""Issue resolution after discovery: select parked postings, ask once, resume one at a time, report, recommend.

Python decides everything except the wording of recommendations (one call per run, none for an empty pool).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Literal, Protocol

import pycountry
from pydantic import BaseModel, ConfigDict

from job_automation.candidate.models import ApplicationProfile, Candidate, WorkAuthorization
from job_automation.candidate.service import utc_now
from job_automation.forms.fill import country_codes, is_country_question
from job_automation.forms.page import PagePort
from job_automation.forms.service import FormError, FormService
from job_automation.jobs.models import Job
from job_automation.jobs.policies import normalize_label
from job_automation.tailoring.documents import DocumentPair

MAX_ROUNDS = 3
MAX_PER_KIND = 3
MAX_GAPS = 10
PROFILE = "profile"


class _Lax(BaseModel):
    """Model output arrives as JSON lists, so these contracts parse laxly."""

    model_config = ConfigDict(extra="ignore", frozen=True)


@dataclass(frozen=True, slots=True)
class Parked:
    """A parked posting: its original job and approved documents, the open question labels and its matched gaps."""

    job: Job
    pair: DocumentPair
    questions: tuple[str, ...]
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PoolJob:
    """An applied job or close match that feeds recommendations."""

    job_id: str
    title: str
    gaps: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Question:
    scope: str  # "profile" or the employer the answer is limited to
    label: str


@dataclass(frozen=True, slots=True)
class GapGroup:
    gap: str
    jobs: tuple[str, ...]


class RecommendRequest(_Lax):
    gaps: tuple[GapGroup, ...]


class RecItem(_Lax):
    kind: Literal["project", "certification"]
    title: str
    gaps: tuple[str, ...]


class RecommendAnswer(_Lax):
    items: tuple[RecItem, ...]


class RecommendPort(Protocol):
    async def recommend(self, request: RecommendRequest) -> RecommendAnswer: ...


class AnswerStore(Protocol):
    def save_answer(self, scope: str, label: str, value: str) -> None: ...
    def unpark(self, job_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class Recommendation:
    kind: str
    title: str
    gaps: tuple[str, ...]
    jobs: tuple[str, ...]


@dataclass(slots=True)
class Report:
    applied: tuple[str, ...] = ()
    skipped: dict[str, tuple[str, ...]] = field(default_factory=dict)
    details: dict[str, tuple[str, ...]] = field(default_factory=dict)  # page-text reasons beside skip codes
    recommendations: tuple[Recommendation, ...] = ()


def rank_gaps(pool: Sequence[PoolJob]) -> tuple[GapGroup, ...]:
    """Gaps shared by more jobs first; equal counts keep first-seen order."""
    seen: dict[str, list[str]] = {}
    for job in pool:
        for gap in job.gaps:
            seen.setdefault(gap, []).append(job.job_id)
    return tuple(GapGroup(g, tuple(j)) for g, j in sorted(seen.items(), key=lambda kv: -len(kv[1])))


def _yes(value: str) -> bool:
    return value.strip().casefold() in ("y", "yes", "true")


class ResolveService:
    def __init__(
        self,
        *,
        forms: FormService,
        repository: AnswerStore,
        candidate: Callable[[], Candidate | None],
        save_profile: Callable[[ApplicationProfile], None],
        port: RecommendPort,
    ) -> None:
        self.forms, self.repo, self.candidate, self.save_profile, self.port = (
            forms, repository, candidate, save_profile, port,
        )  # fmt: skip

    def _profile(self) -> ApplicationProfile:
        candidate = self.candidate()
        if candidate is None:
            raise FormError("forms:no_candidate")
        return candidate.application_profile

    def _ask_country(self, code: str, ask: Callable[[Question], str]) -> None:
        """Ask only the missing country facts and save each answer to the profile as soon as it is given."""
        profile = self._profile()
        entry = next((e for e in profile.work_authorizations if e.country_code == code), None)
        if (country := pycountry.countries.get(alpha_2=code)) is None:
            return  # an unknown code is not a question anyone can answer
        name = country.name
        if entry is None:
            entry = WorkAuthorization(
                country_code=code, authorized=_yes(ask(Question(PROFILE, f"Authorized to work in {name}?"))),
                confirmed_at=utc_now(),
            )  # fmt: skip
            self._store(profile, entry)
        if entry.authorized and entry.requires_sponsorship is None:
            answer = ask(Question(PROFILE, f"Will you require visa sponsorship to work in {name}?"))
            self._store(self._profile(), entry.model_copy(update={"requires_sponsorship": _yes(answer)}))

    def _store(self, profile: ApplicationProfile, entry: WorkAuthorization) -> None:
        kept = [e for e in profile.work_authorizations if e.country_code != entry.country_code]
        self.save_profile(profile.model_copy(update={"work_authorizations": [*kept, entry]}))

    def _ask_labels(self, item: Parked, labels: Sequence[str], ask: Callable[[Question], str]) -> set[str]:
        """Ask employer-scoped questions; country questions are returned for the profile batch."""
        countries: set[str] = set()
        company = item.job.posting.company
        for label in labels:
            named = country_codes(label) if is_country_question(label) else []
            if named:
                countries.add(named[0])
            elif (key := (company, normalize_label(label))) not in self._asked:
                self._asked.add(key)
                if value := ask(Question(company, label)).strip():
                    self.repo.save_answer(company, label, value)
        return countries

    async def _finish(
        self,
        item: Parked,
        ask: Callable[[Question], str],
        session: Callable[[Parked], AbstractAsyncContextManager[tuple[PagePort, str]]],
    ) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
        """Run one posting to applied or skipped; questions the form newly reveals are asked at once."""
        async with session(item) as (page, resume):
            reasons: tuple[str, ...] = ()
            for _ in range(MAX_ROUNDS):
                result = await self.forms.apply(item.job, item.pair, page, resume)
                reasons = result.reasons or (result.status.upper(),)
                missing = [r.partition(":")[2] for r in reasons if r.startswith("MISSING:")]
                if result.status != "parked" or not missing:
                    return result.status, reasons, result.details
                for code in self._ask_labels(item, missing, ask):
                    self._ask_country(code, ask)
        return "skipped", ("UNRESOLVED", *reasons), ()

    async def run(
        self,
        parked: Sequence[Parked],
        *,
        select: Callable[[Sequence[Parked]], set[str]],
        ask: Callable[[Question], str],
        session: Callable[[Parked], AbstractAsyncContextManager[tuple[PagePort, str]]],
        pool: Sequence[PoolJob] = (),
        close_countries: Sequence[str] = (),
    ) -> Report:
        chosen = select(parked)
        report = Report()
        self._asked: set[tuple[str, str]] = set()
        selected = [p for p in parked if p.job.job_id in chosen]
        for item in parked:
            if item.job.job_id not in chosen:
                self.repo.unpark(item.job.job_id)
                report.skipped[item.job.job_id] = ("NOT_SELECTED",)
        countries = {*close_countries}
        for item in selected:
            countries |= self._ask_labels(item, item.questions, ask)
        for code in sorted(countries):
            self._ask_country(code, ask)
        applied: list[str] = []
        joined = list(pool)
        for item in selected:
            status, reasons, report.details[item.job.job_id] = await self._finish(item, ask, session)
            self.repo.unpark(item.job.job_id)
            if status == "applied":
                applied.append(item.job.job_id)
                joined.append(PoolJob(item.job.job_id, item.job.posting.title, item.gaps))
            else:
                report.skipped[item.job.job_id] = reasons
        report.applied = tuple(applied)
        report.recommendations = await self._recommend(joined)
        return report

    async def _recommend(self, pool: Sequence[PoolJob]) -> tuple[Recommendation, ...]:
        groups = rank_gaps(pool)[:MAX_GAPS]
        if not groups:
            return ()  # empty eligible pool: no call
        jobs = {g.gap: g.jobs for g in groups}
        answer = await self.port.recommend(RecommendRequest(gaps=groups))
        linked = []
        for item in answer.items:
            named = tuple(g for g in dict.fromkeys(item.gaps) if g in jobs)
            if named:
                helped = tuple(dict.fromkeys(j for g in named for j in jobs[g]))
                linked.append(Recommendation(item.kind, item.title, named, helped))
        linked.sort(key=lambda r: -len(r.jobs))
        counts = {"project": 0, "certification": 0}
        kept = []
        for rec in linked:
            if counts[rec.kind] < MAX_PER_KIND:
                counts[rec.kind] += 1
                kept.append(rec)
        return tuple(kept)
