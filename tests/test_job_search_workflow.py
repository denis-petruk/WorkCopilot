"""Offline end-to-end verification of local discovery, checkpoints and preparation."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pytest

from job_automation.infrastructure.jobspy_adapter import JobSpyAdapter, LookupRequest, LookupRows
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.contracts import (
    BoardSearchResult,
    ExpansionProposal,
    ExpansionRequest,
    InvalidJobRequirements,
    JobExtractionInput,
    JobExtractionPort,
    JobSearchPort,
    JobSearchResultEntry,
    JobSearchRun,
    LookupCoverage,
    SearchBusy,
    SearchQuery,
    SearchResumeUnavailable,
)
from job_automation.jobs.models import (
    Job,
    JobAlias,
    JobCompensation,
    JobEvidence,
    JobFingerprint,
    JobLocation,
    JobPostingFacts,
    JobPreferencesPayload,
    JobRequirements,
    JobSourceKey,
    ProfessionalGroup,
    ProfessionalTerm,
    ProviderPosting,
    SearchScope,
    SearchTarget,
    TerminalJobRecord,
)
from job_automation.jobs.policies import fingerprint
from job_automation.jobs.service import JobSearchService
from job_automation.shared.errors import PersistenceError, StaleRevisionError
from job_automation.shared.llm import LLMCancelled, LLMTimeout

_FIXED = datetime(2026, 1, 5, 12, tzinfo=UTC)


class _Search:
    def __init__(self, postings: dict[str, tuple[ProviderPosting, ...]]) -> None:
        self.postings = postings
        self.queries: list[SearchQuery] = []
        self.status = "exhausted_supported_search"

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        self.queries.append(query)
        return BoardSearchResult(
            postings=self.postings.get(query.title, ()),
            coverage=tuple(
                LookupCoverage(
                    query_ordinal=query.query_ordinal,
                    provider=provider,
                    status=self.status,  # type: ignore[arg-type]
                )
                for provider in query.providers
            ),
        )


class _ScopeSearch:
    """Synthetic provider that returns a different row projection per scope."""

    def __init__(self, postings: dict[str, tuple[ProviderPosting, ...]]) -> None:
        self.postings = postings
        self.queries: list[SearchQuery] = []

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        self.queries.append(query)
        return BoardSearchResult(
            postings=self.postings.get(query.work_mode, ()),
            coverage=tuple(
                LookupCoverage(
                    query_ordinal=query.query_ordinal,
                    provider=provider,
                    status="exhausted_supported_search",
                )
                for provider in query.providers
            ),
        )


class _Extraction:
    prompt_version = "jobs-extract-requirements-v1"
    model_contract = "fake-model|ctx=8192|max=1500|v1"

    def __init__(self, *, error: Exception | None = None, cancel_on_first: bool = False) -> None:
        self.error = error
        self.cancel_on_first = cancel_on_first
        self.calls: list[str] = []
        self.inputs: list[JobExtractionInput] = []

    async def extract(self, request: JobExtractionInput) -> JobRequirements:
        self.calls.append(request.job_id)
        self.inputs.append(request)
        if self.cancel_on_first and len(self.calls) == 1:
            raise asyncio.CancelledError()
        if self.error is not None:
            raise self.error
        return JobRequirements(
            schema_version=1, coverage="none_stated", administrative=(), professional=(), experience=()
        )


class _Expansion:
    def __init__(self, *, select: bool = False) -> None:
        self.select = select
        self.calls: list[ExpansionRequest] = []

    async def propose(self, request: ExpansionRequest) -> ExpansionProposal:
        self.calls.append(request)
        if self.select and request.pass_number == 1 and request.options:
            return ExpansionProposal(option_ids=(request.options[0].option_id,))
        return ExpansionProposal(option_ids=())


class _SelectPassOne(_Expansion):
    async def propose(self, request: ExpansionRequest) -> ExpansionProposal:
        if request.pass_number == 1:
            return ExpansionProposal(option_ids=tuple(option.option_id for option in request.options))
        return ExpansionProposal(option_ids=())


class _Handle:
    def release(self) -> None:
        return None


class _Lease:
    def __init__(self, *, busy: bool = False) -> None:
        self.busy = busy

    async def acquire(self, timeout_s: float) -> _Handle | None:
        del timeout_s
        return None if self.busy else _Handle()


def _seed(db: SQLiteDatabase) -> None:
    with db.transaction() as con:
        con.execute(
            "INSERT INTO candidates(candidate_id, schema_version, revision, intake_status, is_active, "
            "payload_json, created_at, updated_at) VALUES (?, 2, 0, 'draft', 1, '{}', 'now', 'now')",
            ("candidate",),
        )


def _facts(
    *,
    title: str = "Senior Python Developer",
    company: str = "Example",
    city: str = "Toronto",
    mode: Literal["onsite", "hybrid", "remote"] | None = "onsite",
    salary: str | None = None,
    period: Literal["hour", "day", "week", "month", "year"] = "year",
) -> JobPostingFacts:
    return JobPostingFacts(
        title=title,
        company=company,
        location=JobLocation(country_code="CA", region="Ontario", city=city),
        work_mode=mode,
        remote_country_codes=(),
        compensation=(
            JobCompensation(currency="CAD", period=period, minimum=Decimal(salary)) if salary else None
        ),
    )


def _posting(
    provider: Literal["indeed", "linkedin"],
    provider_id: str,
    *,
    facts: JobPostingFacts | None = None,
    description: str | None = "Python and SQL. 3+ years of experience required.",
    issue: Literal["missing", "oversize", "incomplete", "needs_human"] | None = None,
) -> ProviderPosting:
    url = (
        f"https://www.indeed.com/viewjob?jk={provider_id}"
        if provider == "indeed"
        else f"https://www.linkedin.com/jobs/view/{provider_id}"
    )
    return ProviderPosting(
        alias=JobAlias(source=JobSourceKey(provider=provider, provider_job_id=provider_id), url=url),
        facts=facts or _facts(),
        description=description if issue is None else None,
        description_issue=issue,
    )


def _payload(**overrides: object) -> JobPreferencesPayload:
    values: dict[str, object] = {
        "schema_version": 1,
        "targets": (SearchTarget(title="Python Developer"),),
        "scopes": (SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),),
    }
    values.update(overrides)
    return JobPreferencesPayload.model_validate(values)


def _service(
    tmp_path: Path,
    search: JobSearchPort,
    *,
    extraction: JobExtractionPort | None = None,
    expansion: _Expansion | None = None,
    chunk_size: int = 32,
    max_model_chars: int = 12_000,
    lease: _Lease | None = None,
    seed: bool = True,
) -> tuple[JobSearchService, SQLiteJobRepository, SQLiteDatabase]:
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    if seed:
        _seed(db)
    repo = SQLiteJobRepository(db)
    service = JobSearchService(
        repository=repo,
        search=search,
        lease=lease or _Lease(),
        extraction=extraction,
        expansion=expansion,
        clock=lambda: _FIXED,
        max_model_chars=max_model_chars,
        chunk_size=chunk_size,
    )
    return service, repo, db


def _seed_terminal(db: SQLiteDatabase, facts: JobPostingFacts, *, provider: str, provider_id: str) -> None:
    key = JobSourceKey(provider=provider, provider_job_id=provider_id)  # type: ignore[arg-type]
    value = fingerprint(facts)
    record = TerminalJobRecord(
        status="APPLIED",
        source=key,
        fingerprint=value,
        recorded_at=datetime(2025, 12, 1, tzinfo=UTC),
    )
    encoded = value.model_dump_json() if value is not None else None
    with db.transaction() as con:
        con.execute(
            "INSERT INTO jobs(job_id, revision, fingerprint, canonical_provider, canonical_provider_job_id, "
            "posting_json, terminal_json, terminal_fingerprint) VALUES (?, 1, ?, ?, ?, ?, ?, ?)",
            ("terminal-job", encoded, key.provider, key.provider_job_id, facts.model_dump_json(),
             record.model_dump_json(), encoded),
        )
        con.execute(
            "INSERT INTO job_aliases VALUES (?, ?, ?, ?)",
            (key.provider, key.provider_job_id, "terminal-job", f"https://{key.provider}.com/job/{provider_id}"),
        )


def test_two_board_run_dedupes_orders_and_builds_the_prepared_list(tmp_path: Path) -> None:
    merged_indeed = _posting("indeed", "p1")
    merged_linkedin = _posting("linkedin", "p2")
    distinct = _posting("indeed", "p3", facts=_facts(title="Python Developer", salary="90000"))
    filtered_city = _posting("indeed", "p4", facts=_facts(title="Python Developer", city="Vancouver"))
    filtered_mode = _posting("indeed", "p5", facts=_facts(title="Python Developer", mode="remote"))
    terminal = _posting("indeed", "p6", facts=_facts(title="Python Developer"))
    search = _Search(
        {"Python Developer": (merged_indeed, merged_linkedin, distinct, filtered_city, filtered_mode, terminal)}
    )
    extraction = _Extraction()
    service, repo, db = _service(tmp_path, search, extraction=extraction)
    _seed_terminal(db, terminal.facts, provider="indeed", provider_id="p6")
    preferences = service.create_preferences(_payload())

    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete"
    assert outcome.run_id is not None
    assert (outcome.ready_count, outcome.unresolved_count, outcome.pending_count) == (2, 0, 0)
    assert (outcome.filtered_count, outcome.terminal_excluded_count, outcome.identity_held_count) == (2, 1, 0)
    assert len(extraction.calls) == 2 and "terminal-job" not in extraction.calls
    assert len(search.queries) == 1 and search.queries[0].providers == ("indeed", "linkedin")

    results = service.list_results(preferences.preferences_id)
    assert results.phase == "complete" and len(results.prepared) == 2
    merged = next(job for job in results.prepared if len(job.aliases) == 2)
    assert merged.canonical_source.provider == "indeed"
    assert merged.description is not None and merged.requirements is not None
    assert merged.requirements.source == merged.description.source
    assert merged.requirements.description_sha256 == merged.description.sha256
    assert [entry.queue_position for entry in results.ready] == [1, 2]

    restarted = _service(tmp_path, search, extraction=_Extraction(), seed=False)
    before = len(search.queries)
    assert len(restarted[0].list_results(preferences.preferences_id).prepared) == 2
    assert len(search.queries) == before


def test_salary_cohorts_order_the_queue_without_filtering_unknown_pay(tmp_path: Path) -> None:
    unknown = _posting("indeed", "n1", facts=_facts(salary=None))
    low = _posting("indeed", "n2", facts=_facts(salary="90000"))
    high = _posting("indeed", "n3", facts=_facts(salary="150000"))
    hourly = _posting("indeed", "n4", facts=_facts(salary="80", period="hour"))
    search = _Search({"Python Developer": (unknown, low, high, hourly)})
    service, _, _ = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    results = service.list_results(preferences.preferences_id)
    assert [entry.queue_position for entry in results.ready] == [1, 2, 3, 4]
    assert [
        job.posting.compensation.minimum if job.posting.compensation is not None else None
        for job in results.prepared
    ] == [Decimal("150000"), Decimal("90000"), Decimal("80"), None]


def test_unchanged_rerun_reuses_validated_requirements_and_contract_changes_re_extract(
    tmp_path: Path,
) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "c1"), _posting("indeed", "c2"))})
    first = _Extraction()
    service, _, _ = _service(tmp_path, search, extraction=first)
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(first.calls) == 2

    cached = _Extraction()
    second = _service(tmp_path, search, extraction=cached, seed=False)[0]
    outcome = asyncio.run(second.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete" and outcome.ready_count == 2
    assert cached.calls == []

    changed = _Extraction()
    changed.model_contract = "other-model|ctx=8192|max=1500|v1"
    third = _service(tmp_path, search, extraction=changed, seed=False)[0]
    asyncio.run(third.search_jobs(preferences.preferences_id, 1))
    assert len(changed.calls) == 2


def test_multi_chunk_queue_prepares_every_eligible_vacancy(tmp_path: Path) -> None:
    postings = tuple(
        _posting("indeed", f"m{index}", facts=_facts(title="Python Developer", company=f"Example {index}"))
        for index in range(40)
    )
    search = _Search({"Python Developer": postings})
    extraction = _Extraction()
    service, repo, _ = _service(tmp_path, search, extraction=extraction, chunk_size=8)
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete" and outcome.ready_count == 40
    assert len(extraction.calls) == 40
    run = repo.current_run(preferences.preferences_id)
    assert run is not None
    entries = repo.list_entries(run)
    assert [entry.queue_position for entry in entries] == list(range(1, 41))
    assert all(entry.extraction_status == "ready" for entry in entries)


def test_interruption_preserves_committed_prefix_and_resume_uses_no_provider(tmp_path: Path) -> None:
    search = _Search(
        {"Python Developer": (_posting("indeed", "r1"), _posting("indeed", "r2"), _posting("indeed", "r3"))}
    )
    cancelling = _Extraction(cancel_on_first=True)
    service, repo, _ = _service(tmp_path, search, extraction=cancelling)
    preferences = service.create_preferences(_payload())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    interrupted = repo.current_run(preferences.preferences_id)
    assert interrupted is not None and interrupted.phase == "interrupted_preparing"
    assert len(repo.list_entries(interrupted)) == 3
    queries_after_interruption = len(search.queries)

    wrong_contract = _Extraction()
    wrong_contract.model_contract = "different-model|ctx=8192|max=1500|v1"
    with pytest.raises(SearchResumeUnavailable):
        asyncio.run(
            _service(tmp_path, search, extraction=wrong_contract, seed=False)[0].resume_search(
                preferences.preferences_id, 1, interrupted.run_id
            )
        )

    resumed_extraction = _Extraction()
    resumed = _service(tmp_path, search, extraction=resumed_extraction, seed=False)[0]
    outcome = asyncio.run(resumed.resume_search(preferences.preferences_id, 1, interrupted.run_id))
    assert outcome.status == "complete" and outcome.ready_count == 3
    assert len(search.queries) == queries_after_interruption
    assert len(resumed_extraction.calls) == 3


def test_model_cancellation_interrupts_the_run_instead_of_marking_the_posting(tmp_path: Path) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "m1"), _posting("indeed", "m2"))})
    service, repo, _ = _service(tmp_path, search, extraction=_Extraction(error=LLMCancelled("stop")))
    preferences = service.create_preferences(_payload())
    with pytest.raises(LLMCancelled):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    run = repo.current_run(preferences.preferences_id)
    assert run is not None and run.phase == "interrupted_preparing"
    assert [entry.extraction_status for entry in repo.list_entries(run)] == ["pending", "pending"]


def test_preference_replacement_revokes_visibility_and_fences_resume(tmp_path: Path) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "v1"),)})
    service, repo, db = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.run_id is not None
    with db.transaction(write=False) as con:
        before = con.execute(
            "SELECT payload_json, revision FROM candidates WHERE candidate_id = 'candidate'"
        ).fetchone()
    assert before is not None

    replaced = service.replace_preferences(preferences.preferences_id, 1, _payload(expand_titles=True))
    assert replaced.revision == 2
    invisible = service.list_results(preferences.preferences_id)
    assert invisible.run_id is None and invisible.ready == ()
    with pytest.raises(SearchResumeUnavailable):
        asyncio.run(service.resume_search(preferences.preferences_id, 2, outcome.run_id))
    with pytest.raises(StaleRevisionError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert repo.current_run(preferences.preferences_id) is None
    with db.transaction(write=False) as con:
        after = con.execute(
            "SELECT payload_json, revision FROM candidates WHERE candidate_id = 'candidate'"
        ).fetchone()
    assert after is not None
    assert (after["payload_json"], after["revision"]) == (before["payload_json"], before["revision"])


def test_ambiguous_terminal_identity_is_held_before_extraction(tmp_path: Path) -> None:
    facts = _facts(title="Python Developer")
    new_indeed = _posting("indeed", "t1", facts=facts)
    linkedin = _posting("linkedin", "t2", facts=facts)
    search = _Search({"Python Developer": (new_indeed, linkedin)})
    extraction = _Extraction()
    service, _, db = _service(tmp_path, search, extraction=extraction)
    _seed_terminal(db, facts, provider="linkedin", provider_id="old")
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.identity_held_count == 2
    assert outcome.ready_count == 0 and outcome.status == "partial"
    assert extraction.calls == []


def test_unresolved_reasons_are_typed_and_do_not_stop_the_next_entry(tmp_path: Path) -> None:
    needs_human = _posting("indeed", "u1", issue="needs_human")
    missing = _posting("indeed", "u2", description=None, issue="missing")
    good = _posting("indeed", "u3")
    search = _Search({"Python Developer": (needs_human, missing, good)})
    extraction = _Extraction(error=LLMTimeout("synthetic timeout"))
    service, _, _ = _service(tmp_path, search, extraction=extraction)
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "partial" and outcome.unresolved_count == 3
    assert len(extraction.calls) == 1
    reasons = {entry.reason for entry in service.list_results(preferences.preferences_id).unresolved}
    assert reasons == {"needs_human", "missing_description", "model_timeout"}


def test_total_provider_failure_preserves_the_previous_current_run(tmp_path: Path) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "f1"),)})
    service, repo, _ = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    first = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert first.status == "complete"

    search.status = "unavailable"
    search.postings = {}
    failed = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert failed.status == "failed" and failed.run_id is None
    current = repo.current_run(preferences.preferences_id)
    assert current is not None and current.run_id == first.run_id


def test_busy_search_and_oversize_description_are_reported_without_a_model_call(tmp_path: Path) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "o1"),)})
    extraction = _Extraction()
    service, _, _ = _service(
        tmp_path, search, extraction=extraction, max_model_chars=5, lease=_Lease(busy=True)
    )
    preferences = service.create_preferences(_payload())
    with pytest.raises(SearchBusy):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))

    available = _service(tmp_path, search, extraction=extraction, max_model_chars=5, seed=False)[0]
    outcome = asyncio.run(available.search_jobs(preferences.preferences_id, 1))
    assert outcome.unresolved_count == 1 and extraction.calls == []
    results = available.list_results(preferences.preferences_id)
    assert results.unresolved[0].reason == "description_too_large_for_model"
    assert results.prepared == ()


def test_expansion_is_bounded_and_skipped_when_disabled(tmp_path: Path) -> None:
    base = _posting("indeed", "e1", facts=_facts(title="Software Developer"))
    expansion_posting = _posting("indeed", "e2", facts=_facts(title="Software Engineer"))
    disabled = _Expansion()
    off_root = tmp_path / "off"
    off_root.mkdir()
    off = _service(off_root, _Search({"Software Developer": (base,)}), extraction=_Extraction(), expansion=disabled)
    off_preferences = off[0].create_preferences(_payload(targets=(SearchTarget(title="Software Developer"),)))
    asyncio.run(off[0].search_jobs(off_preferences.preferences_id, 1))
    assert disabled.calls == []

    on_root = tmp_path / "on"
    on_root.mkdir()
    expansion = _Expansion()
    search = _Search({"Software Developer": (base,), "Software Engineer": (expansion_posting,)})
    enabled = _service(on_root, search, extraction=_Extraction(), expansion=expansion)
    preferences = enabled[0].create_preferences(
        _payload(targets=(SearchTarget(title="Software Developer"),), expand_titles=True)
    )
    outcome = asyncio.run(enabled[0].search_jobs(preferences.preferences_id, 1))
    assert [item.pass_number for item in expansion.calls] == [1, 2]
    assert all(option.base_target.title == "Software Developer" for option in expansion.calls[0].options)
    assert [item.status for item in outcome.expansion] == ["complete", "complete"]
    assert len(search.queries) == 1
    assert outcome.ready_count == 1


class _FlakyRepository(SQLiteJobRepository):
    def __init__(self, database: SQLiteDatabase, *, fail_on: int) -> None:
        super().__init__(database)
        self.fail_on = fail_on
        self.saves = 0

    def save_outcome(self, run: JobSearchRun, job: Job, entry: JobSearchResultEntry) -> None:
        self.saves += 1
        if self.saves == self.fail_on:
            raise PersistenceError("sqlite:transaction_failed")
        super().save_outcome(run, job, entry)


def test_finished_run_cannot_resume(tmp_path: Path) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "done-1"),)})
    service, repo, _ = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.run_id is not None
    assert repo.current_run(preferences.preferences_id) is not None
    with pytest.raises(SearchResumeUnavailable):
        asyncio.run(service.resume_search(preferences.preferences_id, 1, outcome.run_id))


def test_cancelled_discovery_preserves_the_previous_run(tmp_path: Path) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "c-1"),)})
    service, repo, _ = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    first = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert first.run_id is not None

    class _Cancelling:
        async def search(self, query: SearchQuery) -> BoardSearchResult:
            del query
            raise asyncio.CancelledError()

    busy = JobSearchService(
        repository=repo,
        search=_Cancelling(),
        lease=_Lease(),
        extraction=_Extraction(),
        clock=lambda: _FIXED,
    )
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(busy.search_jobs(preferences.preferences_id, 1))
    current = repo.current_run(preferences.preferences_id)
    assert current is not None and current.run_id == first.run_id


def test_write_failure_between_results_keeps_the_earlier_commit_and_resumes(tmp_path: Path) -> None:
    postings = (_posting("indeed", "w-1"), _posting("indeed", "w-2"), _posting("indeed", "w-3"))
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    _seed(db)
    flaky = _FlakyRepository(db, fail_on=2)
    extraction = _Extraction()
    service = JobSearchService(
        repository=flaky,
        search=_Search({"Python Developer": postings}),
        lease=_Lease(),
        extraction=extraction,
        clock=lambda: _FIXED,
    )
    preferences = service.create_preferences(_payload())
    with pytest.raises(PersistenceError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    interrupted = flaky.current_run(preferences.preferences_id)
    assert interrupted is not None
    statuses = [entry.extraction_status for entry in flaky.list_entries(interrupted)]
    assert statuses == ["ready", "pending", "pending"]
    assert len(extraction.calls) == 2

    resumed_extraction = _Extraction()
    resumed = JobSearchService(
        repository=flaky,
        search=_Search({"Python Developer": postings}),
        lease=_Lease(),
        extraction=resumed_extraction,
        clock=lambda: _FIXED,
    )
    outcome = asyncio.run(resumed.resume_search(preferences.preferences_id, 1, interrupted.run_id))
    assert outcome.status == "complete" and outcome.ready_count == 3
    assert len(resumed_extraction.calls) == 2


def test_failed_terminal_read_blocks_inference_without_writes(tmp_path: Path) -> None:
    class _Unreadable(SQLiteJobRepository):
        def identity_candidates(
            self, sources: tuple[JobSourceKey, ...], fingerprints: tuple[JobFingerprint, ...]
        ) -> tuple[Job, ...]:
            del sources, fingerprints
            raise PersistenceError("sqlite:transaction_failed")

    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    _seed(db)
    extraction = _Extraction()
    service = JobSearchService(
        repository=_Unreadable(db),
        search=_Search({"Python Developer": (_posting("indeed", "t-1"),)}),
        lease=_Lease(),
        extraction=extraction,
        clock=lambda: _FIXED,
    )
    preferences = service.create_preferences(_payload())
    with pytest.raises(PersistenceError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert extraction.calls == []
    assert service.list_results(preferences.preferences_id).run_id is None


def test_authorization_assumptions_never_reach_providers_or_model(tmp_path: Path) -> None:
    from job_automation.jobs.models import WorkAuthorizationAssumption

    search = _Search({"Python Developer": (_posting("indeed", "a-1"),)})
    extraction = _Extraction()
    service, _, _ = _service(tmp_path, search, extraction=extraction)
    preferences = service.create_preferences(
        _payload(
            work_authorization_assumptions=(
                WorkAuthorizationAssumption(country_code="CA", assumes_authorized=True),
            )
        )
    )
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert set(search.queries[0].model_dump()) == {
        "query_ordinal",
        "title",
        "country_code",
        "region",
        "city",
        "work_mode",
        "providers",
        "offset",
    }
    assert "assumes_authorized" not in search.queries[0].model_dump_json()
    assert set(extraction.inputs[0].model_dump()) == {"job_id", "job_revision", "description"}
    assert "assumes_authorized" not in extraction.inputs[0].model_dump_json()


def test_seniority_targets_share_one_lookup_and_accept_the_matching_title(tmp_path: Path) -> None:
    search = _Search({"Python Developer": (_posting("indeed", "sen-1"),)})
    service, _, _ = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(
        _payload(
            targets=(
                SearchTarget(title="Python Developer", seniority="entry_junior"),
                SearchTarget(title="Python Developer", seniority="senior"),
            )
        )
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(search.queries) == 1
    assert outcome.status == "complete" and outcome.ready_count == 1


def test_group_eligibility_uses_any_authorized_observation(tmp_path: Path) -> None:
    search = _Search(
        {
            "Python Developer": (
                _posting("indeed", "grp-1", facts=_facts(mode="remote")),
                _posting("linkedin", "grp-2", facts=_facts(mode="onsite")),
            )
        }
    )
    service, _, _ = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete" and outcome.ready_count == 1
    assert outcome.filtered_count == 0


def test_changed_description_invalidates_cached_requirements(tmp_path: Path) -> None:
    first = _Search({"Python Developer": (_posting("indeed", "chg-1"),)})
    service, _, _ = _service(tmp_path, first, extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    initial = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert initial.status == "complete" and initial.ready_count == 1

    changed = _Search(
        {
            "Python Developer": (
                _posting("indeed", "chg-1", description="Updated description. 3+ years of Python required."),
            )
        }
    )
    extraction = _Extraction()
    second = _service(tmp_path, changed, extraction=extraction, seed=False)[0]
    outcome = asyncio.run(second.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete" and outcome.ready_count == 1
    assert len(extraction.calls) == 1


def test_terminal_transition_during_a_run_does_not_stick_the_checkpoint(tmp_path: Path) -> None:
    postings = (_posting("indeed", "term-1"), _posting("indeed", "term-2"))
    search = _Search({"Python Developer": postings})
    service, repo, db = _service(tmp_path, search, extraction=_Extraction(cancel_on_first=True))
    preferences = service.create_preferences(_payload())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    run = repo.current_run(preferences.preferences_id)
    assert run is not None and run.phase == "interrupted_preparing"
    first_job = repo.list_entries(run)[0].job_id
    record = TerminalJobRecord(
        status="SKIPPED",
        source=JobSourceKey(provider="indeed", provider_job_id="term-1"),
        recorded_at=_FIXED,
    )
    with db.transaction() as con:
        con.execute(
            "UPDATE jobs SET terminal_json = ? WHERE job_id = ?", (record.model_dump_json(), first_job)
        )

    extraction = _Extraction()
    resumed = _service(tmp_path, search, extraction=extraction, seed=False)[0]
    outcome = asyncio.run(resumed.resume_search(preferences.preferences_id, 1, run.run_id))
    assert outcome.status == "complete" and outcome.ready_count == 1
    assert len(extraction.calls) == 1
    current = repo.current_run(preferences.preferences_id)
    assert current is not None and current.phase == "complete"


def test_job_changed_by_another_profile_finalizes_the_interrupted_run(tmp_path: Path) -> None:
    postings = (_posting("indeed", "cross-1"), _posting("indeed", "cross-2"))
    service, repo, _ = _service(
        tmp_path,
        _Search({"Python Developer": postings}),
        extraction=_Extraction(cancel_on_first=True),
    )
    preferences = service.create_preferences(_payload())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    run = repo.current_run(preferences.preferences_id)
    assert run is not None

    changed = tuple(
        _posting("indeed", f"cross-{index}", description="Another profile updated this text. 3+ years Python.")
        for index in (1, 2)
    )
    other = _service(tmp_path, _Search({"Python Developer": changed}), extraction=_Extraction(), seed=False)[0]
    other_preferences = other.create_preferences(_payload())
    asyncio.run(other.search_jobs(other_preferences.preferences_id, 1))

    resumed = _service(tmp_path, _Search({"Python Developer": postings}), extraction=_Extraction(), seed=False)[0]
    outcome = asyncio.run(resumed.resume_search(preferences.preferences_id, 1, run.run_id))
    assert outcome.status == "partial" and outcome.unresolved_count == 2


def test_partial_queue_cannot_resume(tmp_path: Path) -> None:
    postings = (_posting("indeed", "part-1"), _posting("indeed", "part-2"))
    search = _Search({"Python Developer": postings})
    service, repo, db = _service(tmp_path, search, extraction=_Extraction(cancel_on_first=True))
    preferences = service.create_preferences(_payload())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    run = repo.current_run(preferences.preferences_id)
    assert run is not None and run.expected_queue_count == 2
    with db.transaction() as con:
        con.execute(
            "DELETE FROM job_search_results WHERE run_id = ? AND queue_position = 2", (run.run_id,)
        )
    with pytest.raises(SearchResumeUnavailable):
        asyncio.run(
            _service(tmp_path, search, extraction=_Extraction(), seed=False)[0].resume_search(
                preferences.preferences_id, 1, run.run_id
            )
        )


def test_model_context_overflow_is_reported_as_too_large(tmp_path: Path) -> None:
    from job_automation.shared.llm import LLMContextOverflow

    service, repo, _ = _service(
        tmp_path,
        _Search({"Python Developer": (_posting("indeed", "ctx-1"),)}),
        extraction=_Extraction(error=LLMContextOverflow("jobs:context_budget_insufficient")),
    )
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "partial" and outcome.unresolved_count == 1
    run = repo.current_run(preferences.preferences_id)
    assert run is not None
    assert repo.list_entries(run)[0].reason == "description_too_large_for_model"


class _ConcurrentWriter:
    prompt_version = "jobs-extract-requirements-v1"
    model_contract = "fake-model|ctx=8192|max=1500|v1"

    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls = 0

    async def extract(self, request: JobExtractionInput) -> JobRequirements:
        del request
        self.calls += 1
        connection = sqlite3.connect(self.path, timeout=1)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE candidates SET updated_at = updated_at WHERE candidate_id = 'candidate'"
            )
            connection.commit()
        finally:
            connection.close()
        return JobRequirements(
            schema_version=1, coverage="none_stated", administrative=(), professional=(), experience=()
        )


def test_a_second_sqlite_writer_commits_during_a_model_wait(tmp_path: Path) -> None:
    writer = _ConcurrentWriter(tmp_path / "application.db")
    service, _, _ = _service(
        tmp_path, _Search({"Python Developer": (_posting("indeed", "wal-1"),)}), extraction=writer
    )
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete" and outcome.ready_count == 1
    assert writer.calls == 1


def test_cleanup_preserves_terminal_identity_and_other_profile_results(tmp_path: Path) -> None:
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    _seed(db)
    repo = SQLiteJobRepository(db)

    def build(search: _Search) -> JobSearchService:
        return JobSearchService(
            repository=repo,
            search=search,
            lease=_Lease(),
            extraction=_Extraction(),
            clock=lambda: _FIXED,
        )

    owner = build(_Search({"Python Developer": (_posting("indeed", "cln-a"),)}))
    other = build(_Search({"Python Developer": (_posting("indeed", "cln-b"),)}))
    owner_preferences = owner.create_preferences(_payload())
    other_preferences = other.create_preferences(_payload())
    assert asyncio.run(owner.search_jobs(owner_preferences.preferences_id, 1)).run_id is not None
    assert asyncio.run(other.search_jobs(other_preferences.preferences_id, 1)).run_id is not None

    owner_run = repo.current_run(owner_preferences.preferences_id)
    assert owner_run is not None
    terminal_job = repo.list_entries(owner_run)[0].job_id
    record = TerminalJobRecord(
        status="SKIPPED",
        source=JobSourceKey(provider="indeed", provider_job_id="cln-a"),
        recorded_at=_FIXED,
    )
    with db.transaction() as con:
        con.execute(
            "UPDATE jobs SET terminal_json = ? WHERE job_id = ?", (record.model_dump_json(), terminal_job)
        )
    other.replace_preferences(owner_preferences.preferences_id, 1, _payload(expand_titles=True))
    repo.cleanup_superseded()
    repo.cleanup_orphaned()

    results = other.list_results(other_preferences.preferences_id)
    assert len(results.ready) == 1 and len(results.prepared) == 1
    with db.transaction(write=False) as con:
        preserved = con.execute(
            "SELECT terminal_json, description_json FROM jobs WHERE job_id = ?", (terminal_job,)
        ).fetchone()
    assert preserved is not None and preserved["terminal_json"] is not None


@pytest.mark.parametrize("order", [("remote", "onsite"), ("onsite", "remote")])
def test_scope_order_does_not_lose_a_vacancy_returned_by_both_scopes(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    remote_facts = _facts(mode="remote").model_copy(update={"remote_country_codes": ("CA",)})
    remote = _posting("indeed", "scope-1", facts=remote_facts, description="Remote description. 3+ years Python.")
    onsite = _posting("indeed", "scope-1", facts=_facts(mode="onsite"), description="Onsite description.")
    search = _ScopeSearch({"remote": (remote,), "onsite": (onsite,)})
    service, _, _ = _service(tmp_path, search, extraction=_Extraction())
    scopes = {
        "remote": SearchScope(country_code="CA", work_mode="remote"),
        "onsite": SearchScope(
            country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"
        ),
    }
    preferences = service.create_preferences(
        _payload(scopes=tuple(scopes[mode] for mode in order))
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(search.queries) == 2
    assert outcome.status == "complete" and outcome.ready_count == 1


def test_ineligible_source_description_is_not_stored(tmp_path: Path) -> None:
    remote_facts = _facts(mode="remote").model_copy(update={"remote_country_codes": ("CA",)})
    remote = _posting("linkedin", "elig-2", facts=remote_facts, description="REMOTE-ONLY text.")
    onsite = _posting("indeed", "elig-1", facts=_facts(mode="onsite"), description=None, issue="missing")
    extraction = _Extraction()
    service, _, db = _service(
        tmp_path, _ScopeSearch({"onsite": (onsite, remote)}), extraction=extraction
    )
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "partial" and outcome.unresolved_count == 1
    assert outcome.ready_count == 0 and extraction.calls == []
    with db.transaction(write=False) as con:
        rows = con.execute("SELECT description_json, requirements_json FROM jobs").fetchall()
    assert rows and all(row["description_json"] is None for row in rows)


def test_overlapping_scopes_do_not_hold_the_same_board_row(tmp_path: Path) -> None:
    hybrid = _posting("indeed", "overlap-1", facts=_facts(mode=None))
    onsite = _posting("indeed", "overlap-1", facts=_facts(mode="onsite"))
    search = _ScopeSearch({"hybrid": (hybrid,), "onsite": (onsite,)})
    service, _, _ = _service(tmp_path, search, extraction=_Extraction())
    preferences = service.create_preferences(
        _payload(
            scopes=(
                SearchScope(country_code="CA", work_mode="hybrid", region="Ontario", city="Toronto"),
                SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
            )
        )
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.ready_count == 1 and outcome.identity_held_count == 0


def test_resume_finalizes_a_crash_left_preparing_run(tmp_path: Path) -> None:
    postings = (_posting("indeed", "crash-1"), _posting("indeed", "crash-2"))
    search = _Search({"Python Developer": postings})
    service, repo, db = _service(tmp_path, search, extraction=_Extraction(cancel_on_first=True))
    preferences = service.create_preferences(_payload())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    run = repo.current_run(preferences.preferences_id)
    assert run is not None
    with db.transaction() as con:
        con.execute(
            "UPDATE job_search_runs SET phase = 'preparing' WHERE run_id = ?", (run.run_id,)
        )
    extraction = _Extraction()
    resumed = _service(tmp_path, search, extraction=extraction, seed=False)[0]
    outcome = asyncio.run(resumed.resume_search(preferences.preferences_id, 1, run.run_id))
    assert outcome.status == "complete" and outcome.ready_count == 2
    assert len(extraction.calls) == 2


def test_paused_board_reports_partial_instead_of_complete(tmp_path: Path) -> None:
    class _PausedBoard:
        async def search(self, query: SearchQuery) -> BoardSearchResult:
            return BoardSearchResult(
                postings=(_posting("indeed", "pause-1"),),
                coverage=(
                    LookupCoverage(
                        query_ordinal=query.query_ordinal,
                        provider="indeed",
                        status="exhausted_supported_search",
                    ),
                    LookupCoverage(
                        query_ordinal=query.query_ordinal,
                        provider="linkedin",
                        status="rate_limited",
                    ),
                ),
            )

    service, _, _ = _service(tmp_path, _PausedBoard(), extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "partial" and outcome.ready_count == 1


def test_corrupt_stored_coverage_cannot_report_complete(tmp_path: Path) -> None:
    service, repo, db = _service(
        tmp_path, _Search({"Python Developer": (_posting("indeed", "bad-json-1"),)}), extraction=_Extraction()
    )
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete"
    run = repo.current_run(preferences.preferences_id)
    assert run is not None
    with db.transaction() as con:
        con.execute(
            "UPDATE job_search_runs SET phase = 'preparing', coverage_json = '{' WHERE run_id = ?",
            (run.run_id,),
        )
    resumed = _service(tmp_path, _Search({}), extraction=_Extraction(), seed=False)[0]
    recovered = asyncio.run(resumed.resume_search(preferences.preferences_id, 1, run.run_id))
    assert recovered.status == "partial"


def test_selected_expansion_title_issues_one_extra_bounded_lookup(tmp_path: Path) -> None:
    base = _posting("indeed", "x1", facts=_facts(title="Software Developer"))
    alias = _posting("indeed", "x2", facts=_facts(title="Software Engineer"))
    search = _Search({"Software Developer": (base,), "Software Engineer": (alias,)})
    expansion = _Expansion(select=True)
    service, _, _ = _service(tmp_path, search, extraction=_Extraction(), expansion=expansion)
    preferences = service.create_preferences(
        _payload(targets=(SearchTarget(title="Software Developer"),), expand_titles=True)
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert [item.pass_number for item in expansion.calls] == [1, 2]
    assert [item.status for item in outcome.expansion] == ["complete", "complete"]
    assert [query.title for query in search.queries] == ["Software Developer", "Software Engineer"]
    assert outcome.ready_count == 2


def test_partial_rows_from_rate_limited_boards_still_produce_a_partial_run(tmp_path: Path) -> None:
    class _Limited:
        async def search(self, query: SearchQuery) -> BoardSearchResult:
            return BoardSearchResult(
                postings=(_posting("indeed", "limited-1"),),
                coverage=tuple(
                    LookupCoverage(
                        query_ordinal=query.query_ordinal,
                        provider=provider,
                        status="rate_limited",
                    )
                    for provider in query.providers
                ),
            )

    service, _, _ = _service(tmp_path, _Limited(), extraction=_Extraction())
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "partial" and outcome.run_id is not None
    assert outcome.ready_count == 1


def test_canonical_indeed_identity_and_owned_content_survive_an_alias_only_discovery(
    tmp_path: Path,
) -> None:
    facts = _facts()
    indeed = _posting("indeed", "stable-1", facts=facts)
    linkedin = _posting("linkedin", "stable-2", facts=facts)
    owner = _service(
        tmp_path, _Search({"Python Developer": (indeed, linkedin)}), extraction=_Extraction()
    )
    preferences = owner[0].create_preferences(_payload())
    first = asyncio.run(owner[0].search_jobs(preferences.preferences_id, 1))
    assert first.status == "complete" and first.ready_count == 1
    run = owner[1].current_run(preferences.preferences_id)
    assert run is not None
    entry = owner[1].list_entries(run)[0]
    original = owner[1].read_ready(run, entry.job_id)
    assert original.canonical_source == indeed.alias.source
    assert original.description is not None and original.description.source == indeed.alias.source

    # A second profile rediscovers only the LinkedIn alias of the same vacancy.
    other = _service(
        tmp_path, _Search({"Python Developer": (linkedin,)}), extraction=_Extraction(), seed=False
    )
    other_preferences = other[0].create_preferences(_payload())
    rediscovered = asyncio.run(other[0].search_jobs(other_preferences.preferences_id, 1))
    assert rediscovered.status == "complete" and rediscovered.ready_count == 1

    current = owner[1].current_run(preferences.preferences_id)
    assert current is not None
    owner_entry = owner[1].list_entries(current)[0]
    assert (owner_entry.extraction_status, owner_entry.reason) == ("ready", None)
    updated = owner[1].read_ready(current, entry.job_id)
    assert updated.canonical_source == indeed.alias.source
    assert updated.revision == original.revision
    assert updated.description is not None and updated.description.source == indeed.alias.source


@pytest.mark.parametrize("order", [("remote", "onsite"), ("onsite", "remote")])
def test_scope_eligibility_uses_each_projection_and_not_the_merged_row(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    remote_facts = _facts(mode="remote").model_copy(
        update={"remote_country_codes": ("CA",), "posted_on": date(2025, 1, 1)}
    )
    onsite_facts = _facts(mode="onsite").model_copy(update={"posted_on": date(2026, 1, 4)})
    remote = _posting(
        "indeed", "cut-1", facts=remote_facts, description="Stale remote text. Python required."
    )
    onsite = _posting(
        "indeed", "cut-1", facts=onsite_facts, description="Current onsite text. Python required."
    )
    search = _ScopeSearch({"remote": (remote,), "onsite": (onsite,)})
    service, _, _ = _service(tmp_path, search, extraction=_Extraction())
    scopes = {
        "remote": SearchScope(country_code="CA", work_mode="remote"),
        "onsite": SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
    }
    preferences = service.create_preferences(
        _payload(scopes=tuple(scopes[mode] for mode in order), maximum_posting_age_days=7)
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete" and outcome.ready_count == 1
    prepared = service.list_results(preferences.preferences_id).prepared[0]
    assert prepared.posting.posted_on == date(2026, 1, 4)
    assert prepared.description is not None
    assert prepared.description.text == "Current onsite text. Python required."


def test_scope_order_stores_the_same_projection_and_description(tmp_path: Path) -> None:
    snapshots: list[tuple[str, str | None]] = []
    for index, order in enumerate((("remote", "onsite"), ("onsite", "remote"))):
        root = tmp_path / str(index)
        root.mkdir()
        remote_facts = _facts(mode="remote").model_copy(update={"remote_country_codes": ("CA",)})
        remote = _posting(
            "indeed", "det-1", facts=remote_facts, description="Remote description. Python required."
        )
        onsite = _posting(
            "indeed", "det-1", facts=_facts(mode="onsite"), description="Onsite description. Python required."
        )
        search = _ScopeSearch({"remote": (remote,), "onsite": (onsite,)})
        service, _, _ = _service(root, search, extraction=_Extraction())
        scopes = {
            "remote": SearchScope(country_code="CA", work_mode="remote"),
            "onsite": SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
        }
        preferences = service.create_preferences(_payload(scopes=tuple(scopes[mode] for mode in order)))
        outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
        assert outcome.ready_count == 1
        prepared = service.list_results(preferences.preferences_id).prepared[0]
        snapshots.append(
            (
                prepared.posting.model_dump_json(),
                prepared.description.model_dump_json() if prepared.description is not None else None,
            )
        )
    assert snapshots[0] == snapshots[1]


def test_identity_grouping_is_independent_of_scope_order_for_conflicting_projections(
    tmp_path: Path,
) -> None:
    snapshots: list[tuple[str, str, str | None]] = []
    for index, order in enumerate((("onsite", "remote"), ("remote", "onsite"))):
        root = tmp_path / str(index)
        root.mkdir()
        onsite = _posting(
            "indeed", "order-1", facts=_facts(title="Python Developer", mode="onsite")
        )
        linkedin = _posting(
            "linkedin", "order-2", facts=_facts(title="Python Developer", mode="onsite")
        )
        remote_facts = JobPostingFacts(
            title="Python Developer",
            company="Example",
            location=JobLocation(country_code="CA"),
            work_mode="remote",
            remote_country_codes=("CA",),
        )
        remote = _posting("indeed", "order-1", facts=remote_facts)
        search = _ScopeSearch({"onsite": (onsite, linkedin), "remote": (remote,)})
        service, _, _ = _service(root, search, extraction=_Extraction())
        scopes = {
            "remote": SearchScope(country_code="CA", work_mode="remote"),
            "onsite": SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
        }
        preferences = service.create_preferences(_payload(scopes=tuple(scopes[mode] for mode in order)))
        outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
        assert outcome.ready_count == 1 and outcome.identity_held_count == 0
        job = service.list_results(preferences.preferences_id).prepared[0]
        observed_fingerprint = job.fingerprint
        assert observed_fingerprint is not None
        assert {alias.source.provider for alias in job.aliases} == {"indeed", "linkedin"}
        snapshots.append(
            (
                observed_fingerprint.model_dump_json(),
                job.posting.model_dump_json(),
                job.description.model_dump_json() if job.description is not None else None,
            )
        )
    assert snapshots[0] == snapshots[1]


def test_expansion_covers_every_selected_seniority_in_one_lookup(tmp_path: Path) -> None:
    junior = _posting("indeed", "lvl-1", facts=_facts(title="Junior Applied Scientist"))
    senior = _posting("indeed", "lvl-2", facts=_facts(title="Senior Applied Scientist"))
    search = _Search({"Applied Scientist": (junior, senior)})
    service, _, _ = _service(
        tmp_path, search, extraction=_Extraction(), expansion=_SelectPassOne()
    )
    preferences = service.create_preferences(
        _payload(
            targets=(
                SearchTarget(title="Data Scientist", seniority="entry_junior"),
                SearchTarget(title="Data Scientist", seniority="senior"),
            ),
            expand_titles=True,
        )
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert [query.title for query in search.queries].count("Applied Scientist") == 1
    assert outcome.status == "complete" and outcome.ready_count == 2


class _FakeLookupRunner:
    def __init__(self, rows: tuple[dict[str, object], ...]) -> None:
        self.rows = rows
        self.requests: list[LookupRequest] = []

    def run(self, request: LookupRequest) -> LookupRows:
        self.requests.append(request)
        return LookupRows(rows=self.rows)

    def close(self) -> None:
        return None


def _jobspy_row(job_id: str, *, is_remote: bool | None) -> dict[str, object]:
    return {
        "id": job_id,
        "site": "indeed",
        "job_url": f"https://www.indeed.com/viewjob?jk={job_id}",
        "job_url_direct": None,
        "title": "Python Developer",
        "company": "Example Corp",
        "location": "Toronto, ON, Canada",
        "date_posted": date(2026, 1, 1),
        "interval": "yearly",
        "min_amount": 120000.0,
        "max_amount": 160000.0,
        "currency": "CAD",
        "salary_source": "direct_data",
        "is_remote": is_remote,
        "description": "<p>Python and SQL required.</p>",
    }


def test_hybrid_only_profile_admits_jobspy_non_remote_and_rejects_remote_or_unknown(
    tmp_path: Path,
) -> None:
    runner = _FakeLookupRunner(
        (
            _jobspy_row("hyb-nonremote", is_remote=False),
            _jobspy_row("hyb-remote", is_remote=True),
            _jobspy_row("hyb-unknown", is_remote=None),
        )
    )
    adapter = JobSpyAdapter(runner=runner)
    service, _, _ = _service(tmp_path, adapter, extraction=_Extraction())
    preferences = service.create_preferences(
        _payload(
            scopes=(SearchScope(country_code="CA", work_mode="hybrid", region="Ontario", city="Toronto"),)
        )
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete"
    assert outcome.ready_count == 1
    assert outcome.filtered_count == 2
    prepared = service.list_results(preferences.preferences_id).prepared
    assert len(prepared) == 1
    assert prepared[0].canonical_source == JobSourceKey(provider="indeed", provider_job_id="hyb-nonremote")


def test_overlapping_hybrid_and_onsite_scopes_through_jobspy_produce_one_ready_job(
    tmp_path: Path,
) -> None:
    runner = _FakeLookupRunner((_jobspy_row("overlap-hyb-1", is_remote=False),))
    adapter = JobSpyAdapter(runner=runner)
    service, _, _ = _service(tmp_path, adapter, extraction=_Extraction())
    preferences = service.create_preferences(
        _payload(
            scopes=(
                SearchScope(country_code="CA", work_mode="hybrid", region="Ontario", city="Toronto"),
                SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
            )
        )
    )
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.status == "complete"
    assert outcome.ready_count == 1
    assert outcome.identity_held_count == 0


# --- Stage 02 match loop (S02-01, 04, 05, 06, 07, 10) ---------------------------------------------------------------
def _ev(quote: str) -> JobEvidence:
    return JobEvidence(quote=quote)


def _reqs(*names: str) -> JobRequirements:
    if not names:
        return JobRequirements(
            schema_version=1, coverage="none_stated", administrative=(), professional=(), experience=()
        )
    group = ProfessionalGroup(
        importance="required",
        operator="all_of",
        terms=tuple(ProfessionalTerm(kind="skill", name=name, evidence=_ev(name)) for name in names),
        evidence=_ev(" and ".join(names)),
    )
    return JobRequirements(
        schema_version=1, coverage="requirements_found", administrative=(), professional=(group,), experience=()
    )


class _Scripted:
    prompt_version = "jobs-extract-requirements-v2"
    model_contract = "fake-model|ctx=8192|max=1500|v2"

    def __init__(self, *results: JobRequirements | Exception, repaired: bool = False) -> None:
        self.results = list(results)
        self.repaired = repaired
        self.calls: list[str] = []

    async def extract(self, request: JobExtractionInput) -> JobRequirements:
        self.calls.append(request.description.text)
        item = self.results[min(len(self.calls), len(self.results)) - 1]
        if isinstance(item, Exception):
            raise item
        return item


class _Employer:
    def __init__(self, text: str | None) -> None:
        self.text = text
        self.urls: list[str] = []

    async def fetch_text(self, url: str) -> str | None:
        self.urls.append(url)
        return self.text


def _match_service(
    tmp_path: Path,
    search: JobSearchPort,
    extraction: JobExtractionPort,
    *,
    employer: _Employer | None = None,
    expansion: _Expansion | None = None,
    should_end: Callable[[], bool] | None = None,
    seed: bool = True,
) -> JobSearchService:
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    if seed:
        _seed(db)
    return JobSearchService(
        repository=SQLiteJobRepository(db),
        search=search,
        lease=_Lease(),
        extraction=extraction,
        expansion=expansion,
        clock=lambda: _FIXED,
        employer=employer,
        evidence=lambda: (lambda q: q.name == "Python", ()),
        should_end=should_end,
    )


def _direct(provider_id: str, url: str = "https://careers.example.com/jobs/7") -> ProviderPosting:
    return _posting("indeed", provider_id).model_copy(update={"apply_url": url})


def test_cache_hit_zero_calls_and_fresh_then_hit_label(tmp_path: Path) -> None:
    """S02-01, S02-06"""
    search = _Search({"Python Developer": (_posting("indeed", "m1"),)})
    first = _Scripted(_reqs("Python"))
    service = _match_service(tmp_path, search, first)
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(first.calls) == 1
    assert [e.cache for e in service.list_results(preferences.preferences_id).ready] == ["fresh"]

    again = _Scripted(_reqs("Python"))
    service = _match_service(tmp_path, search, again, seed=False)
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert again.calls == [] and outcome.ready_count == 1
    assert [e.cache for e in service.list_results(preferences.preferences_id).ready] == ["hit"]


def test_invalid_twice_run_only_skip_reason_and_reappears(tmp_path: Path) -> None:
    """S02-01, S02-06"""
    search = _Search({"Python Developer": (_posting("indeed", "m2"),)})
    failing = _Scripted(InvalidJobRequirements("jobs:invalid_requirements"))
    service = _match_service(tmp_path, search, failing)
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert outcome.unresolved_count == 1
    assert [e.reason for e in service.list_results(preferences.preferences_id).unresolved] == ["invalid_requirements"]
    retry = _Scripted(_reqs("Python"))
    service = _match_service(tmp_path, search, retry, seed=False)
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(retry.calls) == 1


def test_empty_requirements_fetch_employer_once_then_skip_reason(tmp_path: Path) -> None:
    """S02-07"""
    search = _Search({"Python Developer": (_direct("m3"),)})
    extraction = _Scripted(_reqs())
    employer = _Employer("Employer page with different text. Python required.")
    service = _match_service(tmp_path, search, extraction, employer=employer)
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert employer.urls == ["https://careers.example.com/jobs/7"]
    assert len(extraction.calls) == 2
    assert [e.reason for e in service.list_results(preferences.preferences_id).unresolved] == [
        "no_scorable_qualifications"
    ]


def test_empty_requirements_same_employer_text_does_not_re_extract(tmp_path: Path) -> None:
    """S02-07"""
    posting = _direct("m4")
    search = _Search({"Python Developer": (posting,)})
    extraction = _Scripted(_reqs())
    employer = _Employer(posting.description)
    service = _match_service(tmp_path, search, extraction, employer=employer)
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(employer.urls) == 1 and len(extraction.calls) == 1


def test_empty_requirements_new_employer_text_with_requirements_is_scored(tmp_path: Path) -> None:
    """S02-07"""
    search = _Search({"Python Developer": (_direct("m5"),)})
    extraction = _Scripted(_reqs(), _reqs("Python"))
    service = _match_service(tmp_path, search, extraction, employer=_Employer("Full employer text."))
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    ready = service.list_results(preferences.preferences_id).ready
    assert [(e.route, e.score) for e in ready] == [("advance", 100.0)]


def test_applied_skipped_zero_calls_run_skip_reappears(tmp_path: Path) -> None:
    """S02-05"""
    first_search = _Search({"Python Developer": (_direct("m6", "https://careers.example.com/jobs/7?utm_source=a"),)})
    service = _match_service(tmp_path, first_search, _Scripted(_reqs("Python")))
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    db = SQLiteDatabase(tmp_path / "application.db")
    with db.transaction() as con:
        stored = con.execute("SELECT fingerprint FROM jobs").fetchone()[0]
    record = TerminalJobRecord(
        status="APPLIED",
        source=JobSourceKey(provider="indeed", provider_job_id="m6"),
        fingerprint=JobFingerprint.model_validate_json(stored),
        recorded_at=datetime(2025, 12, 1, tzinfo=UTC),
    )
    with db.transaction() as con:
        con.execute(
            "UPDATE jobs SET terminal_json = ?, terminal_fingerprint = fingerprint", (record.model_dump_json(),)
        )
    other = _Search({"Python Developer": (_direct("m7", "https://careers.example.com/jobs/7?gclid=zz"),)})
    extraction = _Scripted(_reqs("Python"))
    service = _match_service(tmp_path, other, extraction, seed=False)
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert extraction.calls == [] and outcome.terminal_excluded_count == 1


def test_expansion_only_on_empty_then_second_then_end(tmp_path: Path) -> None:
    """S02-10"""
    base = _posting("indeed", "x1", facts=_facts(title="Software Developer"))
    payload = _payload(targets=(SearchTarget(title="Software Developer"),), expand_titles=True)
    (tmp_path / "a").mkdir()
    with_rows = _Expansion()
    service = _match_service(
        tmp_path / "a", _Search({"Software Developer": (base,)}), _Scripted(_reqs("Python")), expansion=with_rows
    )
    asyncio.run(service.search_jobs(service.create_preferences(payload).preferences_id, 1))
    assert with_rows.calls == []

    (tmp_path / "b").mkdir()
    empty = _SelectPassOne()
    calls: list[int] = []
    original = empty.propose

    async def spy(request: ExpansionRequest) -> ExpansionProposal:
        calls.append(request.pass_number)
        return await original(request)

    empty.propose = spy  # type: ignore[method-assign]
    search = _Search({})
    service = _match_service(tmp_path / "b", search, _Scripted(_reqs("Python")), expansion=empty)
    outcome = asyncio.run(service.search_jobs(service.create_preferences(payload).preferences_id, 1))
    assert calls == [1, 2] and [e.status for e in outcome.expansion] == ["complete", "complete"]

    (tmp_path / "c").mkdir()
    found = _SelectPassOne()
    search = _Search({"Software Engineer": (_posting("indeed", "x2", facts=_facts(title="Software Engineer")),)})
    service = _match_service(tmp_path / "c", search, _Scripted(_reqs("Python")), expansion=found)
    outcome = asyncio.run(service.search_jobs(service.create_preferences(payload).preferences_id, 1))
    assert outcome.ready_count == 1 and [e.pass_number for e in outcome.expansion] == [1]


def test_end_stops_new_postings_after_active(tmp_path: Path) -> None:
    """S02-10"""
    search = _Search({"Python Developer": (_posting("indeed", "e1"), _posting("indeed", "e2"))})
    extraction = _Scripted(_reqs("Python"))
    service = _match_service(tmp_path, search, extraction, should_end=lambda: len(extraction.calls) >= 1)
    preferences = service.create_preferences(_payload())
    outcome = asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(extraction.calls) == 1
    assert (outcome.status, outcome.ready_count, outcome.pending_count) == ("interrupted", 1, 1)

    (tmp_path / "x").mkdir()
    expansion = _Expansion()
    quiet = _Search({})
    service = _match_service(
        tmp_path / "x", quiet, extraction, expansion=expansion, should_end=lambda: len(quiet.queries) >= 1
    )
    payload = _payload(expand_titles=True)
    asyncio.run(service.search_jobs(service.create_preferences(payload).preferences_id, 1))
    assert expansion.calls == [] and len(quiet.queries) == 1


def test_entry_has_route_score_gaps_eligibility_cache(tmp_path: Path) -> None:
    """S02-04"""
    search = _Search({"Python Developer": (_posting("indeed", "r1"),)})
    service = _match_service(tmp_path, search, _Scripted(_reqs("Python", "SQL"), repaired=True))
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    (entry,) = service.list_results(preferences.preferences_id).ready
    assert (entry.route, entry.score, entry.gaps, entry.eligibility, entry.cache) == (
        "close", 50.0, ("SQL",), "met", "repaired"
    )


def test_employer_text_fetch_sanitizes_and_degrades_to_none() -> None:
    """S02-07"""
    import httpx

    from job_automation.infrastructure.employer_text import HttpEmployerText

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ok":
            return httpx.Response(200, text="<html><body><p>Python required</p></body></html>")
        if request.url.path == "/boom":
            raise httpx.ConnectError("down")
        return httpx.Response(404, text="gone")

    port = HttpEmployerText(max_bytes=10_000, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    async def fetch(path: str) -> str | None:
        return await port.fetch_text(f"https://careers.example.com{path}")

    assert asyncio.run(fetch("/ok")) == "Python required"
    assert asyncio.run(fetch("/missing")) is None
    assert asyncio.run(fetch("/boom")) is None
    assert asyncio.run(port.fetch_text("ftp://careers.example.com/ok")) is None


def test_employer_text_ignores_redirect_to_linkedin() -> None:
    import asyncio

    import httpx

    from job_automation.infrastructure.employer_text import HttpEmployerText

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "jobs.example.com":
            return httpx.Response(302, headers={"location": "https://www.linkedin.com/jobs/view/1"})
        return httpx.Response(200, text="Requirements: Python")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    port = HttpEmployerText(max_bytes=10_000, client=client)
    assert asyncio.run(port.fetch_text("https://jobs.example.com/apply/1")) is None


# S10-06
def test_incomplete_partial_is_stored_but_never_reused_or_scored(tmp_path: Path) -> None:
    import sqlite3  # noqa: PLC0415

    from job_automation.jobs.contracts import IncompleteJobRequirements  # noqa: PLC0415

    search = _Search({"Python Developer": (_posting("indeed", "pt1"),)})
    error = IncompleteJobRequirements("jobs:incomplete_requirements")
    error.partial = _reqs("Python")
    service = _match_service(tmp_path, search, _Scripted(error))
    preferences = service.create_preferences(_payload())
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    results = service.list_results(preferences.preferences_id)
    assert [e.reason for e in results.unresolved] == ["incomplete_requirements"] and not results.ready
    with sqlite3.connect(tmp_path / "application.db") as con:
        stored = con.execute("SELECT requirements_json FROM jobs").fetchone()[0]
    assert stored is not None and "|partial" in stored

    retry = _Scripted(_reqs("Python"))
    service = _match_service(tmp_path, search, retry, seed=False)
    asyncio.run(service.search_jobs(preferences.preferences_id, 1))
    assert len(retry.calls) == 1
    assert [e.cache for e in service.list_results(preferences.preferences_id).ready] == ["fresh"]


def test_run_report_shows_partial_counts_only_for_a_valid_draft(tmp_path: Path) -> None:
    import importlib  # noqa: PLC0415

    from job_automation.run_benchmark import drive  # noqa: PLC0415

    cli = importlib.import_module("test_job_search_cli")
    incomplete = {"schema_version": 1, "coverage": "incomplete", "administrative": [], "professional": [],
                  "experience": []}  # fmt: skip
    case = cli._case({**cli._posting("p1"), "description": "We need 5+ years of Python."}, cli._posting("p2"))
    case["responses"]["MODEL_EXTRACT"] = [incomplete, incomplete]
    case["inputs"] = []
    report, _ = drive(case, tmp_path)
    assert len(report["postings"]) == 2
    assert {"administrative": 0, "professional": 0, "experience": 1} in [p.get("partial") for p in report["postings"]]


def test_job_search_extractor_receives_catalog_names_and_aliases(tmp_path: Path) -> None:  # S10-04
    from job_automation.bootstrap import build_job_search_container
    from job_automation.config import AppSettings
    from job_automation.infrastructure.llm.job_inference import LLMJobRequirementsExtractor
    from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
    from job_automation.skills.models import CanonicalSkill

    settings = AppSettings(app_data_root=tmp_path / "application")
    settings.app_data_root.mkdir(parents=True)
    seeded = SQLiteDatabase(settings.app_data_root / "application.db")
    seeded.apply_migrations()
    SQLiteSkillRepository(seeded).upsert_skill(
        CanonicalSkill(skill_id="sk-synthetic", canonical_name="Synthetic Tool", aliases=("Synth Alias",))
    )
    container = build_job_search_container(settings, search_port=_Search({}))
    try:
        extractor = container.service.extraction
        assert isinstance(extractor, LLMJobRequirementsExtractor)
        assert "Synthetic Tool" in extractor.skill_names
        assert "Synth Alias" in extractor.skill_names
    finally:
        container.close()
