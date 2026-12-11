"""Synthetic offline ports for the CLI: a scripted LLM and a fake job board. No real candidate facts."""

from __future__ import annotations

from pydantic import BaseModel

from job_automation.job_search_cli import _ROLES, CliPorts
from job_automation.jobs.contracts import BoardSearchResult, LookupCoverage, SearchQuery
from job_automation.jobs.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.shared.llm import LLMError, LLMRequest, LLMResult, UsageSnapshot

_SCRIPT: dict[str, dict[str, object]] = {
    "JobModel": {"title": "Python Developer", "company": "Example Corp", "required_skills": [{"name": "Python"}]},
    "ResumeExtraction": {
        "complete": True, "first_name": "Alex", "middle_name": None, "last_name": "Example",
        "location_country": "Canada", "professional_summary": None, "experience": [], "projects": [],
        "skills": [{"name": "Python", "source_category": None}], "education": [], "credentials": [],
        "languages": [], "interests": [], "links": [],
    },
    "_DraftDTO": {
        "resume": {"summary": "Python developer.", "positions": []},
        "letter": "Dear Example Corp, I build Python software.",
    },
}


class ScriptedLLM:
    """Canned JSON per prompt id (``schema_name``); an unscripted prompt is a typed error."""

    def __init__(self, script: dict[str, dict[str, object]] | None = None) -> None:
        self.script = _SCRIPT if script is None else script

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        canned = self.script.get(request.schema_name)
        if canned is None:
            raise LLMError(f"offline:unscripted:{request.schema_name}")
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate(canned),
            model_name="offline",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )


class FakeJobSearch:
    """One synthetic posting whose apply page is ``apply_url``."""

    def __init__(self, apply_url: str) -> None:
        self.apply_url = apply_url

    async def search(self, query: SearchQuery) -> BoardSearchResult:
        posting = ProviderPosting(
            alias=JobAlias(
                source=JobSourceKey(provider="indeed", provider_job_id="offline-1"),
                url="https://www.indeed.com/viewjob?jk=offline-1",
            ),
            facts=JobPostingFacts(
                title="Python Developer", company="Example Corp", work_mode="remote", remote_country_codes=("CA",)
            ),
            description="Required: Python.",
            apply_url=self.apply_url,
        )
        coverage = tuple(
            LookupCoverage(query_ordinal=query.query_ordinal, provider=p, status="exhausted_supported_search")
            for p in query.providers
        )
        return BoardSearchResult(postings=(posting,), coverage=coverage)


def offline_ports(*, apply_url: str = "http://127.0.0.1/apply") -> CliPorts:
    llm = ScriptedLLM()
    return CliPorts(llm={role: llm for role in _ROLES}, search=FakeJobSearch(apply_url))
