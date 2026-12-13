"""Non-skill requirements keep only verified alternatives; skill any_of input is passed through (S27-06)."""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, ValidationError

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot
from job_automation.shared.llm_trace import CallCompleted, TraceEvent, TracePublisher

DEGREE_LINE = "Degree in CS, or up to two years of experience, or self-taught with a portfolio."
POSTING = f"Backend Engineer\n{DEGREE_LINE}\nYou will build data pipelines.\n"


class _Scripted:
    def __init__(self, answer: dict[str, object]) -> None:
        self.answer, self.calls = answer, 0

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls += 1
        try:
            parsed = schema.model_validate(self.answer)
        except ValidationError as exc:
            raise LLMSchemaError("schema") from exc
        usage = UsageSnapshot(calls=1, prompt_tokens=12, completion_tokens=8)
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="fake", usage=usage)


def test_degree_alternatives_any_of() -> None:  # S27-06
    answer: dict[str, object] = {
        "required_skills": [],
        "non_skill_requirements": [
            {
                "kind": "degree",
                "line": DEGREE_LINE,
                "any_of": [
                    "Degree in CS",
                    "up to two years of experience",
                    "self-taught with a portfolio",
                    "PhD in Physics",
                ],
            }
        ],
    }
    port = _Scripted(answer)
    events: list[TraceEvent] = []
    extractor = LLMJobModelExtractor(port, trace_publisher=TracePublisher(events.append))
    model = asyncio.run(extractor.extract(chunk_jd(POSTING, ("Python",))))
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert done[0].metrics is not None and done[0].metrics.unverified_dropped == 1  # R2-6: PhD in Physics
    assert len(model.non_skill_requirements) == 1
    item = model.non_skill_requirements[0]
    assert item.kind == "degree"
    assert item.line == DEGREE_LINE
    assert item.any_of == ("Degree in CS", "up to two years of experience", "self-taught with a portfolio")
    assert all("PhD" not in alt for alt in item.any_of)


def test_skill_any_of_group_preserved() -> None:  # S27-06
    text = "Requirements\n- Python, R or Scala\n"
    port = _Scripted({"required_skills": [{"name": "Python"}, {"name": "R"}, {"name": "Scala"}]})
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunk_jd(text, ("Python", "R", "Scala"))))
    assert tuple(skill.name for skill in model.required_skills) == ("Python", "R", "Scala")
