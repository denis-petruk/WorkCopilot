"""One synthetic posting."""

from __future__ import annotations

from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting

FULL = "Requirements\n- 3+ years of Python\n" + "Synthetic platform work for example customers. " * 15


def posting(name: str, description: str | None = FULL) -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id=name),
            url=f"https://www.indeed.com/viewjob?jk={name}",
        ),
        facts=JobPostingFacts(title="Python Developer", company=f"Example {name}", remote_country_codes=()),
        description=description,
        description_issue=None if description else "missing",
        apply_url=f"https://jobs.example.test/{name}",
    )
