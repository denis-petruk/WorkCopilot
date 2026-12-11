"""Job search orchestration: saved profile, discovery, checkpoints and preparation."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Literal, cast

from pydantic import ValidationError

from job_automation.jobs.contracts import (
    EmployerTextPort,
    ExpansionOption,
    ExpansionOutcome,
    ExpansionRequest,
    IncompleteJobRequirements,
    InvalidJobRequirements,
    JobDescriptionTooLarge,
    JobExpansionError,
    JobExtractionError,
    JobExtractionInput,
    JobExtractionPort,
    JobQueryExpansionPort,
    JobRepositoryPort,
    JobSearchPort,
    JobSearchResultEntry,
    JobSearchRun,
    ListJobResults,
    LookupCoverage,
    QueuedJob,
    RunJobSearch,
    RunPhase,
    SearchBusy,
    SearchLeasePort,
    SearchQuery,
    UnresolvedReason,
)
from job_automation.jobs.models import (
    Job,
    JobAlias,
    JobDescription,
    JobPreferences,
    JobPreferencesPayload,
    JobRequirements,
    JobRequirementsSnapshot,
    JobSourceKey,
    ProviderPosting,
    SearchScope,
    SearchTarget,
)
from job_automation.jobs.policies import (
    AuthorizationFact,
    Qualification,
    QueueCandidate,
    TitleOption,
    expansion_options,
    fingerprint,
    identity_fingerprint,
    matches_keywords,
    matches_scope,
    normalize_label,
    order_queue,
    resolve_identities,
    score_requirements,
    title_level,
    work_eligibility,
)
from job_automation.jobs.policies import route as route_for
from job_automation.shared.errors import CandidateNotFoundError, DomainError, StaleRevisionError
from job_automation.shared.ids import stable_id
from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMError,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
)

Provider = Literal["indeed", "linkedin"]
Evidence = Callable[[], tuple[Callable[[Qualification], bool], Sequence[AuthorizationFact]]]
_ISSUE_REASON: dict[str, UnresolvedReason] = {
    "needs_human": "needs_human",
    "oversize": "incomplete_description",
    "incomplete": "incomplete_description",
    "missing": "missing_description",
}


@dataclass(frozen=True, slots=True)
class _Observation:
    """One authorized lookup context that returned a posting."""

    posting: ProviderPosting
    target: SearchTarget
    scope: SearchScope
    pass_number: int
    query_ordinal: int
    provider_ordinal: int


@dataclass(slots=True)
class _MergedObservation:
    """One exact provider id with every lookup context that observed it."""

    posting: ProviderPosting
    contexts: list[_Observation]


@dataclass(slots=True)
class _Discovery:
    observations: list[_MergedObservation] = field(default_factory=list)
    coverage: list[LookupCoverage] = field(default_factory=list)
    expansion: list[ExpansionOutcome] = field(default_factory=list)
    paused: set[str] = field(default_factory=set)
    usable: bool = False
    held: int = 0
    filtered: int = 0
    terminal: int = 0
    invalid: bool = False
    indexes: dict[JobSourceKey, int] = field(default_factory=dict)
    issued: dict[tuple[str, tuple[str, str, str | None, str | None]], tuple[SearchTarget, ...]] = field(
        default_factory=dict
    )
    ordinal: int = 0

    def retain(self, observation: _Observation) -> None:
        """Keep one row per exact key with every authorized lookup context.

        The identity projection is chosen deterministically from every
        observation, never from whichever lookup happened to run first.
        """
        source = observation.posting.alias.source
        index = self.indexes.get(source)
        if index is None:
            self.indexes[source] = len(self.observations)
            self.observations.append(_MergedObservation(observation.posting, [observation]))
            return
        merged = self.observations[index]
        merged.contexts.append(observation)
        merged.posting = min((context.posting for context in merged.contexts), key=_identity_rank)

    def providers(self) -> tuple[Provider, ...]:
        available: tuple[Provider, Provider] = ("indeed", "linkedin")
        return tuple(provider for provider in available if provider not in self.paused)


@dataclass(slots=True)
class _Counters:
    filtered: int = 0
    terminal: int = 0
    held: int = 0


@dataclass(frozen=True, slots=True)
class _StoredDiscovery:
    coverage: tuple[LookupCoverage, ...] = ()
    expansion: tuple[ExpansionOutcome, ...] = ()
    held: int = 0
    filtered: int = 0
    terminal: int = 0
    invalid: bool = False


@dataclass(frozen=True, slots=True)
class _Built:
    job: Job
    candidate: QueueCandidate
    status: Literal["pending", "ready", "unresolved"]
    reason: UnresolvedReason | None


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _identity_rank(posting: ProviderPosting) -> tuple[bool, str]:
    """Prefer a fingerprintable projection, then a stable digest."""
    return (fingerprint(posting.facts) is None, _sha256(posting.facts.model_dump_json()))


def _count(fields: dict[str, object], key: str) -> int:
    value = fields.get(key, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _decode_discovery(raw: str) -> _StoredDiscovery:
    try:
        payload: object = json.loads(raw)
        if not isinstance(payload, dict):
            return _StoredDiscovery(invalid=True)
        fields = cast(dict[str, object], payload)
        return _StoredDiscovery(
            coverage=tuple(
                LookupCoverage.model_validate(item) for item in cast(list[object], fields.get("coverage", []))
            ),
            expansion=tuple(
                ExpansionOutcome.model_validate(item) for item in cast(list[object], fields.get("expansion", []))
            ),
            held=_count(fields, "identity_held"),
            filtered=_count(fields, "filtered"),
            terminal=_count(fields, "terminal_excluded"),
        )
    except (ValueError, TypeError, ValidationError):
        return _StoredDiscovery(invalid=True)


def _encode_discovery(discovery: _Discovery) -> str:
    return json.dumps(
        {
            "coverage": [item.model_dump(mode="json") for item in discovery.coverage],
            "expansion": [item.model_dump(mode="json") for item in discovery.expansion],
            "identity_held": discovery.held,
            "filtered": discovery.filtered,
            "terminal_excluded": discovery.terminal,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


class JobSearchService:
    """Owns the search transaction sequence; providers, SQL and the model stay outside."""

    def __init__(
        self,
        *,
        repository: JobRepositoryPort,
        search: JobSearchPort,
        lease: SearchLeasePort,
        extraction: JobExtractionPort | None = None,
        expansion: JobQueryExpansionPort | None = None,
        employer: EmployerTextPort | None = None,
        evidence: Evidence | None = None,
        should_end: Callable[[], bool] | None = None,
        clock: Callable[[], datetime] | None = None,
        max_model_chars: int = 12_000,
        chunk_size: int = 32,
    ) -> None:
        if max_model_chars < 1 or not 1 <= chunk_size <= 32:
            raise ValueError("jobs:invalid_service_bounds")
        self.repository = repository
        self.search = search
        self.lease = lease
        self.extraction = extraction
        self.expansion = expansion
        self.employer = employer
        # Match mode (evidence supplied): score postings, expand titles only when the queue is empty.
        self.evidence = evidence
        self.should_end = should_end
        self._cache: dict[str, Literal["hit", "fresh", "repaired"]] = {}
        self._apply_url: dict[str, str] = {}
        self.partial: dict[str, JobRequirements] = {}
        self.clock = clock if clock is not None else (lambda: datetime.now(UTC))
        self.max_model_chars = max_model_chars
        self.chunk_size = chunk_size

    # Preferences -----------------------------------------------------------
    def create_preferences(self, payload: JobPreferencesPayload) -> JobPreferences:
        candidate_id = self.repository.active_candidate_id()
        if candidate_id is None:
            raise CandidateNotFoundError("preferences:candidate_not_found")
        preferences = JobPreferences(
            preferences_id=stable_id("preferences", candidate_id, uuid.uuid4().hex),
            candidate_id=candidate_id,
            revision=1,
            payload=payload,
        )
        return self.repository.create_preferences(preferences)

    def replace_preferences(
        self, preferences_id: str, expected_revision: int, payload: JobPreferencesPayload
    ) -> JobPreferences:
        return self.repository.replace_preferences(preferences_id, expected_revision, payload)

    def show_preferences(self, preferences_id: str) -> JobPreferences:
        return self.repository.get_preferences(preferences_id)

    def list_preferences(self) -> tuple[JobPreferences, ...]:
        candidate_id = self.repository.active_candidate_id()
        if candidate_id is None:
            return ()
        return self.repository.list_preferences(candidate_id)

    # Discovery -------------------------------------------------------------
    def _contract(self) -> str:
        if self.extraction is None:
            return f"unavailable|sanitizer=1|max_chars={self.max_model_chars}"
        return (
            f"{self.extraction.prompt_version}|{self.extraction.model_contract}"
            f"|sanitizer=1|max_chars={self.max_model_chars}"
        )

    async def _lookup(
        self,
        discovery: _Discovery,
        ordinal: int,
        targets: tuple[SearchTarget, ...],
        scope: SearchScope,
        pass_number: int,
    ) -> None:
        providers = discovery.providers()
        if not providers or self._ended():
            return
        query = SearchQuery(
            query_ordinal=ordinal,
            title=targets[0].title,
            country_code=scope.country_code,
            region=scope.region,
            city=scope.city,
            work_mode=scope.work_mode,
            providers=providers,
        )
        result = await self.search.search(query)
        discovery.coverage.extend(result.coverage)
        for coverage in result.coverage:
            if coverage.status in {"rate_limited", "needs_human"}:
                discovery.paused.add(coverage.provider)
        # Rows from a board that stopped early are still a usable response: the
        # run proceeds with partial coverage instead of dropping every row.
        if result.postings or any(
            item.status == "exhausted_supported_search" for item in result.coverage
        ):
            discovery.usable = True
        for provider_ordinal, posting in enumerate(result.postings):
            # A posting is authorized by any lookup for its title and scope; the
            # matching seniority target keeps same-title profiles independent.
            level = title_level(posting.facts.title)
            target = next((item for item in targets if item.seniority == level), targets[0])
            discovery.retain(
                _Observation(posting, target, scope, pass_number, ordinal, provider_ordinal)
            )

    @staticmethod
    def _scope_key(scope: SearchScope) -> tuple[str, str, str | None, str | None]:
        return (scope.country_code, scope.work_mode, scope.region, scope.city)

    async def _discover(self, preferences: JobPreferences) -> _Discovery:
        discovery = _Discovery()
        grouped: dict[tuple[str, tuple[str, str, str | None, str | None]], tuple[SearchScope, list[SearchTarget]]] = {}
        for target in preferences.payload.targets:
            for scope in preferences.payload.scopes:
                key = (normalize_label(target.title), self._scope_key(scope))
                entry = grouped.get(key)
                if entry is None:
                    grouped[key] = (scope, [target])
                elif target not in entry[1]:
                    entry[1].append(target)
        for key, (scope, targets) in grouped.items():
            discovery.issued[key] = tuple(targets)
            await self._lookup(discovery, discovery.ordinal, tuple(targets), scope, pass_number=0)
            discovery.ordinal += 1
        if self.evidence is None:
            await self._expand(preferences, discovery, (1, 2))
        return discovery

    def _ended(self) -> bool:
        return self.should_end is not None and self.should_end()

    async def _expand(
        self,
        preferences: JobPreferences,
        discovery: _Discovery,
        passes: tuple[Literal[1, 2], ...],
    ) -> None:
        if not preferences.payload.expand_titles or self.expansion is None:
            return
        issued = discovery.issued
        for pass_number in passes:
            if self._ended():
                return
            titles = frozenset(title for title, _ in issued)
            options: list[TitleOption] = []
            seen: set[str] = set()
            for target in preferences.payload.targets:
                for option in expansion_options(target, titles, pass_number):
                    if option.option_id in seen:
                        continue
                    seen.add(option.option_id)
                    options.append(option)
            if not options:
                discovery.expansion.append(
                    ExpansionOutcome(pass_number=pass_number, status="not_needed")
                )
                continue
            request = ExpansionRequest(
                pass_number=pass_number,
                options=tuple(
                    ExpansionOption(
                        option_id=option.option_id,
                        base_target=option.base_target,
                        proposed_target=option.proposed_target,
                        relation=cast(Literal["alias", "adjacent", "related"], option.relation),
                    )
                    for option in options
                ),
            )
            selected: tuple[str, ...] = ()
            status: Literal[
                "complete", "not_needed", "model_timeout", "model_unavailable", "invalid_proposal"
            ]
            try:
                proposal = await self.expansion.propose(request)
            except LLMCancelled:
                raise
            except LLMTimeout:
                status = "model_timeout"
            except JobExpansionError:
                status = "invalid_proposal"
            except LLMError:
                status = "model_unavailable"
            else:
                status = "complete"
                selected = proposal.option_ids
            discovery.expansion.append(ExpansionOutcome(pass_number=pass_number, status=status))
            by_id = {option.option_id: option for option in options}
            # Options that differ only by seniority share one lookup per scope,
            # so every selected level is matched against the same result set.
            chosen_by_title: dict[str, list[SearchTarget]] = {}
            for option_id in selected:
                chosen = by_id.get(option_id)
                if chosen is None:
                    continue
                title = normalize_label(chosen.proposed_target.title)
                targets = chosen_by_title.setdefault(title, [])
                if chosen.proposed_target not in targets:
                    targets.append(chosen.proposed_target)
            for title, proposed_targets in chosen_by_title.items():
                for scope in preferences.payload.scopes:
                    key = (title, self._scope_key(scope))
                    existing = issued.get(key)
                    if existing is not None:
                        combined = (*existing, *(target for target in proposed_targets if target not in existing))
                        if combined != existing:
                            issued[key] = combined
                        continue
                    issued[key] = tuple(proposed_targets)
                    await self._lookup(
                        discovery, discovery.ordinal, tuple(proposed_targets), scope, pass_number=pass_number
                    )
                    discovery.ordinal += 1

    # Queue ----------------------------------------------------------------
    @staticmethod
    def _select_description(
        postings: tuple[ProviderPosting, ...], canonical: JobSourceKey
    ) -> tuple[JobDescription | None, str | None]:
        # Ordering is independent of lookup order: canonical source first, then
        # provider/id, then the text digest when one source observed two texts.
        ordered = sorted(
            postings,
            key=lambda posting: (
                posting.alias.source != canonical,
                posting.alias.source.provider,
                posting.alias.source.provider_job_id,
                _sha256(posting.description) if posting.description is not None else "",
            ),
        )
        for posting in ordered:
            if posting.description is not None:
                return (
                    JobDescription(
                        source=posting.alias.source,
                        text=posting.description,
                        sha256=_sha256(posting.description),
                        sanitizer_version=1,
                    ),
                    None,
                )
        for issue in ("needs_human", "oversize", "incomplete", "missing"):
            if any(posting.description_issue == issue for posting in ordered):
                return None, issue
        return None, "missing"

    def _reuse_requirements(self, owner: Job | None, description: JobDescription | None) -> JobRequirements | None:
        if owner is None or description is None or self.extraction is None:
            return None
        snapshot = owner.requirements
        if snapshot is None or owner.description is None:
            return None
        if (
            owner.description.text == description.text
            and snapshot.description_sha256 == description.sha256
            and snapshot.sanitizer_version == description.sanitizer_version
            and snapshot.prompt_version == self.extraction.prompt_version
            and snapshot.model_contract == self.extraction.model_contract
        ):
            return snapshot.requirements
        return None

    def _unscorable(self, requirements: JobRequirements) -> bool:
        return self.evidence is not None and score_requirements(requirements, lambda _: False).possible == 0

    def _entry_outcome(
        self, description: JobDescription | None, issue: str | None, requirements: JobRequirements | None
    ) -> tuple[Literal["ready", "pending", "unresolved"], UnresolvedReason | None]:
        if description is None:
            return "unresolved", _ISSUE_REASON[issue or "missing"]
        if requirements is not None and not self._unscorable(requirements):
            return "ready", None
        if len(description.text) > self.max_model_chars:
            return "unresolved", "description_too_large_for_model"
        if self.extraction is None:
            return "unresolved", "model_unavailable"
        return "pending", None

    def _build(
        self,
        preferences: JobPreferences,
        discovery: _Discovery,
        today: date,
        counters: _Counters,
    ) -> tuple[_Built, ...]:
        postings = tuple(observation.posting for observation in discovery.observations)
        sources = tuple(
            sorted({posting.alias.source for posting in postings}, key=lambda key: (key.provider, key.provider_job_id))
        )
        fingerprints = tuple(
            value for posting in postings if (value := identity_fingerprint(posting)) is not None
        )
        stored = (
            self.repository.identity_candidates(sources, fingerprints) if sources or fingerprints else ()
        )
        positions: dict[JobSourceKey, tuple[int, _MergedObservation]] = {}
        for index, observation in enumerate(discovery.observations):
            positions[observation.posting.alias.source] = (index, observation)
        built: dict[str, _Built] = {}
        for group in resolve_identities(postings, stored):
            observed = [
                positions[posting.alias.source]
                for posting in group.postings
                if posting.alias.source in positions
            ]
            if not observed:
                continue
            if group.terminal:
                counters.terminal += 1
                continue
            if group.held:
                counters.held += 1
                continue
            # Canonical identity never changes once established: Indeed remains
            # canonical even when a later discovery only sees the LinkedIn alias.
            canonical = group.canonical_source
            if canonical is None:
                continue
            # Every lookup is judged against its own provider projection, so the
            # eligible set does not depend on scope or lookup order.
            admitted = tuple(
                (index, context)
                for index, item in observed
                for context in item.contexts
                if matches_scope(
                    context.posting.facts,
                    context.target,
                    context.scope,
                    today=today,
                    maximum_posting_age_days=preferences.payload.maximum_posting_age_days,
                    excluded_companies=preferences.payload.excluded_companies,
                )
            )
            if not admitted:
                counters.filtered += 1
                continue
            # Stored facts come from a deterministically chosen admitted
            # projection, never from whichever lookup happened to run first.
            _, representative = min(
                admitted,
                key=lambda entry: (
                    entry[1].posting.alias.source != canonical,
                    entry[1].posting.alias.source.provider,
                    entry[1].posting.alias.source.provider_job_id,
                    fingerprint(entry[1].posting.facts) is None,
                    _sha256(entry[1].posting.facts.model_dump_json()),
                    entry[1].pass_number,
                    entry[1].query_ordinal,
                    entry[1].provider_ordinal,
                ),
            )
            admitted_postings = tuple(entry[1].posting for entry in admitted)
            owner = next((job for job in stored if job.job_id == group.job_id), None)
            description, issue = self._select_description(admitted_postings, canonical)
            if (
                description is not None
                and owner is not None
                and owner.description is not None
                and owner.canonical_source == canonical
                and owner.description.text == description.text
                and owner.description.sanitizer_version == description.sanitizer_version
            ):
                # An alias rediscovery of the same text keeps the established
                # provenance, so an unchanged vacancy is not rewritten.
                description = owner.description
            first_context = min(
                (entry[1] for entry in admitted),
                key=lambda context: (
                    context.pass_number,
                    context.query_ordinal,
                    context.provider_ordinal,
                    context.posting.alias.source.provider,
                    context.posting.alias.source.provider_job_id,
                ),
            )
            first_facts = representative.posting.facts
            if not matches_keywords(
                first_facts,
                description.text if description is not None else None,
                preferences.payload.excluded_keywords,
            ):
                counters.filtered += 1
                continue
            job_id = group.job_id or stable_id("job", canonical.provider, canonical.provider_job_id)
            requirements = self._reuse_requirements(owner, description)
            if requirements is not None:
                self._cache[job_id] = "hit"
            if representative.posting.apply_url:
                self._apply_url[job_id] = representative.posting.apply_url
            status, reason = self._entry_outcome(description, issue, requirements)
            aliases: dict[JobSourceKey, JobAlias] = {
                alias.source: alias for alias in (owner.aliases if owner is not None else ())
            }
            for posting in group.postings:
                aliases[posting.alias.source] = posting.alias
            if canonical not in aliases:
                continue
            job = Job(
                schema_version=1,
                job_id=job_id,
                revision=owner.revision if owner is not None else 1,
                canonical_source=canonical,
                aliases=tuple(
                    sorted(
                        aliases.values(),
                        key=lambda alias: (alias.source.provider, alias.source.provider_job_id),
                    )
                ),
                fingerprint=identity_fingerprint(representative.posting),
                posting=first_facts,
                description=description,
                requirements=(
                    owner.requirements.model_copy(update={"source": description.source})
                    if owner is not None
                    and owner.requirements is not None
                    and description is not None
                    and requirements is not None
                    else None
                ),
            )
            built[job_id] = _Built(
                job=job,
                candidate=QueueCandidate(
                    job_id=job_id,
                    pass_number=first_context.pass_number,
                    query_ordinal=first_context.query_ordinal,
                    provider_ordinal=first_context.provider_ordinal,
                    source_id=f"{canonical.provider}:{canonical.provider_job_id}",
                    facts=first_facts,
                ),
                status=status,
                reason=reason,
            )
        return tuple(built.values())

    def _checkpoint(
        self,
        preferences: JobPreferences,
        built: tuple[_Built, ...],
        discovery: _Discovery,
    ) -> JobSearchRun:
        ordered = order_queue(tuple(item.candidate for item in built))
        by_id = {item.job.job_id: item for item in built}
        run = JobSearchRun(
            run_id=stable_id(
                "search-run",
                preferences.preferences_id,
                str(preferences.revision),
                self.clock().isoformat(),
                uuid.uuid4().hex,
            ),
            preferences_id=preferences.preferences_id,
            preferences_revision=preferences.revision,
            revision=1,
            phase="queueing",
            preparation_contract=self._contract(),
            coverage_json=_encode_discovery(discovery),
            expected_queue_count=len(ordered),
        )
        queued: list[QueuedJob] = []
        for position, candidate in enumerate(ordered, start=1):
            item = by_id[candidate.job_id]
            queued.append(
                QueuedJob(
                    job=item.job,
                    entry=JobSearchResultEntry(
                        run_id=run.run_id,
                        preferences_id=preferences.preferences_id,
                        preferences_revision=preferences.revision,
                        job_id=item.job.job_id,
                        job_revision=item.job.revision,
                        queue_position=position,
                        extraction_status=item.status,
                        reason=item.reason,
                    ),
                )
            )
        chunks = [tuple(queued[index : index + self.chunk_size]) for index in range(0, len(queued), self.chunk_size)]
        self.repository.begin_run(run, chunks[0] if chunks else ())
        for chunk in chunks[1:]:
            self.repository.append_chunk(run, chunk)
        if queued:
            self.repository.set_phase(run, "preparing")
        return run

    # Preparation -----------------------------------------------------------
    async def _extract_job(self, job: Job) -> tuple[JobRequirements | None, UnresolvedReason | None]:
        if job.description is None:
            return None, "missing_description"
        if self.extraction is None:
            return None, "model_unavailable"
        if len(job.description.text) > self.max_model_chars:
            return None, "description_too_large_for_model"
        try:
            requirements = await self.extraction.extract(
                JobExtractionInput(
                    job_id=job.job_id, job_revision=job.revision, description=job.description
                )
            )
        except LLMCancelled:
            raise
        except LLMTimeout:
            return None, "model_timeout"
        except LLMContextOverflow:
            return None, "description_too_large_for_model"
        except IncompleteJobRequirements as exc:
            if exc.partial is not None:
                self.partial[job.job_id] = exc.partial
            return None, "incomplete_requirements"
        except (InvalidJobRequirements, LLMSchemaError, ValidationError):
            return None, "invalid_requirements"
        except JobDescriptionTooLarge:
            return None, "description_too_large_for_model"
        except (LLMUnsupportedCapability, LLMError, JobExtractionError):
            return None, "model_unavailable"
        return requirements, None

    def _with_requirements(self, job: Job, requirements: JobRequirements, suffix: str = "") -> Job:
        assert job.description is not None and self.extraction is not None
        snapshot = JobRequirementsSnapshot(
            source=job.description.source,
            description_sha256=job.description.sha256,
            sanitizer_version=job.description.sanitizer_version,
            prompt_version=self.extraction.prompt_version,
            model_contract=self.extraction.model_contract + suffix,
            requirements=requirements,
        )
        return job.model_copy(update={"requirements": snapshot})

    async def _extract_counted(self, job: Job) -> tuple[JobRequirements | None, UnresolvedReason | None]:
        result = await self._extract_job(job)
        repaired = bool(getattr(self.extraction, "repaired", False))
        self._cache[job.job_id] = "repaired" if repaired else "fresh"
        return result

    async def _employer_description(self, job: Job) -> JobDescription | None:
        """Employer-side text, only when it is new; one fetch per posting."""
        url = self._apply_url.get(job.job_id)
        if self.employer is None or url is None or job.description is None:
            return None
        text = await self.employer.fetch_text(url)
        if text is None or not text.strip() or len(text) > self.max_model_chars:
            return None
        if _sha256(text) == job.description.sha256:
            return None
        return JobDescription(
            source=job.description.source, text=text, sha256=_sha256(text), sanitizer_version=1
        )

    async def _resolve(self, job: Job) -> tuple[Job, JobRequirements | None, UnresolvedReason | None]:
        cached = self._reuse_requirements(job, job.description)
        if cached is None:
            requirements, reason = await self._extract_counted(job)
        else:
            requirements, reason = cached, None
        if requirements is None or not self._unscorable(requirements):
            return job, requirements, reason
        job = self._with_requirements(job, requirements)
        fresh_description = await self._employer_description(job)
        if fresh_description is None:
            return job, None, "no_scorable_qualifications"
        fresh = job.model_copy(update={"description": fresh_description, "requirements": None})
        requirements, reason = await self._extract_counted(fresh)
        if requirements is None:
            return job, None, reason
        fresh = self._with_requirements(fresh, requirements)
        if self._unscorable(requirements):
            return fresh, None, "no_scorable_qualifications"
        return fresh, requirements, None

    async def _prepare(self, run: JobSearchRun) -> bool:
        """Prepare every pending entry; return False when a fence stopped the run."""
        for entry in self.repository.list_entries(run):
            if entry.extraction_status != "pending":
                continue
            if self._ended():
                break
            try:
                job = self.repository.read_pending(run, entry.job_id)
            except StaleRevisionError:
                return False
            updated_job, requirements, reason = await self._resolve(job)
            if requirements is None:
                if (partial := self.partial.get(entry.job_id)) is not None:
                    updated_job = self._with_requirements(updated_job, partial, suffix="|partial")
                updated_entry = entry.model_copy(update={"extraction_status": "unresolved", "reason": reason})
            else:
                updated_job = self._with_requirements(updated_job, requirements)
                updated_entry = entry.model_copy(update={"extraction_status": "ready", "reason": None})
            try:
                self.repository.save_outcome(run, updated_job, updated_entry)
            except StaleRevisionError:
                return False
        return True

    def _interrupt(self, run: JobSearchRun) -> None:
        try:
            self.repository.set_phase(run, "interrupted_preparing")
        except (DomainError, ValueError):
            return

    def _cleanup(self) -> None:
        try:
            self.repository.cleanup_superseded(32)
            self.repository.cleanup_orphaned(32)
        except DomainError:
            return

    def _finish(self, run: JobSearchRun, discovery: _Discovery) -> str:
        entries = self.repository.list_entries(run)
        if any(entry.extraction_status == "pending" for entry in entries):
            return "interrupted"
        complete = (
            not any(entry.extraction_status == "unresolved" for entry in entries)
            and not discovery.invalid
            and not discovery.paused
            and all(item.status == "exhausted_supported_search" for item in discovery.coverage)
            and all(item.status in {"complete", "not_needed"} for item in discovery.expansion)
            and discovery.held == 0
        )
        phase: RunPhase = "complete" if complete else "partial"
        self.repository.set_phase(run, phase)
        return phase

    async def _run(self, preferences: JobPreferences) -> RunJobSearch:
        today = self.clock().date()
        self._cache.clear()
        self._apply_url.clear()
        self.partial.clear()
        discovery = await self._discover(preferences)
        if not discovery.usable:
            return RunJobSearch(
                status="failed",
                preferences_id=preferences.preferences_id,
                preferences_revision=preferences.revision,
                coverage=tuple(discovery.coverage),
                expansion=tuple(discovery.expansion),
            )
        counters = _Counters()
        built = self._build(preferences, discovery, today, counters)
        if self.evidence is not None:
            # Expand only on exhaustion: at most two expansions, each followed by a rebuild.
            for pass_number in (1, 2):
                if built or self._ended():
                    break
                await self._expand(preferences, discovery, (pass_number,))
                counters = _Counters()
                built = self._build(preferences, discovery, today, counters)
        discovery.held, discovery.filtered, discovery.terminal = (
            counters.held,
            counters.filtered,
            counters.terminal,
        )
        run = self._checkpoint(preferences, built, discovery)
        if not built:
            phase = self._finish(run, discovery)
            self._cleanup()
            return self._result(run, discovery, counters, phase)
        try:
            settled = await self._prepare(run)
        except (asyncio.CancelledError, LLMCancelled):
            self._interrupt(run)
            raise
        if not settled:
            self._interrupt(run)
            return self._result(run, discovery, counters, "interrupted")
        phase = self._finish(run, discovery)
        self._cleanup()
        return self._result(run, discovery, counters, phase)

    def _result(
        self,
        run: JobSearchRun,
        discovery: _Discovery,
        counters: _Counters,
        phase: str,
    ) -> RunJobSearch:
        entries = self.repository.list_entries(run)
        return RunJobSearch(
            status=cast(Literal["complete", "partial", "failed", "interrupted"], phase),
            run_id=run.run_id,
            preferences_id=run.preferences_id,
            preferences_revision=run.preferences_revision,
            coverage=tuple(discovery.coverage),
            expansion=tuple(discovery.expansion),
            ready_count=sum(1 for entry in entries if entry.extraction_status == "ready"),
            pending_count=sum(1 for entry in entries if entry.extraction_status == "pending"),
            unresolved_count=sum(1 for entry in entries if entry.extraction_status == "unresolved"),
            filtered_count=counters.filtered,
            terminal_excluded_count=counters.terminal,
            identity_held_count=counters.held,
        )

    async def search_jobs(self, preferences_id: str, expected_revision: int) -> RunJobSearch:
        lease = await self.lease.acquire(0.0)
        if lease is None:
            raise SearchBusy("search:busy")
        try:
            preferences = self.repository.get_preferences(preferences_id)
            if preferences.revision != expected_revision:
                raise StaleRevisionError("preferences:stale_revision")
            return await self._run(preferences)
        finally:
            lease.release()

    async def resume_search(
        self, preferences_id: str, expected_revision: int, run_id: str
    ) -> RunJobSearch:
        lease = await self.lease.acquire(0.0)
        if lease is None:
            raise SearchBusy("search:busy")
        try:
            preferences = self.repository.get_preferences(preferences_id)
            if preferences.revision != expected_revision:
                raise StaleRevisionError("preferences:stale_revision")
            run = self.repository.resume_run(
                preferences_id, expected_revision, run_id, self._contract()
            )
            stored = _decode_discovery(run.coverage_json)
            discovery = _Discovery(
                coverage=list(stored.coverage),
                expansion=list(stored.expansion),
                held=stored.held,
                filtered=stored.filtered,
                terminal=stored.terminal,
                invalid=stored.invalid,
            )
            counters = _Counters(filtered=stored.filtered, terminal=stored.terminal, held=stored.held)
            try:
                settled = await self._prepare(run)
            except (asyncio.CancelledError, LLMCancelled):
                self._interrupt(run)
                raise
            if not settled:
                self._interrupt(run)
                return self._result(run, discovery, counters, "interrupted")
            phase = self._finish(run, discovery)
            self._cleanup()
            return self._result(run, discovery, counters, phase)
        finally:
            lease.release()

    def _match(self, entry: JobSearchResultEntry, job: Job, preferences: JobPreferences) -> JobSearchResultEntry:
        """Score, eligibility and route from cached requirements: zero model calls."""
        if self.evidence is None or job.requirements is None:
            return entry
        supported, authorizations = self.evidence()
        requirements = job.requirements.requirements
        score = score_requirements(requirements, supported)
        eligibility = work_eligibility(
            requirements, authorizations, preferences.payload.work_authorization_assumptions
        )
        return entry.model_copy(
            update={
                "route": route_for(score.value, eligibility),
                "score": score.value,
                "gaps": score.gaps,
                "eligibility": eligibility,
                "cache": self._cache.get(job.job_id),
            }
        )

    def list_results(self, preferences_id: str) -> ListJobResults:
        preferences = self.repository.get_preferences(preferences_id)
        run = self.repository.current_run(preferences_id)
        if run is None:
            return ListJobResults(
                preferences_id=preferences.preferences_id, preferences_revision=preferences.revision
            )
        entries = self.repository.list_entries(run)
        stored = _decode_discovery(run.coverage_json)
        prepared: list[Job] = []
        matched: dict[str, JobSearchResultEntry] = {}
        for entry in entries:
            if entry.extraction_status != "ready":
                continue
            try:
                job = self.repository.read_ready(run, entry.job_id)
            except DomainError:
                continue
            prepared.append(job)
            matched[entry.job_id] = self._match(entry, job, preferences)
        return ListJobResults(
            preferences_id=preferences.preferences_id,
            preferences_revision=preferences.revision,
            run_id=run.run_id,
            phase=run.phase,
            coverage=stored.coverage,
            expansion=stored.expansion,
            ready=tuple(
                matched.get(entry.job_id, entry) for entry in entries if entry.extraction_status == "ready"
            ),
            pending=tuple(entry for entry in entries if entry.extraction_status == "pending"),
            unresolved=tuple(entry for entry in entries if entry.extraction_status == "unresolved"),
            prepared=tuple(prepared),
        )

__all__ = ["JobSearchService", "ListJobResults", "RunJobSearch"]
