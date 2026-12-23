"""One structured call whose answer must already be the asked-for type."""

from __future__ import annotations

from typing import TypeVar

from pydantic import BaseModel

from job_automation.shared.llm import LLMPort, LLMRequest, LLMSchemaError

_T = TypeVar("_T", bound=BaseModel)


async def invoke_as(llm: LLMPort, request: LLMRequest, schema: type[_T], invalid: str) -> _T:
    result = await llm.invoke(request, schema)
    if not isinstance(result.parsed, schema):
        raise LLMSchemaError(invalid)
    return result.parsed
