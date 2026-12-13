"""JD source selection and locator (S11-03, S11-04)."""

from __future__ import annotations

import asyncio

import pytest

from job_automation.infrastructure.browser.jd_page import locate_jd
from job_automation.jobs.application.pipeline import resolve_jd
from job_automation.jobs.application.pipeline import truncated as _truncated
from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.ports import PageRead

FULL = "About the role\n" + "We build synthetic payment tools for example customers. " * 12
GREENHOUSE = "Software Engineer\nAbout the role\nBuild APIs.\nRequirements\n- 3+ years of Python\nBenefits\n- Dental"


def posting(description: str | None, apply_url: str | None = "https://boards.example.test/job/1") -> ProviderPosting:
    return ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id="jd-1"),
            url="https://www.indeed.com/viewjob?jk=jd-1",
        ),
        facts=JobPostingFacts(title="Python Developer", company="Example", remote_country_codes=()),
        description=description,
        description_issue=None if description else "missing",
        apply_url=apply_url,
    )


class _Page:
    def __init__(self, read: PageRead) -> None:
        self.result, self.urls = read, list[str]()

    async def read(self, url: str) -> PageRead:
        self.urls.append(url)
        return self.result


def page(*blocks: str, status: int = 200, url: str = "https://boards.example.test/job/1") -> PageRead:
    return PageRead(status=status, final_url=url, blocks=blocks)


@pytest.mark.parametrize(
    ("text", "truncated"),
    [("", True), ("short", True), (FULL, False), (FULL + "…", True), (FULL + "...  ", True), (FULL + "See more", True)],
)
def test_truncated(text: str, truncated: bool) -> None:  # S11-03
    assert _truncated(text) is truncated


def test_full_description_never_opens_the_page() -> None:  # S11-03
    fake = _Page(page(GREENHOUSE))
    assert asyncio.run(resolve_jd(posting(FULL), fake, locate_jd)) == FULL
    assert fake.urls == []


@pytest.mark.parametrize("description", [None, "Too short", FULL + "..."])
def test_truncated_description_reads_job_url_direct_once(description: str | None) -> None:  # S11-03
    fake = _Page(page(GREENHOUSE))
    assert asyncio.run(resolve_jd(posting(description), fake, locate_jd)) == GREENHOUSE
    assert fake.urls == ["https://boards.example.test/job/1"]


@pytest.mark.parametrize("apply_url", [None, "file:///etc/hosts", "data:text/html,x"])
def test_missing_or_non_web_direct_url_is_unreachable_without_a_page(apply_url: str | None) -> None:  # S11-03
    fake = _Page(page(GREENHOUSE))
    assert asyncio.run(resolve_jd(posting(None, apply_url=apply_url), fake, locate_jd)) == "jd_unreachable"
    assert fake.urls == []


def test_first_tagged_block_is_found() -> None:  # S11-04 (Lever/Workday styles: benchmarks/11-pipeline)
    assert locate_jd(page("Cookie banner", GREENHOUSE, "Footer\n" + GREENHOUSE)) == GREENHOUSE


def test_blocked_unreachable_and_not_found() -> None:  # S11-04
    assert locate_jd(page(GREENHOUSE, url="https://boards.example.test/users/sign_in?next=/job/1")) == "jd_blocked"
    assert locate_jd(page(GREENHOUSE).model_copy(update={"password_field": True})) == "jd_blocked"
    assert locate_jd(page(GREENHOUSE).model_copy(update={"challenge": True})) == "jd_blocked"
    assert locate_jd(page(GREENHOUSE, url="https://boards.example.test/jobs/associate-author-role")) == GREENHOUSE
    assert locate_jd(page(GREENHOUSE, url="https://boards.example.test/sso/start")) == "jd_blocked"
    assert locate_jd(page(GREENHOUSE, status=404)) == "jd_unreachable"
    assert locate_jd(page(GREENHOUSE, status=0)) == "jd_unreachable"
    assert locate_jd(page("Welcome to our careers site", "Search jobs\nNo results")) == "jd_not_found"


@pytest.mark.parametrize("issue", ["needs_human", "oversize"])
def test_withheld_description_is_blocked_without_a_page(issue: str) -> None:  # S11-03
    withheld = posting(None).model_copy(update={"description_issue": issue})
    fake = _Page(page(GREENHOUSE))
    assert asyncio.run(resolve_jd(withheld, fake, locate_jd)) == "jd_blocked"
    assert fake.urls == []


def test_linkedin_redirect_identifiers_and_oversize_pages_are_blocked() -> None:  # S11-04
    assert locate_jd(page(GREENHOUSE, url="https://ca.linkedin.com/jobs/view/1")) == "jd_blocked"
    assert locate_jd(page(GREENHOUSE + "\nContact SSN 123-45-6789")) == "jd_blocked"
    assert locate_jd(page(GREENHOUSE), max_bytes=40) == "jd_blocked"
