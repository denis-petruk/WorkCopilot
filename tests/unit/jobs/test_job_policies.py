from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

import pytest
from pydantic import ValidationError

from job_automation.jobs.domain.models import (
    GroupMark,
    JobAlias,
    JobCompensation,
    JobLocation,
    JobPostingFacts,
    JobSourceKey,
    MatchResult,
    ProviderPosting,
    SearchScope,
    SearchTarget,
)
from job_automation.jobs.domain.policies import (
    RANK_SCHEME,
    RANK_SCHEMES,
    QueueCandidate,
    degree_level,
    fingerprint,
    matches_keywords,
    matches_scope,
    order_queue,
    rank_key,
    stated_years,
)


def eligible(
    facts: JobPostingFacts,
    target: SearchTarget,
    scope: SearchScope,
    *,
    today: date,
    maximum_posting_age_days: int | None,
    excluded_companies: tuple[str, ...],
    excluded_keywords: tuple[str, ...],
    description: str | None,
) -> bool:
    """Structural admission, then keyword filter: the two production predicates composed."""
    return matches_scope(
        facts,
        target,
        scope,
        today=today,
        maximum_posting_age_days=maximum_posting_age_days,
        excluded_companies=excluded_companies,
    ) and matches_keywords(facts, description, excluded_keywords)


def _facts(*, salary: str | None = None) -> JobPostingFacts:
    return JobPostingFacts(
        title="Senior Python Developer",
        company="Example",
        location=JobLocation(country_code="CA", region="Ontario", city="Toronto"),
        work_mode="onsite",
        remote_country_codes=(),
        compensation=JobCompensation(currency="CAD", period="year", minimum=Decimal(salary)) if salary else None,
    )


def test_filter_requires_explicit_location_and_retains_unknown_salary() -> None:
    assert eligible(
        _facts(),
        SearchTarget(title="Python Developer"),
        SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
        today=date(2026, 1, 1),
        maximum_posting_age_days=30,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )
    assert not eligible(
        _facts(),
        SearchTarget(title="Python Developer"),
        SearchScope(country_code="US", work_mode="onsite", region="Ontario", city="Toronto"),
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )


def test_fingerprint_and_salary_order() -> None:
    assert fingerprint(_facts()) == fingerprint(_facts())
    items = tuple(
        QueueCandidate(
            job_id=str(i),
            pass_number=0,
            query_ordinal=0,
            provider_ordinal=i,
            source_id=str(i),
            facts=_facts(salary=amount),
        )
        for i, amount in enumerate(("20", None, "30"))
    )
    assert [item.job_id for item in order_queue(items)] == ["2", "0", "1"]


def test_region_codes_and_names_match_without_row_order_ties() -> None:
    facts = JobPostingFacts(
        title="Python Developer",
        company="Example",
        location=JobLocation(country_code="CA", region="ON", city="Toronto"),
        work_mode="onsite",
        remote_country_codes=(),
    )
    assert eligible(
        facts,
        SearchTarget(title="Python Developer"),
        SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )


def test_unconfirmed_mode_does_not_establish_a_hybrid_or_remote_match() -> None:
    unknown = JobPostingFacts(
        title="Python Developer",
        company="Example",
        location=JobLocation(country_code="CA", region="Ontario", city="Toronto"),
        work_mode=None,
        remote_country_codes=(),
    )
    target = SearchTarget(title="Python Developer")
    onsite = SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto")
    hybrid = SearchScope(country_code="CA", work_mode="hybrid", region="Ontario", city="Toronto")
    remote = SearchScope(country_code="CA", work_mode="remote")
    assert not eligible(
        unknown,
        target,
        onsite,
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )
    assert not eligible(
        unknown,
        target,
        hybrid,
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )
    assert not eligible(
        unknown,
        target,
        remote,
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )


