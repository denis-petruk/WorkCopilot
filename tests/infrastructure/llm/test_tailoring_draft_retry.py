"""The tailoring draft gets one retry on any schema failure, and that retry spends its own dispatch slot."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.shared.llm import (
    LLMError,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    SchemaFailure,
    UsageSnapshot,
)
from job_automation.shared.llm_trace import (
    DRAFT_RETRY,
    RUN_TRACE,
    RUN_TRACE_KEYS,
    AttemptBoundaryError,
    PostingAttempts,
)
from job_automation.tailoring.domain.documents import EvidencePosition, TailoringFacts
from job_automation.tailoring.ports import TailorInput
from tests.support.sample_data import sample_tailor_case

_REQUEST = TailorInput(
    job_id="synthetic-job", title="Engineer", company="Harbor Tools", description="Build synthetic ledgers.",
    terms=("Python",),
    evidence=TailoringFacts(
        header=(), education=(), skills=("Python",),
        positions=(EvidencePosition(position_id="P1", title="Engineer", company="Harbor", dates="2020 - 2024",
                                    highlights=("Built synthetic ledgers in Python.",)),),
    ),
)  # fmt: skip


class _Port:
    """Raises the scripted errors in order, then returns a valid draft; records each request and the retry flag."""

    def __init__(self, *errors: LLMError) -> None:
        self.errors, self.requests, self.flags = list(errors), list[LLMRequest](), list[bool]()

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.requests.append(request)
        self.flags.append(DRAFT_RETRY.get())
        if self.errors:
            raise self.errors.pop(0)
        parsed = schema.model_validate(sample_tailor_case()["responses"][0])
        return LLMResult(request_id=request.request_id, parsed=parsed, model_name="fake", usage=UsageSnapshot(calls=1))


@pytest.mark.parametrize("reason", [*SchemaFailure, None])
def test_one_schema_failure_is_retried_once_with_the_same_request(reason: SchemaFailure | None) -> None:
    port = _Port(LLMSchemaError("synthetic", reason=reason))
    draft = asyncio.run(LLMTailoringWriter(port).draft(_REQUEST))  # S44E-04
    assert draft.letter == sample_tailor_case()["responses"][0]["letter"]
    assert len(port.requests) == 2 and port.requests[0] == port.requests[1]  # nothing dedupes: the retry is resent
    assert port.flags == [False, True] and DRAFT_RETRY.get() is False  # only the retry spends the retry slot


def test_a_second_schema_failure_raises_after_two_calls_without_chaining_the_first() -> None:
    first, second = LLMSchemaError("first", reason=SchemaFailure.SCHEMA_MISMATCH), LLMSchemaError("second")
    first.raw_text = "SYNTHETIC-MODEL-OUTPUT"
    port = _Port(first, second)
    with pytest.raises(LLMSchemaError) as exc:
        asyncio.run(LLMTailoringWriter(port).draft(_REQUEST))
    assert exc.value is second and exc.value.__context__ is None and exc.value.__cause__ is None
    assert len(port.requests) == 2 and DRAFT_RETRY.get() is False


@pytest.mark.parametrize("error", [LLMTimeout("synthetic"), LLMError("synthetic")])
def test_other_errors_are_not_retried(error: LLMError) -> None:
    port = _Port(error)
    with pytest.raises(type(error)):
        asyncio.run(LLMTailoringWriter(port).draft(_REQUEST))
    assert len(port.requests) == 1


def test_revise_is_not_retried() -> None:
    port = _Port(LLMSchemaError("synthetic", reason=SchemaFailure.INVALID_JSON))
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMTailoringWriter(port).revise(_REQUEST, "letter", "old", "longer"))
    assert len(port.requests) == 1 and port.flags == [False]


@contextmanager
def _tailor_node(run_id: str) -> Iterator[None]:
    token, keys = RUN_TRACE.set(("tailor", run_id)), RUN_TRACE_KEYS.set({"posting_ordinal": 1})
    try:
        yield
    finally:
        RUN_TRACE_KEYS.reset(keys)
        RUN_TRACE.reset(token)


def test_wire_retry_reaches_the_meter_flagged_after_three_regular_dispatches(tmp_path: Path) -> None:
    rows: list[dict[str, Any]] = []
    attempts = PostingAttempts("synthetic-run", 1, rows.append)
    attempts.counts[0] = 3  # extract, its response_format fallback and one more: the draft is regular dispatch 4
    sent: list[str] = []

    def dispatch(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content)["messages"][1]["content"])
        content = "not json" if len(sent) == 1 else json.dumps(sample_tailor_case()["responses"][0])
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": {}})

    settings = AppSettings(app_data_root=tmp_path, nvidia_api_key=SecretStr("test"))
    wire = httpx.MockTransport(dispatch)
    adapter = NvidiaLLMAdapter(settings, "MODEL_WRITER", attempts=attempts, async_transport=wire)
    with _tailor_node("synthetic-run"):
        asyncio.run(LLMTailoringWriter(adapter).draft(_REQUEST))
        assert len(sent) == 2 and sent[0] == sent[1]  # the retry reached the wire
        assert (attempts.counts, attempts.retries) == ([4], [1])  # without the flag it would be a 5th regular one
        assert [r["attempt"] for r in rows] == [4, 5] and {r["node"] for r in rows} == {"tailor"}
        with pytest.raises(AttemptBoundaryError, match="posting_attempt_limit"):  # a later revise: the 4 are spent
            asyncio.run(LLMTailoringWriter(adapter).revise(_REQUEST, "letter", "old", "longer"))
    assert len(sent) == 2
