"""Shared synthetic builders and recorded LLM stub for offline tests."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import (
    Job,
    JobAlias,
    JobDescription,
    JobLocation,
    JobPostingFacts,
    JobRequirements,
    JobRequirementsSnapshot,
    JobSourceKey,
    NonSkillRequirement,
    PostingAsks,
)
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot
from job_automation.tailoring.domain.documents import Document, DocumentPair

_FIXTURES_PATH = Path(__file__).resolve().parent / "sample_fixtures.json"
_FIXTURES: dict[str, Any] = json.loads(_FIXTURES_PATH.read_text(encoding="utf-8"))


def sample_forms_candidate() -> dict[str, Any]:
    """Return a fresh copy of the sample candidate dictionary used by form tests."""
    return copy.deepcopy(_FIXTURES["forms_candidate"])


def sample_tailor_case() -> dict[str, Any]:
    """Return a fresh copy of the sample tailoring case dictionary."""
    return copy.deepcopy(_FIXTURES["tailor_case0"])


class Recorded:
    """Replays recorded model responses in order; the last one repeats (none: no answers)."""

    def __init__(self, responses: Sequence[dict[str, Any]]) -> None:
        self.responses, self.used = list(responses), 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        item = self.responses[min(self.used, len(self.responses) - 1)] if self.responses else {"answers": []}
        self.used += 1
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate(item),
            model_name="recorded",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )


def build_candidate(data: dict[str, Any]) -> Candidate:
    return Candidate.model_validate_json(json.dumps(data))


def build_job(job_id: str, spec: dict[str, Any]) -> Job:
    """A stored-shape ``Job`` with cached requirements built from plain term lists."""
    source = JobSourceKey(provider="indeed", provider_job_id=job_id)
    text = spec["description"]
    terms = [
        {"kind": "skill", "name": name, "minimum_years": None, "evidence": {"quote": name}} for name in spec["terms"]
    ]
    group = {"importance": "required", "operator": "all_of", "terms": terms, "evidence": {"quote": spec["terms"][0]}}
    requirements = JobRequirements.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "coverage": "requirements_found",
                "administrative": [],
                "professional": [group],
                "experience": [],
            }
        )
    )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    asks = PostingAsks(
        requirement_lines=tuple(spec.get("requirement_lines", ())),
        duties=tuple(spec.get("duties", ())),
        non_skill=tuple(NonSkillRequirement(**n) for n in spec.get("non_skill", ())),
        degree=spec.get("degree"),
        min_years=spec.get("min_years"),
    )
    return Job(
        schema_version=1,
        job_id=job_id,
        revision=1,
        canonical_source=source,
        aliases=(JobAlias(source=source, url=f"https://www.indeed.com/viewjob?jk={job_id}"),),
        posting=JobPostingFacts(
            title=spec["title"],
            company=spec["company"],
            remote_country_codes=(),
            location=JobLocation(country_code="CA", region="Ontario", city="Toronto"),
            work_mode=spec.get("work_mode", "onsite"),
        ),
        asks=asks,
        description=JobDescription(source=source, text=text, sha256=digest, sanitizer_version=1),
        requirements=JobRequirementsSnapshot(
            source=source,
            description_sha256=digest,
            sanitizer_version=1,
            prompt_version="test",
            model_contract="test",
            requirements=requirements,
        ),
    )


def make_pair(job_id: str) -> DocumentPair:
    doc = Document(kind="resume", revision=1, text="resume", flags=())
    return DocumentPair(job_id=job_id, resume=doc, letter=doc.model_copy(update={"kind": "letter"}))
