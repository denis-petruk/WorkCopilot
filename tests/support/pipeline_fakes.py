"""Shared test helpers extracted from the former test_run_pipeline."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from job_automation.jobs.application.pipeline import PipelinePorts, posting_key
from job_automation.jobs.domain.models import (
    Job,
    JobAlias,
    JobModel,
    JobPostingFacts,
    JobSourceKey,
    ProviderPosting,
    SkillReq,
)
from job_automation.jobs.domain.policies import CandidateBackground
from job_automation.jobs.ports import JobChunks, PageRead, SearchQuery
from job_automation.shared.errors import ExtractionInvalid

FULL = "Requirements\n- 3+ years of Python\n" + "Synthetic platform work for example customers. " * 15


QUERY = SearchQuery(
    query_ordinal=0, title="Python Developer", country_code="CA", work_mode="remote", providers=("indeed",)
)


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


@dataclass(frozen=True)
class _Auth:
    country_code: str
    authorized: bool = True
    requires_sponsorship: bool | None = False


class _Fakes:
    def __init__(self, postings: list[ProviderPosting], *, tailor_error: bool = False) -> None:
        self.postings, self.tailor_error = postings, tailor_error
        self.queries: list[SearchQuery] = []
        self.urls: list[str] = []
        self.extracted: list[str] = []
        self.tailored: list[Job] = []
        self.recorded: list[tuple[str, str, str | None]] = []
        self.files: dict[tuple[str, str], Any] = {}
        self.applied_names = {"applied"}
        self.seen_keys = {posting_key(posting("seen-before")): "skipped"}

    async def search(self, query: SearchQuery) -> list[ProviderPosting]:
        self.queries.append(query)
        return self.postings[query.offset : query.offset + 10]

    async def read(self, url: str) -> PageRead:
        self.urls.append(url)
        if url.endswith("dead"):
            return PageRead(status=404, final_url=url)
        return PageRead(status=200, final_url=url, blocks=("Welcome\nSearch jobs",))

    async def extract(self, chunks: JobChunks) -> JobModel:
        self.extracted.append(chunks.requirements)
        if "bad-extraction" in chunks.requirements:
            raise ExtractionInvalid("schema", "{not json")
        countries = ("US",) if "match-fail" in chunks.requirements else ("CA",)
        return JobModel(countries=countries, required_skills=(SkillReq(name="Python"),))

    async def tailor(self, job: Job) -> dict[str, str]:
        self.tailored.append(job)
        if self.tailor_error:
            raise RuntimeError("writer down")
        return {"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"}

    def ports(self, background: Callable[[], CandidateBackground] | None = None) -> PipelinePorts:
        async def no_sleep(_: float) -> None:
            return None

        return PipelinePorts(
            background=background,
            run_id="run-1",
            query=QUERY,
            search=self.search,
            seen=lambda keys: {k: v for k, v in self.seen_keys.items() if k in keys},
            record=lambda fp, url, outcome, reason, run: self.recorded.append((fp, outcome, reason)),
            applied=lambda item: item.alias.source.provider_job_id in self.applied_names,
            jd_page=self,
            locate_jd=lambda read: "jd_unreachable" if (read.status or 0) >= 400 else "jd_not_found",
            chunk=lambda text: JobChunks(requirements=text),
            extractor=self,
            evidence=lambda: ((lambda q: True), (_Auth("CA"),)),
            tailor=self.tailor,
            write=lambda key, name, data: self.files.__setitem__((key, name), data),
            sleep=no_sleep,
        )
