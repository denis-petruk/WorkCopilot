"""Issue resolution after discovery: select parked postings, ask once, resume one at a time, report, recommend.

Python decides everything except the wording of recommendations (one call per run, none for an empty pool).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager

import pycountry

from job_automation.candidate.application.service import utc_now
from job_automation.candidate.domain.models import ApplicationProfile, Candidate, WorkAuthorization
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.forms.application.service import FormError, FormService
from job_automation.forms.domain.fill import (
    GENERAL,
    choices_of,
    country_codes,
    is_country_question,
    is_reusable,
    legal_question,
    legal_value,
    saved_scope,
)
from job_automation.forms.ports import PagePort
from job_automation.jobs.domain.models import Job
from job_automation.jobs.domain.policies import normalize_label
from job_automation.jobs.ports import OutcomeStore
from job_automation.orchestration.run_edges import OutcomeRecord, ParkedItem, ParkedRecord, QuestionItem
from job_automation.resolve.domain.gaps import rank_gaps
from job_automation.resolve.domain.models import Parked, PoolJob, Question, Recommendation, Report
from job_automation.resolve.ports import AnswerStore, RecommendPort, RecommendRequest
from job_automation.shared.errors import PathTraversalError

MAX_ROUNDS = 3
MAX_PER_KIND = 3
MAX_GAPS = 10
PROFILE = "profile"


def _yes(value: str) -> bool:
    return value.strip().casefold() in ("y", "yes", "true")


def _entry(entries: Sequence[WorkAuthorization], code: str) -> WorkAuthorization | None:
    return next((e for e in entries if e.country_code == code), None)


def _merge(countries: dict[str, bool], found: dict[str, bool]) -> None:
    """A country needs the sponsorship fact when any form asks about sponsorship there."""
    for code, sponsorship in found.items():
        countries[code] = countries.get(code, False) or sponsorship


def _new_authorization(code: str, value: str) -> WorkAuthorization:
    return WorkAuthorization(country_code=code, authorized=_yes(value), confirmed_at=utc_now())


def _missing_fact(label: str, entries: Sequence[WorkAuthorization]) -> tuple[str, bool] | None:
    """The country whose missing profile fact would let code answer this question, and whether the question needs
    the sponsorship fact; None asks the question itself."""
    kind = legal_question(label)
    named = country_codes(label.partition(" — choose one: ")[0]) if kind is not None else []
    if len(named) != 1 or (country := pycountry.countries.get(alpha_2=named[0])) is None:
        return None
    entry = _entry(entries, named[0])
    sponsorship = kind != "authorization"
    return (named[0], sponsorship) if _country_question(entry, country.name, sponsorship) is not None else None


def _code_answers(label: str, entries: Sequence[WorkAuthorization]) -> bool:
    """A plain question that the confirmed facts answer: the form is filled by code and nobody is asked."""
    named = country_codes(label)
    entry = next((e for e in entries if named == [e.country_code]), None)
    if entry is None or " — choose one: " in label:  # choices the facts may not be able to pick between
        return False
    return legal_value(label, entry.authorized, entry.requires_sponsorship) is not None


def _plan_labels(labels: Sequence[str], entries: Sequence[WorkAuthorization]) -> tuple[list[str], dict[str, bool]]:
    """The one pure split of question labels: those asked for the employer and the countries to ask about, each
    with whether a form asks about sponsorship there."""
    employer: list[str] = []
    countries: dict[str, bool] = {}
    for label in labels:
        if is_country_question(label) and _code_answers(label, entries):
            continue
        fact = _missing_fact(label, entries) if is_country_question(label) else None
        if fact is not None:
            _merge(countries, {fact[0]: fact[1]})
        else:
            employer.append(label)
    return employer, countries


def _country_question(entry: WorkAuthorization | None, name: str, sponsorship_asked: bool = False) -> str | None:
    """The next missing country fact: authorization first, sponsorship only once authorized (no entry -> ask first)."""
    if entry is None:
        return f"Authorized to work in {name}?"
    if (entry.authorized or sponsorship_asked) and entry.requires_sponsorship is None:
        return f"Will you require visa sponsorship to work in {name}?"
    return None


def _add_question(out: dict[tuple[str, str, str], QuestionItem], scope: str, label: str, posting: str = "") -> None:
    """One entry per (scope, question, posting); the first wording asked is kept."""
    key = (scope, normalize_label(label), posting)
    ident = "|".join(part for part in (scope, key[1], posting) if part)
    out.setdefault(key, QuestionItem(id=ident, scope=scope, label=label, choices=choices_of(label)))


class ResolveService:
    def __init__(
        self,
        *,
        forms: FormService,
        repository: AnswerStore,
        candidate: Callable[[], Candidate | None],
        save_profile: Callable[[ApplicationProfile], None],
        port: RecommendPort,
        outcomes: OutcomeStore,
    ) -> None:
        self.forms, self.repo, self.candidate, self.save_profile, self.port = (
            forms, repository, candidate, save_profile, port,
        )  # fmt: skip
        self._held: dict[str, Parked] = {}
        self.outcomes = outcomes  # required: a close must reach the store that lists the parked postings

    def _profile(self) -> ApplicationProfile:
        candidate = self.candidate()
        if candidate is None:
            raise FormError("forms:no_candidate")
        return candidate.application_profile

    def _confirmed(self, code: str) -> WorkAuthorization | None:
        return _entry(confirmed_authorizations(self._profile()), code)

    def _scope(self, job: Job, label: str) -> str:
        """A shared answer that is already saved did not fit this form, so this one stays with the employer."""
        company = job.posting.company
        scope = saved_scope(company, label, self.forms.posting_country(job), job.job_id)
        return company if scope == GENERAL and self.repo.answer(GENERAL, label) is not None else scope

    def _ask_country(self, code: str, ask: Callable[[Question], str], sponsorship: bool = False) -> None:
        """Ask only the missing country facts and save each answer to the profile as soon as it is given."""
        profile = self._profile()
        entry = _entry(confirmed_authorizations(profile), code)
        if (country := pycountry.countries.get(alpha_2=code)) is None:
            return  # an unknown code is not a question anyone can answer
        if entry is None:
            label = _country_question(None, country.name)
            assert label is not None
            entry = _new_authorization(code, ask(Question(PROFILE, label)))
            self._store(profile, entry)
        # after a "no": only if a form asks
        if (label := _country_question(entry, country.name, sponsorship)) is not None:
            answer = ask(Question(PROFILE, label))
            self._store(self._profile(), entry.model_copy(update={"requires_sponsorship": _yes(answer)}))

    def _store(self, profile: ApplicationProfile, entry: WorkAuthorization) -> None:
        kept = [e for e in profile.work_authorizations if e.country_code != entry.country_code]
        self.save_profile(profile.model_copy(update={"work_authorizations": [*kept, entry]}))

    def _ask_labels(self, item: Parked, labels: Sequence[str], ask: Callable[[Question], str]) -> dict[str, bool]:
        """Ask employer-scoped questions; country questions are returned for the profile batch."""
        employer, countries = _plan_labels(labels, confirmed_authorizations(self._profile()))
        for label in employer:
            posting = "" if is_reusable(label) else item.job.job_id
            scope = self._scope(item.job, label)
            if (key := (scope, normalize_label(label), posting)) not in self._asked:
                self._asked.add(key)
                if value := ask(Question(scope, label)).strip():
                    self.repo.save_answer(scope, label, value)
        return countries

    def pending(self, parked: Sequence[ParkedRecord]) -> Sequence[ParkedItem]:
        """List parked records for selection; an unconfirmed submit offers close only (A20). Reads nothing else."""
        return [
            ParkedItem(
                job_key=record.job_key,
                employer=record.employer,
                reasons=[record.reason] if record.reason else [],
                resumable=record.resumable and "SUBMIT_UNCONFIRMED" not in (record.reason or ""),
            )
            for record in parked
        ]

    def hold(self, item: Parked) -> None:
        """Remember a loaded parked posting under its job id, so `questions` can be asked by key."""
        self._held[item.job.job_id] = item

    def questions(self, selected: Sequence[str | Parked]) -> Sequence[QuestionItem]:
        """Batch the open questions of the selected postings (keys held by `hold`; loaded items also accepted).

        Employer labels are asked once, then the missing country facts. An unknown key has no questions.
        """
        out: dict[tuple[str, str, str], QuestionItem] = {}
        countries: dict[str, bool] = {}
        for chosen in selected:
            item = self._held.get(chosen) if isinstance(chosen, str) else chosen
            if item is None:
                continue
            employer, named = _plan_labels(item.questions, confirmed_authorizations(self._profile()))
            _merge(countries, named)
            for label in employer:
                posting = "" if is_reusable(label) else item.job.job_id
                _add_question(out, self._scope(item.job, label), label, posting)
        for code in sorted(countries):
            if (country := pycountry.countries.get(alpha_2=code)) is None:
                continue
            profile_label = _country_question(self._confirmed(code), country.name, countries[code])
            if profile_label is not None:
                _add_question(out, PROFILE, profile_label)
        return list(out.values())

    def missing_authorization(self, code: str) -> QuestionItem | None:
        """The next work authorization fact the profile lacks for a country: only the owner can give it."""
        if (country := pycountry.countries.get(alpha_2=code)) is None:
            return None
        if (label := _country_question(self._confirmed(code), country.name)) is None:
            return None
        return QuestionItem(
            id=f"{PROFILE}|{normalize_label(label)}", scope=PROFILE, label=label, choices=["yes", "no"]
        )

    def save_answer(self, question: QuestionItem, value: str) -> None:
        """Save one answer given at the terminal: an employer answer to the store, a country fact to the profile."""
        if question["scope"] != PROFILE:
            if value.strip():
                self.repo.save_answer(question["scope"], question["label"], value.strip())
            return
        self._save_country_fact(question["label"], value)

    def _save_country_fact(self, label: str, value: str) -> None:
        """Store the answer under the country whose profile question ``label`` is."""
        profile = self._profile()
        entries = confirmed_authorizations(profile)
        for country in pycountry.countries:
            entry = _entry(entries, country.alpha_2)
            if entry is None and label == _country_question(None, country.name):
                self._store(profile, _new_authorization(country.alpha_2, value))
                return
            if entry is not None and label == _country_question(entry, country.name, sponsorship_asked=True):
                self._store(profile, entry.model_copy(update={"requires_sponsorship": _yes(value)}))
                return

    def close(self, key: str) -> None:
        """Close one parked posting: unpark the form and record the closing outcome so the list drops it."""
        with contextlib.suppress(PathTraversalError):  # a key that is no form-park name has nothing to unpark
            self.repo.unpark(key)
        self.outcomes.record(
            f"close-{utc_now().isoformat()}", key, OutcomeRecord("skipped", "CLOSED", None, None, (), None)
        )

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
                for code, sponsorship in self._ask_labels(item, missing, ask).items():
                    self._ask_country(code, ask, sponsorship)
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
        self._asked: set[tuple[str, str, str]] = set()
        selected = [p for p in parked if p.job.job_id in chosen]
        for item in parked:
            if item.job.job_id not in chosen:
                self.repo.unpark(item.job.job_id)
                report.skipped[item.job.job_id] = ("NOT_SELECTED",)
        countries = dict.fromkeys(close_countries, False)
        for item in selected:  # an answer for one posting is asked when its own form is open, not ahead of time
            upfront = [label for label in item.questions if is_reusable(label)]
            _merge(countries, self._ask_labels(item, upfront, ask))
        for code in sorted(countries):
            self._ask_country(code, ask, countries[code])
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
