"""Shared synthetic builders and recorded LLM stub for offline tests."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_automation.candidate.domain.models import Candidate
from job_automation.jobs.domain.models import AskedSkill, Job, JobModel, ProviderPosting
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
    """A job as the reader leaves it, built from plain lists."""
    posting = ProviderPosting(
        source_id="example:1", url="https://job-boards.greenhouse.io/example/jobs/1", title=spec["title"],
        company=spec["company"], country="CA", place="Toronto, Ontario",
    )  # fmt: skip
    asks = JobModel(
        requirements=tuple(spec.get("requirement_lines", ())), duties=tuple(spec.get("duties", ())),
        required_skills=tuple(AskedSkill(name=name) for name in spec["terms"]), min_years=spec.get("min_years"),
    )  # fmt: skip
    return Job(job_id=job_id, posting=posting, text=spec["description"], asks=asks)


def make_pair(job_id: str) -> DocumentPair:
    doc = Document(kind="resume", revision=1, text="resume", flags=())
    return DocumentPair(job_id=job_id, resume=doc, letter=doc.model_copy(update={"kind": "letter"}))
