"""Route decided by precheck from recorded outcomes and version stamps (S13, D16-D18, S31-05, S31-06)."""

from __future__ import annotations

from job_automation.jobs.application.pipeline import posting_key, precheck, precheck_route
from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.orchestration.run_edges import SeenRecord, VersionStamp


def posting(n: int) -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=f"job-{n}"),
            url=f"https://www.indeed.com/viewjob?jk=job-{n}",
        ),
        facts=JobPostingFacts(title="Python Developer", company=f"Example {n}", remote_country_codes=()),
        description="Synthetic description.",
        apply_url=f"https://jobs.example.test/{n}",
    )


def stamp(matcher: str) -> VersionStamp:
    return VersionStamp(extractor="job-model-extract-v7", matcher=matcher, catalog_rev="cat-1", profile_rev="prof-1")


def record(outcome: str, reason: str | None = None, version: VersionStamp | None = None) -> SeenRecord:
    return SeenRecord(outcome=outcome, reason=reason, stamp=version, retries=0, docs=())


def never_applied(_: ProviderPosting) -> bool:
    return False


def test_skip_reevaluated_after_version_change() -> None:  # S31-06
    item = posting(1)
    seen = {posting_key(item): record("skipped", "skills_below_60", stamp("matcher-A"))}
    result = precheck_route(item, set(), seen, never_applied, stamp("matcher-B"))
    assert result.route == "reevaluate"
    assert result.original_reason is None


def test_skip_kept_same_versions() -> None:  # S31-06
    item = posting(1)
    seen = {posting_key(item): record("skipped", "skills_below_60", stamp("matcher-A"))}
    result = precheck_route(item, set(), seen, never_applied, stamp("matcher-A"))
    assert result.route == "duplicate"
    assert result.original_reason == "skills_below_60"


def test_legacy_tailored_reads_parked() -> None:  # S31-05
    item = posting(2)
    seen = {posting_key(item): record("parked")}
    result = precheck_route(item, set(), seen, never_applied, stamp("matcher-A"))
    assert result.route == "parked"


def test_legacy_wrapper_tailored_with_identity_is_applied() -> None:  # P3-F2
    item = posting(4)
    assert precheck(item, set(), {posting_key(item): "tailored"}, lambda _: True) == "applied"


def test_legacy_wrapper_tailored_without_identity_is_duplicate() -> None:  # P3-F2
    item = posting(5)
    assert precheck(item, set(), {posting_key(item): "tailored"}, never_applied) == "duplicate"


def test_applied_stays_applied() -> None:  # S31-05
    item = posting(3)
    seen = {posting_key(item): record("applied")}
    result = precheck_route(item, set(), seen, never_applied, stamp("matcher-A"))
    assert result.route == "applied"