def test_duplicate_profile_entries_are_rejected_after_normalization() -> None:
    from job_automation.jobs.domain.models import JobPreferencesPayload

    scope = SearchScope(country_code="CA", work_mode="remote")
    with pytest.raises(ValidationError):
        JobPreferencesPayload(
            schema_version=1,
            targets=(SearchTarget(title="Engineer"), SearchTarget(title="  ENGINEER ")),
            scopes=(scope,),
        )
    with pytest.raises(ValidationError):
        JobPreferencesPayload(
            schema_version=1,
            targets=(SearchTarget(title="Engineer"),),
            scopes=(scope, scope),
        )


def test_invalid_salary_bounds_rejected() -> None:
    with pytest.raises(ValidationError):
        JobCompensation(currency="CAD", period="year", minimum=Decimal("2"), maximum=Decimal("1"))


def test_cross_provider_aliases_merge_and_distinct_indeed_ids_remain_separate() -> None:
    from job_automation.jobs.domain.models import JobAlias, JobSourceKey, ProviderPosting
    from job_automation.jobs.domain.policies import resolve_identities

    def posting(provider: str, provider_id: str) -> ProviderPosting:
        return ProviderPosting.model_validate(
            {
                "alias": {
                    "source": {"provider": provider, "provider_job_id": provider_id},
                    "url": f"https://{provider}.com/job/{provider_id}",
                },
                "facts": _facts(),
                "description_issue": "missing",
            }
        )

    first = posting("indeed", "one")
    second = posting("indeed", "two")
    linked = posting("linkedin", "three")
    merged = resolve_identities((first, linked), ())
    assert len(merged) == 1 and len(merged[0].postings) == 2
    assert not merged[0].held
    groups = resolve_identities((second, linked, first), ())
    assert len(groups) == 3
    assert next(group for group in groups if group.postings[0].alias.source.provider == "linkedin").held
    assert len({group.postings[0].alias.source for group in groups}) == 3
    assert (
        JobAlias(source=JobSourceKey(provider="indeed", provider_job_id="one"), url="https://indeed.com/job/one")
        == first.alias
    )


def test_title_seniority_guard() -> None:
    original = SearchTarget(title="Developer", seniority="entry_junior")
    assert not eligible(
        _facts(),
        original,
        SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto"),
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )


def test_terminal_history_excludes_exact_and_holds_ambiguous_aliases() -> None:
    from datetime import UTC, datetime

    from job_automation.jobs.domain.models import Job, JobAlias, JobSourceKey, ProviderPosting, TerminalJobRecord
    from job_automation.jobs.domain.policies import resolve_identities

    facts = _facts()
    key = JobSourceKey(provider="indeed", provider_job_id="terminal")
    terminal = Job(
        schema_version=1,
        job_id="old",
        revision=1,
        canonical_source=key,
        aliases=(JobAlias(source=key, url="https://indeed.com/job/terminal"),),
        fingerprint=fingerprint(facts),
        posting=facts,
        terminal=TerminalJobRecord(
            status="APPLIED", source=key, fingerprint=fingerprint(facts), recorded_at=datetime(2026, 1, 1, tzinfo=UTC)
        ),
    )
    original = ProviderPosting(alias=terminal.aliases[0], facts=facts, description_issue="missing")
    new_indeed = ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id="different"), url="https://indeed.com/job/different"
        ),
        facts=facts,
        description_issue="missing",
    )
    linked = ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="linkedin", provider_job_id="ambiguous"),
            url="https://linkedin.com/job/ambiguous",
        ),
        facts=facts,
        description_issue="missing",
    )
    groups = resolve_identities((original, new_indeed, linked), (terminal,))
    assert next(g for g in groups if g.job_id == "old").terminal
    assert not next(g for g in groups if g.postings[0].alias.source == new_indeed.alias.source).held
    assert next(g for g in groups if g.postings[0].alias.source == linked.alias.source).held


