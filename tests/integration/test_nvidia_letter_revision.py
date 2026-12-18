"""Exercise the short-letter revision through the real gate and a local NVIDIA wire fixture."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.tracing.trace_sink import TracingLLMPort, build_trace_sink, read_recent_traces
from job_automation.tailoring.application.service import TailoringService
from tests.support.sample_data import build_candidate, build_job, sample_tailor_case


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
    draft["letter"] = " ".join(good.split()[:119])
    secret = "DO-NOT-LOG-SYNTHETIC"
    prompts: list[str] = []
    schemas: list[str] = []
    caps: list[int] = []

    def dispatch(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        fmt = payload["response_format"]["json_schema"]
        assert fmt["strict"] is True and fmt["schema"]["additionalProperties"] is False
        assert payload["chat_template_kwargs"] == {"enable_thinking": False}
        prompts.append(payload["messages"][0]["content"])
        schemas.append(fmt["name"])
        caps.append(payload["max_tokens"])
        finish = "stop"
        if len(schemas) == 1:
            content = json.dumps(draft)
        else:
            assert fmt["schema"]["required"] == ["letter"]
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
                              {"content": content, "reasoning_content": secret}}]})

    settings = AppSettings(app_data_root=tmp_path, nvidia_api_key=SecretStr("test"), ollama_num_predict=2000)
    transport = NvidiaLLMAdapter(settings, "MODEL_WRITER", async_transport=httpx.MockTransport(dispatch))
    trace = TracingLLMPort(transport, build_trace_sink(tmp_path), workflow="tailor", role="MODEL_WRITER", model="test")
    service = TailoringService(
        port=LLMTailoringWriter(trace), repository=FileDocumentRepository(tmp_path),
        candidate=lambda: build_candidate(case["candidate"]),
    )
    result = asyncio.run(service.gated(build_job("sample", case["job"])))
    assert schemas == ["_DraftDTO", "_LetterDTO"] and all(0 < cap <= 2000 for cap in caps)
    assert result.gate_calls == 1 and result.raw is not None
    rows = read_recent_traces(tmp_path)
    assert secret not in json.dumps(rows)
    if reason is None:
        assert result.outcome == "revised" and not result.hard and result.raw.revision == {"letter": good}
        assert result.pair.resume.revision == 1 and result.pair.letter.revision == 2
        assert '"resume"' in prompts[0] and '"resume"' not in prompts[1]
        assert all("integrating an existing service is not designing or creating that service" in p for p in prompts)
        assert all(r"\n\n" in p and "4 paragraphs" in p and "170" in p and "320" in p for p in prompts)
    else:
        assert result.outcome == "parked" and "letter_length" in result.hard and result.raw.revision is None
        failed, = [row for row in rows if row["event"] == "call.failed"]
        assert failed["error"] == "LLMSchemaError" and failed.get("schema_reason") == reason
