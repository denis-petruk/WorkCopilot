"""One synthetic posting."""

from __future__ import annotations

from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting


def posting(name: str) -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=name),
            url=f"https://www.indeed.com/viewjob?jk={name}",
        ),
        facts=JobPostingFacts(title="Python Developer", company=f"Example {name}", remote_country_codes=()),
        apply_url=f"https://jobs.example.test/{name}",
    )