def test_conflicting_duplicate_source_is_held() -> None:
    from job_automation.jobs.domain.models import JobAlias, JobSourceKey, ProviderPosting
    from job_automation.jobs.domain.policies import resolve_identities

    alias = JobAlias(source=JobSourceKey(provider="indeed", provider_job_id="one"), url="https://indeed.com/job/one")
    first = ProviderPosting(alias=alias, facts=_facts(), description_issue="missing")
    second = first.model_copy(update={"facts": _facts(salary="100")})
    assert resolve_identities((first, second), ())[0].held


def test_stored_linkedin_is_promoted_to_indeed_without_losing_id() -> None:
    from job_automation.jobs.domain.models import Job, JobAlias, JobSourceKey, ProviderPosting
    from job_automation.jobs.domain.policies import resolve_identities

    old = JobSourceKey(provider="linkedin", provider_job_id="old")
    old_alias = JobAlias(source=old, url="https://linkedin.com/job/old")
    stored = Job(
        schema_version=1,
        job_id="stable",
        revision=1,
        canonical_source=old,
        aliases=(old_alias,),
        fingerprint=fingerprint(_facts()),
        posting=_facts(),
    )
    new = JobSourceKey(provider="indeed", provider_job_id="new")
    observed = ProviderPosting(
        alias=JobAlias(source=new, url="https://indeed.com/job/new"), facts=_facts(), description_issue="missing"
    )
    groups = resolve_identities((observed,), (stored,))
    assert len(groups) == 1
    assert groups[0].job_id == "stable" and groups[0].canonical_source == new and not groups[0].held


def test_hybrid_scope_admits_non_remote_and_confirmed_hybrid_only() -> None:
    target = SearchTarget(title="Python Developer")
    hybrid_scope = SearchScope(country_code="CA", work_mode="hybrid", region="Ontario", city="Toronto")
    onsite_scope = SearchScope(country_code="CA", work_mode="onsite", region="Ontario", city="Toronto")
    remote_scope = SearchScope(country_code="CA", work_mode="remote")

    def facts(
        mode: Literal["onsite", "hybrid", "remote"] | None,
        *,
        country: str = "CA",
        region: str = "Ontario",
        city: str = "Toronto",
    ) -> JobPostingFacts:
        return JobPostingFacts(
            title="Python Developer",
            company="Example",
            location=JobLocation(country_code=country, region=region, city=city),
            work_mode=mode,
            remote_country_codes=("CA",) if mode == "remote" else (),
        )

    assert eligible(
        facts("hybrid"),
        target,
        hybrid_scope,
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )
    assert eligible(
        facts("onsite"),
        target,
        hybrid_scope,
        today=date(2026, 1, 1),
        maximum_posting_age_days=None,
        excluded_companies=(),
        excluded_keywords=(),
        description=None,
    )
    for bad_facts in (
        facts("remote"),
        facts(None),
        facts("onsite", city="Ottawa"),
        facts("hybrid", region="Quebec"),
        facts("onsite", country="US", region="NY", city="Toronto"),
    ):
        assert not eligible(
            bad_facts,
            target,
            hybrid_scope,
            today=date(2026, 1, 1),
            maximum_posting_age_days=None,
            excluded_companies=(),
            excluded_keywords=(),
            description=None,
        )

    non_remote_modes: tuple[Literal["onsite", "hybrid"], ...] = ("onsite", "hybrid")
    for non_remote_mode in non_remote_modes:
        assert not eligible(
            facts(non_remote_mode),
            target,
            remote_scope,
            today=date(2026, 1, 1),
            maximum_posting_age_days=None,
            excluded_companies=(),
            excluded_keywords=(),
            description=None,
        )
    non_onsite_modes: tuple[Literal["hybrid", "remote"], ...] = ("hybrid", "remote")
    for non_onsite_mode in non_onsite_modes:
        assert not eligible(
            facts(non_onsite_mode),
            target,
            onsite_scope,
            today=date(2026, 1, 1),
            maximum_posting_age_days=None,
            excluded_companies=(),
            excluded_keywords=(),
            description=None,
        )


