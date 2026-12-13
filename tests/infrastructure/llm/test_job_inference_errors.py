"""Job model extractor error mapping."""

from __future__ import annotations

import asyncio

import pytest

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor
from job_automation.shared.errors import ExtractionInvalid
from job_automation.shared.llm import LLMContextOverflow, LLMError, LLMTimeout
from tests.support.job_extractor_fakes import CHUNKS, _Port, payload


def test_context_overflow_skips_as_extraction_invalid() -> None:
    port = _Port(payload())
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port, max_tokens=1500, context_limit=300).extract(CHUNKS))
    assert (error.value.code, port.requests) == ("context_overflow", [])
    port = _Port(error=LLMContextOverflow("too big"))
    with pytest.raises(ExtractionInvalid) as error:
        asyncio.run(LLMJobModelExtractor(port).extract(CHUNKS))
    assert error.value.code == "context_overflow"


def test_extractor_reraises_timeout() -> None:
    for error in (LLMTimeout("slow"), LLMError("down")):
        with pytest.raises(type(error)):
            asyncio.run(LLMJobModelExtractor(_Port(error=error)).extract(CHUNKS))
