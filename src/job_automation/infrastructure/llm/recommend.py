"""Recommendation adapter: one call per run over the ranked shared gaps, through ``LLMPort``."""

from __future__ import annotations

from job_automation.infrastructure.llm.budget import output_budget
from job_automation.infrastructure.llm.tailoring import _tag
from job_automation.resolve.service import RecommendAnswer, RecommendRequest
from job_automation.shared.ids import RequestId, stable_id
from job_automation.shared.llm import LLMMessage, LLMPort, LLMPriority, LLMRequest, LLMSchemaError

RECOMMEND_VERSION = "recommend-v1"
_RULES = """You suggest portfolio projects and certifications that close skill gaps for job applications.
Return schema-matching JSON only. Each item has a kind (project or certification), a short title and the
gaps it closes, copied exactly from <gaps>. Prefer items that close gaps shared by more jobs. Do not invent
credentials the candidate holds. Suggest at most three projects and three certifications."""


class LLMRecommender:
    def __init__(
        self, llm: LLMPort, *, max_tokens: int = 800, context_limit: int = 8192, timeout_s: float = 180.0
    ) -> None:
        self.llm, self.max_tokens, self.context_limit, self.timeout_s = llm, max_tokens, context_limit, timeout_s

    async def recommend(self, request: RecommendRequest) -> RecommendAnswer:
        gaps = "\n".join(f"{g.gap} | jobs: {len(g.jobs)}" for g in request.gaps)
        user = _tag("gaps", gaps)
        messages = (LLMMessage(role="system", content=_RULES, cacheable=True), LLMMessage(role="user", content=user))
        budget = output_budget(
            messages, max_tokens=self.max_tokens, context_limit=self.context_limit,
            overhead_tokens=256, minimum_tokens=256, code="recommend",
        )  # fmt: skip
        result = await self.llm.invoke(
            LLMRequest(
                request_id=RequestId(stable_id("recommend", user)),
                messages=messages, cache_key=RECOMMEND_VERSION, schema_name=RecommendAnswer.__name__,
                model_role="MODEL_WRITER", priority=LLMPriority.TAILORING, max_tokens=budget,
                context_limit=self.context_limit, timeout_s=self.timeout_s,
            ),
            RecommendAnswer,
        )  # fmt: skip
        if not isinstance(result.parsed, RecommendAnswer):
            raise LLMSchemaError("recommend:invalid_output")
        return result.parsed


__all__ = ["RECOMMEND_VERSION", "LLMRecommender"]