@pytest.mark.parametrize("blank", ["", "   ", "\t", "\n"])
def test_scope_and_location_reject_blank_labels(blank: str) -> None:
    for mode in ("onsite", "hybrid", "remote"):
        with pytest.raises(ValidationError):
            SearchScope(country_code="CA", work_mode=mode, region=blank, city="Toronto")
        with pytest.raises(ValidationError):
            SearchScope(country_code="CA", work_mode=mode, region="Ontario", city=blank)
    with pytest.raises(ValidationError):
        JobLocation(country_code="CA", region=blank)
    with pytest.raises(ValidationError):
        JobLocation(country_code="CA", city=blank)
    with pytest.raises(ValidationError):
        JobLocation(region=blank)
    with pytest.raises(ValidationError):
        JobLocation(city=blank)


@pytest.mark.parametrize(
    ("provider", "bad_url"),
    [
        ("indeed", "https://:@indeed.com/viewjob?jk=1"),
        ("indeed", "https://@indeed.com/viewjob?jk=1"),
        ("indeed", "https://u:p@indeed.com/viewjob?jk=1"),
        ("indeed", "https://indeed.com:443/viewjob?jk=1"),
        ("indeed", "https://indeed.com:8443/viewjob?jk=1"),
        ("indeed", "https://indeed.com:/viewjob?jk=1"),
        ("indeed", "https://indeed.com:bad/viewjob?jk=1"),
        ("indeed", "https://indeed.com/viewjob?jk=1#"),
        ("indeed", "https://indeed.com/viewjob?jk=1#frag"),
        ("indeed", "https://indeed.com/viewjob?jk=1\n"),
        ("indeed", "https://indeed.com/view job?jk=1"),
        ("indeed", "https://indeed.com/viewjob?jk=1\x00"),
        ("indeed", r"https://evil.com\.indeed.com/viewjob?jk=1"),
        ("linkedin", r"https://evil.com\.linkedin.com/jobs/view/1"),
        ("indeed", "https://..indeed.com/viewjob?jk=1"),
        ("indeed", "https://evil%2f.indeed.com/viewjob?jk=1"),
        ("indeed", "https://-bad.indeed.com/viewjob?jk=1"),
        ("indeed", "https://[www.indeed.com]/viewjob?jk=1"),
        ("linkedin", "https://lin\u212aedin.com/jobs/view/1"),
    ],
)
def test_job_alias_rejects_userinfo_ports_fragments_and_control_whitespace(
    provider: Literal["indeed", "linkedin"],
    bad_url: str,
) -> None:
    source = JobSourceKey(provider=provider, provider_job_id="1")
    with pytest.raises(ValidationError):
        JobAlias(source=source, url=bad_url)


def _apply_posting(provider_id: str, **fields: object) -> ProviderPosting:
    return ProviderPosting.model_validate(
        {
            "alias": {
                "source": {"provider": "indeed", "provider_job_id": provider_id},
                "url": f"https://indeed.com/viewjob?jk={provider_id}",
            },
            "facts": _facts(),
            "description_issue": "missing",
            **fields,
        }
    )


def test_tracking_only_urls_same_key() -> None:
    """S02-05."""
    from job_automation.jobs.domain.policies import apply_key

    plain = apply_key("https://Jobs.Example.com/careers/42/", "Example", None)
    tracked = apply_key("https://jobs.example.com/careers/42?utm_source=x&gclid=1&ref=feed#top", "Example", None)
    assert plain is not None and plain == tracked


def test_distinct_requisitions_distinct() -> None:
    """S02-05."""
    from job_automation.jobs.domain.policies import apply_key, resolve_identities

    assert apply_key(None, "Example", "R-1") != apply_key(None, "Example", "R-2")
    assert apply_key(None, "Example", None) is None
    groups = resolve_identities(
        (_apply_posting("one", requisition_id="R-1"), _apply_posting("two", requisition_id="R-2")), ()
    )
    assert len(groups) == 2 and not any(group.held for group in groups)


