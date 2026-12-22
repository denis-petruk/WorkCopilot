"""Synthetic offline ports for tests: scripted models, a fake job board and a seeded candidate. No real facts."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.candidate.domain.models import SEND_REVIEW_VERSION
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.ports import BoardSearchResult, LookupCoverage, SearchQuery
from job_automation.shared.llm import (
    LLMError,
    LLMRequest,
    LLMResult,
    LLMToolRequest,
    LLMToolResponse,
    UsageSnapshot,
)
from job_automation.skills.application.service import SkillCatalogService
from tests.support.sample_data import build_candidate, sample_forms_candidate

_SCRIPT: dict[str, dict[str, object]] = {
    "JobModel": {"required_skills": [{"name": "Python"}]},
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

    def __init__(
        self,
        script: dict[str, dict[str, object]] | None = None,
        *,
        tool_script: dict[str, Sequence[LLMToolResponse]] | None = None,
    ) -> None:
        self.script = _SCRIPT if script is None else script
        self.tool_script: dict[str, list[LLMToolResponse]] = {k: list(v) for k, v in (tool_script or {}).items()}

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

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        queue = self.tool_script.get(request.prompt_id)
        if not queue:
            raise LLMError(f"offline:unscripted_tools:{request.prompt_id}")
        return queue.pop(0)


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


_CANDIDATE = sample_forms_candidate()


def seed_candidate(db: SQLiteDatabase, case: dict[str, Any] | None = None) -> None:
    """A confirmed (ready) synthetic candidate as intake leaves it: artifact, row, review."""
    extra = {k: v for k, v in (case or {}).items() if k == "work_authorizations"}
    candidate = build_candidate({**_CANDIDATE, "application_profile": {**_CANDIDATE["application_profile"], **extra}})
    candidate = candidate.model_copy(update={"send_review_version": SEND_REVIEW_VERSION})  # loaded by this version
    columns = {"candidate_id", "revision", "schema_version", "intake_status", "master_artifact_id", "confirmed_at"}
    with db.transaction() as con:
        con.execute("INSERT INTO artifacts (artifact_id, kind, status, media_type, original_filename, sha256,"
                    " byte_size, rel_path, created_at, updated_at) VALUES ('art', 'master_resume', 'active',"
                    " 'text/plain', 'r.txt', ?, 1, 'artifacts/master/art.txt', 'now', 'now')", ("0" * 64,))
        con.execute("INSERT INTO candidates (candidate_id, schema_version, revision, intake_status, is_active,"
                    " master_artifact_id, payload_json, created_at, updated_at, confirmed_at) VALUES"
                    " (?, 3, 0, 'ready', 1, 'art', ?, 'now', 'now', '2026-01-01T00:00:00+00:00')",
                    (candidate.candidate_id, candidate.model_dump_json(exclude=columns)))
        con.execute("INSERT INTO intake_reviews VALUES (?, 0, 'art', 1, '[]', '[]', '[]', 'now')",
                    (candidate.candidate_id,))  # fmt: skip


def seeded_database(root: Path, case: dict[str, Any] | None = None) -> SQLiteDatabase:
    """A migrated application database under ``root`` with a confirmed candidate and the skill catalog."""
    db = SQLiteDatabase(root / "application.db")
    db.apply_migrations()
    seed_candidate(db, case)
    SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()
    return db


def board_row(slug: str, number: int, title: str, company: str, content: str | None) -> dict[str, Any]:
    """One row of a public Greenhouse board, as its API returns it."""
    return {
        "id": number, "title": title, "company_name": company, "location": {"name": "Remote - Canada"},
        "content": content, "absolute_url": f"https://job-boards.greenhouse.io/{slug}/jobs/{number}",
    }  # fmt: skip


class ExtractPort:
    """A résumé extraction answer for any schema: a name, one skill and no history."""

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        values: dict[str, Any] = dict.fromkeys(schema.model_fields, None)
        values.update(
            first_name="Alex", last_name="Rivera", skills=[{"name": "Python", "source_category": "Languages"}],
            experience=[], projects=[], education=[], credentials=[], languages=[], links=[], interests=[],
            complete=True,
        )  # fmt: skip
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(values), model_name="qwen3.5:9b",
            usage=UsageSnapshot(calls=1, prompt_tokens=120, completion_tokens=45),
        )
