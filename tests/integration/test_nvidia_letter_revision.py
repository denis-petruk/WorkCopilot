"""Exercise the short-letter revision through the real gate and a local NVIDIA wire fixture."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMMessage, LLMPriority, LLMRequest, LLMSchemaError
from job_automation.shared.llm_trace import TracingLLMPort
from job_automation.tailoring.application.service import TailoringService
from tests.support.sample_data import build_candidate, build_job, sample_tailor_case
from tests.support.traces import read_recent_traces


@pytest.mark.parametrize(("scenario", "reason"), [
    ("revised", None),
    ("truncated", "output_length"),
    ("empty", "empty_content"),
    ("invalid", "invalid_json"),
    ("wrong_shape", "schema_mismatch"),
    ("extra_key", "schema_mismatch"),
    ("malformed_envelope", "invalid_envelope"),
    ("refusal", "refusal"),
    ("unknown_finish", "invalid_envelope"),
])
def test_short_draft_gets_one_strict_targeted_revision(
    tmp_path: Path, scenario: str, reason: str | None
) -> None:
    case = sample_tailor_case()
    draft = case["responses"][0]
    good = draft["letter"]
    draft["letter"] = "I would love this job."
    secret = "DO-NOT-LOG-SYNTHETIC"
    prompts: list[str] = []
    schemas: list[list[str]] = []
    caps: list[int] = []

    def dispatch(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        assert payload["response_format"] == {"type": "json_object"}
        assert [msg["role"] for msg in payload["messages"]] == ["system", "user"]
        system = payload["messages"][0]["content"]
        schema = json.loads(system.split("matching this schema: ", 1)[1])
        assert schema["additionalProperties"] is False
        assert payload["chat_template_kwargs"] == {"enable_thinking": False}
        prompts.append(system)
        schemas.append(schema["required"])
        caps.append(payload["max_tokens"])
        finish = "stop"
        if len(schemas) == 1:
            content = json.dumps(draft)
        else:
            assert schema["required"] == ["letter"]
            content = json.dumps({"letter": good})
            if scenario == "truncated":
                finish = "length"  # Even syntactically valid output is incomplete by provider declaration.
            elif scenario == "empty":
                content = "  "
            elif scenario == "invalid":
                content = "{" + secret
            elif scenario == "unknown_finish":
                finish = secret
            elif scenario == "wrong_shape":
                content = json.dumps({"letter": [secret]})
            elif scenario == "extra_key":
                content = json.dumps({"letter": good, "resume": secret})
            elif scenario == "malformed_envelope":
                return httpx.Response(200, json={"choices": [secret]})
            elif scenario == "refusal":
                return httpx.Response(200, json={"choices": [{"message": {"refusal": secret, "content": content}}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": finish, "message":
                              {"content": content, "reasoning_content": secret}}], "usage": {"completion_tokens": 729}})

    settings = AppSettings(app_data_root=tmp_path, nvidia_api_key=SecretStr("test"), llm_max_tokens=2000)
    transport = NvidiaLLMAdapter(settings, "MODEL_WRITER", async_transport=httpx.MockTransport(dispatch))
    trace = TracingLLMPort(transport, JsonlTraceSink(tmp_path), workflow="tailor", role="MODEL_WRITER", model="test")
    service = TailoringService(
        port=LLMTailoringWriter(trace), repository=FileDocumentRepository(tmp_path),
        candidate=lambda: build_candidate(case["candidate"]),
    )
    result = asyncio.run(service.gated(build_job("sample", case["job"])))
    assert schemas == [["resume", "letter"], ["letter"]] and all(0 < cap <= 2000 for cap in caps)
    assert result.gate_calls == 1 and result.raw is not None
    rows = read_recent_traces(tmp_path)
    assert secret not in json.dumps(rows)
    if reason is None:
        assert result.outcome == "revised" and not result.hard and result.raw["letter_rewrite"] == good
        assert result.pair.resume.revision == 1 and result.pair.letter.revision == 2
        assert '"resume"' in prompts[0] and '"resume"' not in prompts[1]
        assert all("integrating an existing service is not designing or creating that service" in p for p in prompts)
        assert all(r"\n\n" in p and "2 or 3 short paragraphs" in p and "60-400 words" in p for p in prompts)
    else:
        assert result.outcome == "parked" and "letter_length" in result.hard and "letter_rewrite" not in result.raw
        failed, = [row for row in rows if row["event"] == "call.failed"]
        assert failed["error"] == "LLMSchemaError" and failed.get("schema_reason") == reason
        if scenario not in {"malformed_envelope", "refusal"}:
            assert failed["completion_tokens"] == 729
        else:
            assert "completion_tokens" not in failed


@pytest.mark.parametrize(("usage", "expected"), [
    ({"completion_tokens": 512}, 512), ({"completion_tokens": 0}, 0), ({}, None),
    ({"completion_tokens": True}, None), ({"completion_tokens": -1}, None),
    ({"completion_tokens": 1.5}, None), ({"completion_tokens": "PRIVATE-CANARY"}, None),
    ({"completion_tokens": 10**500}, None),
])
def test_first_writer_call_hit_limit_traces_measured_count_only(
    tmp_path: Path, usage: dict[str, Any], expected: int | None,
) -> None:
    from pydantic import BaseModel

    class Letter(BaseModel):
        letter: str

    sent = []

    def dispatch(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {"content": "PRIVATE-CANARY"}}],
            "usage": {**usage, "detail": "PRIVATE-CANARY"},
        })

    cfg = AppSettings(app_data_root=tmp_path, nvidia_api_key=SecretStr("test"), llm_max_tokens=512)
    adapter = NvidiaLLMAdapter(cfg, "MODEL_WRITER", async_transport=httpx.MockTransport(dispatch))
    traced = TracingLLMPort(adapter, JsonlTraceSink(tmp_path), workflow="tailor", role="MODEL_WRITER", model="test")
    req = LLMRequest(request_id=RequestId("synthetic"), schema_name="Letter",
                     messages=(LLMMessage(role="user", content="Fake input."),),
                     model_role="MODEL_WRITER", priority=LLMPriority.TAILORING, max_tokens=512, timeout_s=10)
    with pytest.raises(LLMSchemaError):
        asyncio.run(traced.invoke(req, Letter))
    failed, = read_recent_traces(tmp_path)
    assert failed["event"] == "call.failed" and failed["schema_reason"] == "output_length"
    assert (failed["completion_tokens"] == expected) if expected is not None else ("completion_tokens" not in failed)
    assert "PRIVATE-CANARY" not in json.dumps(failed)
    payload, = sent
    assert payload["response_format"] == {"type": "json_object"} and payload["max_tokens"] == 512
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]