def test_identity_params_kept() -> None:
    """S02-05."""
    from job_automation.jobs.domain.policies import apply_key

    assert apply_key("https://example.com/apply?gh_jid=1&utm_medium=a", "E", None) != apply_key(
        "https://example.com/apply?gh_jid=2&utm_medium=a", "E", None
    )


# --- scoring, eligibility and routing (S02-02, S02-08, S02-09) ---

from datetime import UTC, datetime  # noqa: E402

from job_automation.candidate.domain.models import WorkAuthorization  # noqa: E402
from job_automation.jobs.domain.models import (  # noqa: E402
    AdministrativeRequirement,
    ExperienceRequirement,
    JobEvidence,
    JobRequirements,
    ProfessionalGroup,
    ProfessionalTerm,
    WorkAuthorizationAssumption,
)
from job_automation.jobs.domain.policies import (  # noqa: E402
    Qualification,
    route,
    score_requirements,
    weight,
    work_eligibility,
)

_EV = JobEvidence(quote="q")


def _skill(name: str, importance: Literal["required", "preferred"] = "required") -> ProfessionalGroup:
    term = ProfessionalTerm(kind="skill", name=name, evidence=_EV)
    return ProfessionalGroup(importance=importance, operator="all_of", terms=(term,), evidence=_EV)


def _reqs(
    professional: tuple[ProfessionalGroup, ...] = (),
    experience: tuple[ExperienceRequirement, ...] = (),
    administrative: tuple[AdministrativeRequirement, ...] = (),
) -> JobRequirements:
    return JobRequirements(
        schema_version=1,
        coverage="requirements_found",
        administrative=administrative,
        professional=professional,
        experience=experience,
    )


def _have(*names: str):  # type: ignore[no-untyped-def]
    return lambda q: q.name in names


def test_score_boundaries_49_9_50_59_6_60() -> None:
    # (S02-02, S02-08) unrounded values, route boundaries with eligibility met
    def scored(earned: int, total: int) -> float:
        groups = tuple(_skill(f"s{i}", "preferred") for i in range(total))
        have = _have(*(f"s{i}" for i in range(earned)))
        return score_requirements(_reqs(groups), have).value

    assert [route(v, "met") for v in (49.9, 50.0, 59.6, 60.0)] == ["drop", "close", "close", "advance"]
    assert scored(1, 2) == 50.0
    assert scored(1, 3) == pytest.approx(100 / 3)


def test_distinct_qualification_counted_once() -> None:
    reqs = _reqs((_skill("Python"), _skill("python", "preferred")))
    result = score_requirements(reqs, _have("Python", "python"))
    assert result.possible == 2 and result.value == 100.0


def test_weights_required_2_preferred_1_unstated_1() -> None:
    assert (weight("required"), weight("preferred"), weight(None)) == (2, 1, 1)
    reqs = _reqs((_skill("A"), _skill("B", "preferred")))
    result = score_requirements(reqs, _have("A"))
    assert result.possible == 3 and result.value == pytest.approx(200 / 3) and result.gaps == ("B",)


def test_missing_years_and_cert_affect_score_only() -> None:
    exp = ExperienceRequirement(
        kind="role", subject="Backend", minimum_years=Decimal(5), importance="required", evidence=_EV
    )
    lic = AdministrativeRequirement(kind="license", value="PMP", importance="required", evidence=_EV)
    seen: list[Qualification] = []

    def have(q: Qualification) -> bool:
        seen.append(q)
        return q.name == "Python"

    result = score_requirements(_reqs((_skill("Python"),), (exp,), (lic,)), have)
    assert result.gaps == ("Backend", "PMP") and result.value == pytest.approx(100 / 3)
    assert next(q for q in seen if q.name == "Backend").minimum_years == Decimal(5)
    assert route(result.value, "met") == "drop"


def test_any_of_group_counts_once_and_met_by_any_term() -> None:
    terms = tuple(ProfessionalTerm(kind="skill", name=n, evidence=_EV) for n in ("Go", "Rust"))
    group = ProfessionalGroup(importance="required", operator="any_of", terms=terms, evidence=_EV)
    result = score_requirements(_reqs((group,)), _have("Rust"))
    assert result.possible == 2 and result.value == 100.0


def test_hard_disqualifier_drops_any_score() -> None:
    req = AdministrativeRequirement(
        kind="work_authorization", value="x", country_code="US", importance="required", evidence=_EV
    )
    fact = WorkAuthorization(country_code="US", authorized=False, confirmed_at=datetime.now(UTC))
    assert work_eligibility(_reqs(administrative=(req,)), (fact,), ()) == "failed"
    assert route(100.0, "failed") == "drop"


def _us_required() -> JobRequirements:
    req = AdministrativeRequirement(
        kind="work_authorization", value="x", country_code="US", importance="required", evidence=_EV
    )
    return _reqs(administrative=(req,))


def test_unknown_foreign_parks_at_60() -> None:
    assert work_eligibility(_us_required(), (), ()) == "unknown"
    assert route(60.0, "unknown") == "park"


def test_unknown_foreign_close_at_55() -> None:
    assert route(55.0, "unknown") == "close"


def test_canada_assumption_authorized() -> None:
    req = AdministrativeRequirement(
        kind="work_authorization", value="x", country_code="CA", importance="required", evidence=_EV
    )
    assume = (WorkAuthorizationAssumption(country_code="CA", assumes_authorized=True),)
    assert work_eligibility(_reqs(administrative=(req,)), (), assume) == "met"
    assert work_eligibility(_us_required(), (), assume) == "unknown"


def test_degree_level_ladder() -> None:
    # S28-03 / D9: lowest level named wins; a bare "degree" means bachelor.
    assert degree_level("Diploma in Information Technology") == "diploma"
    assert degree_level("Bachelor's degree in Computer Science") == "bachelor"
    assert degree_level("Master's degree in Data Science") == "master"
    assert degree_level("PhD or doctorate in a related field") == "doctorate"
    assert degree_level("A degree in a technical field") == "bachelor"
    assert degree_level("Diploma or degree in Computer Science") == "diploma"


def test_degree_level_none_for_unrelated_text() -> None:
    assert degree_level("a portfolio") is None


def test_stated_years_digits_and_words() -> None:
    # S28-02 / D6: digits, N+, yrs, and number words one..ten.
    assert stated_years("2 years of experience") == Decimal("2")
    assert stated_years("two years of experience") == Decimal("2")
    assert stated_years("3+ yrs of Python") == Decimal("3")


def test_stated_years_none_without_years() -> None:
    assert stated_years("self-taught welcome") is None


def _match(met_req: int, req: int, met_pref: int, pref: int) -> MatchResult:
    def marks(total: int, importance: Literal["required", "preferred"]) -> tuple[GroupMark, ...]:
        return tuple(GroupMark(label=f"{importance}{i}", importance=importance) for i in range(total))

    required, preferred = marks(req, "required"), marks(pref, "preferred")
    return MatchResult(
        route="proceed",
        coverage=met_req / req if req else 1.0,
        matched=required[:met_req] + preferred[:met_pref],
        missing=required[met_req:] + preferred[met_pref:],
    )


def test_preferred_breaks_required_tie() -> None:  # S28-05
    assert rank_key(_match(2, 2, 1, 2), RANK_SCHEME) > rank_key(_match(2, 2, 0, 2), RANK_SCHEME)


def test_required_beats_extras() -> None:  # S28-05
    assert rank_key(_match(5, 5, 0, 3), RANK_SCHEME) > rank_key(_match(4, 5, 3, 3), RANK_SCHEME)


def test_rank_scheme_default_is_w3() -> None:  # S28-06
    assert RANK_SCHEME is RANK_SCHEMES["W3"] and RANK_SCHEME.name == "W3"
    assert (RANK_SCHEME.weights, RANK_SCHEME.then) == ((1, 0, 0), ("preferred",))
    assert RANK_SCHEMES["W4"].then == ("preferred", "duties")
