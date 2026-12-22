"""Offline tests for NVIDIA and Groq chat-completions adapters and 3-provider wiring."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr

from job_automation.entrypoints.app import build_parser
from job_automation.entrypoints.bootstrap import (
    _job_model_cache_namespace,
    build_extraction_pipeline,
)
from job_automation.entrypoints.config import AppSettings, ConfigurationError, require_form_model
from job_automation.infrastructure.llm.http_chat import GroqLLMAdapter, NvidiaLLMAdapter
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import (
    LLMChatMessage,
    LLMContextOverflow,
    LLMError,
    LLMMessage,
    LLMPriority,
    LLMRequest,
    LLMSchemaError,
    LLMTimeout,
    LLMToolRequest,
    LLMUnsupportedCapability,
    ToolCallItem,
    ToolSpec,
)
from job_automation.shared.llm_trace import (
    DRAFT_RETRY,
    RUN_TRACE,
    RUN_TRACE_KEYS,
    AttemptBoundaryError,
    PostingAttempts,
)


class _SampleOut(BaseModel):
    company: str
    title: str


def _request() -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("req-1"),
        messages=(
            LLMMessage(role="system", content="Extract structured fields."),
            LLMMessage(role="user", content="Acme Corp - Software Engineer"),
        ),
        schema_name="_SampleOut",
        model_role="MODEL_EXTRACT",
        priority=LLMPriority.ANALYZER,
        max_tokens=512,
        timeout_s=15.0,
    )


def _settings(tmp_path: Path, **overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "app_data_root": tmp_path / "data",
        "nvidia_api_key": SecretStr("nv-test-secret"),
        "groq_api_key": SecretStr("gsk-test-secret"),
    }
    defaults.update(overrides)
    return AppSettings(**defaults)


@pytest.mark.parametrize(
    ("provider", "adapter_cls", "expected_url", "expected_key", "expected_model"),
    [
        (
            "nvidia",
            NvidiaLLMAdapter,
            "https://integrate.api.nvidia.com/v1/chat/completions",
            "Bearer nv-test-secret",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
        ),
        (
            "groq",
            GroqLLMAdapter,
            "https://api.groq.com/openai/v1/chat/completions",
            "Bearer gsk-test-secret",
            "llama-3.3-70b-versatile",
        ),
    ],
)
def test_cloud_adapters_parse_structured_output_and_usage(
    tmp_path: Path,
    provider: str,
    adapter_cls: type[NvidiaLLMAdapter] | type[GroqLLMAdapter],
    expected_url: str,
    expected_key: str,
    expected_model: str,
) -> None:
    captured: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["auth"] = req.headers.get("authorization")
        captured["body"] = json.loads(req.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '```json\n{"company": "Acme Corp", "title": "Software Engineer"}\n```',
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 24,
                    "prompt_tokens_details": {"cached_tokens": 60},
                },
            },
        )

    adapter = adapter_cls(
        _settings(tmp_path, llm_provider=provider),
        "MODEL_EXTRACT",
        async_transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(adapter.invoke(_request(), _SampleOut))
    assert captured["url"] == expected_url
    assert captured["auth"] == expected_key
    assert captured["body"]["model"] == expected_model
    assert captured["body"]["response_format"]["type"] == "json_schema"
    assert isinstance(result.parsed, _SampleOut)
    assert result.parsed.company == "Acme Corp"
    assert result.parsed.title == "Software Engineer"
    assert result.usage.prompt_tokens == 120
    assert result.usage.completion_tokens == 24
    assert result.usage.cached_prompt_tokens == 60
    assert result.usage.reported_cache_hit_ratio == 0.5


def test_cloud_adapter_falls_back_from_strict_json_schema_on_400(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        fmt = body["response_format"]["type"]
        calls.append(fmt)
        if fmt == "json_schema":
            return httpx.Response(400, json={"error": {"message": "response_format json_schema unsupported"}})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"company": "Fallback Co", "title": "Engineer"}'}}]},
        )

    adapter = GroqLLMAdapter(
        _settings(tmp_path, llm_provider="groq"),
        "MODEL_EXTRACT",
        async_transport=httpx.MockTransport(handler),
    )
    result = asyncio.run(adapter.invoke(_request(), _SampleOut))
    assert calls == ["json_schema", "json_object"]
    assert isinstance(result.parsed, _SampleOut)
    assert result.parsed.company == "Fallback Co"


def test_cloud_adapter_invoke_tools(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert body["tools"][0]["function"]["name"] == "fill_field"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Filling email.",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "fill_field",
                                        "arguments": '{"selector": "#email", "value": "a@example.com"}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 50,
                    "completion_tokens": 18,
                    "completion_tokens_details": {"reasoning_tokens": 4},
                },
            },
        )

    adapter = NvidiaLLMAdapter(
        _settings(tmp_path, llm_provider="nvidia"),
        "MODEL_FORM",
        sync_transport=httpx.MockTransport(handler),
    )
    response = adapter.invoke_tools(
        LLMToolRequest(
            prompt_id="form",
            prompt_version="v1",
            messages=(
                LLMChatMessage(role="user", content="Fill email"),
                LLMChatMessage(
                    role="assistant",
                    content="",
                    tool_calls=(ToolCallItem(id="prev_1", name="fill_field", arguments={"selector": "#name"}),),
                ),
                LLMChatMessage(role="tool", content="ok", tool_call_id="prev_1"),
            ),
            tools=(
                ToolSpec(
                    name="fill_field",
                    description="Fill a field",
                    parameters_schema={"type": "object", "properties": {"selector": {"type": "string"}}},
                ),
            ),
        )
    )
    assert response.content == "Filling email."
    assert len(response.tool_calls) == 1
    assert response.tool_calls[0].name == "fill_field"
    assert response.tool_calls[0].arguments == {"selector": "#email", "value": "a@example.com"}
    assert response.input_tokens == 50
    assert response.output_tokens == 18
    assert response.reasoning_tokens == 4


def test_cloud_adapter_error_mapping_and_secret_redaction(tmp_path: Path) -> None:
    secret = "nv-super-secret-value"
    cfg = _settings(tmp_path, llm_provider="nvidia", nvidia_api_key=SecretStr(secret))

    auth_adapter = NvidiaLLMAdapter(
        cfg,
        "MODEL_EXTRACT",
        async_transport=httpx.MockTransport(lambda _: httpx.Response(401, json={"error": {"message": "bad key"}})),
    )
    with pytest.raises(LLMError) as exc_info:
        asyncio.run(auth_adapter.invoke(_request(), _SampleOut))
    assert secret not in str(exc_info.value)

    missing_adapter = NvidiaLLMAdapter(
        cfg,
        "MODEL_EXTRACT",
        async_transport=httpx.MockTransport(lambda _: httpx.Response(404, json={"error": {"message": "not found"}})),
    )
    with pytest.raises(LLMUnsupportedCapability):
        asyncio.run(missing_adapter.invoke(_request(), _SampleOut))

    ctx_adapter = NvidiaLLMAdapter(
        cfg,
        "MODEL_EXTRACT",
        async_transport=httpx.MockTransport(
            lambda _: httpx.Response(400, json={"error": {"message": "maximum context length exceeded"}})
        ),
    )
    with pytest.raises(LLMContextOverflow):
        asyncio.run(ctx_adapter.invoke(_request(), _SampleOut))

    def _timeout(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    timeout_adapter = NvidiaLLMAdapter(cfg, "MODEL_EXTRACT", async_transport=httpx.MockTransport(_timeout))
    with pytest.raises(LLMTimeout):
        asyncio.run(timeout_adapter.invoke(_request(), _SampleOut))

    bad_schema_adapter = NvidiaLLMAdapter(
        cfg,
        "MODEL_EXTRACT",
        async_transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"choices": [{"message": {"content": '{"company": "Only"}'}}]})
        ),
    )
    with pytest.raises(LLMSchemaError):
        asyncio.run(bad_schema_adapter.invoke(_request(), _SampleOut))


def test_metered_dispatch_requires_attribution_and_durable_evidence(tmp_path: Path) -> None:
    from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink

    rows: list[dict[str, Any]] = []
    attempts = PostingAttempts("synthetic-run", 1, rows.append)
    transport_log: list[str] = []

    def endpoint(req: httpx.Request) -> httpx.Response:
        transport_log.append(req.method)
        if len(transport_log) == 1:
            raise httpx.ReadTimeout("PRIVATE-REMOTE-DETAIL")
        return httpx.Response(500, json={"error": {"message": "PRIVATE-REMOTE-DETAIL"}})

    cfg = _settings(tmp_path, llm_provider="nvidia")
    transport = httpx.MockTransport(endpoint)

    def invoke(meter: PostingAttempts, settings: AppSettings = cfg) -> None:
        adapter = NvidiaLLMAdapter(settings, "MODEL_EXTRACT", attempts=meter, async_transport=transport)
        asyncio.run(adapter.invoke(_request(), _SampleOut))

    with pytest.raises(AttemptBoundaryError, match="unattributed"):
        invoke(attempts)
    for ctx, ordinal in [(("extract", "other-run"), 1), (("tailor", "synthetic-run"), 2),
                         (("form_fill", "synthetic-run"), 1), (("extract", "synthetic-run"), True)]:
        token = RUN_TRACE.set(ctx)
        keys = RUN_TRACE_KEYS.set({"posting_ordinal": ordinal})
        try:
            with pytest.raises(AttemptBoundaryError, match="unattributed"):
                invoke(attempts)
        finally:
            RUN_TRACE_KEYS.reset(keys)
            RUN_TRACE.reset(token)
    token = RUN_TRACE.set(("extract", "synthetic-run"))
    keys = RUN_TRACE_KEYS.set({"posting_ordinal": 1})
    try:
        with pytest.raises(LLMUnsupportedCapability):
            invoke(attempts, _settings(tmp_path, nvidia_api_key=SecretStr("")))
        sink = JsonlTraceSink(tmp_path)
        sink.traces_dir.write_text("not a directory")
        broken = PostingAttempts("synthetic-run", 1, lambda row: sink.record_direct(row, required=True))
        with pytest.raises(AttemptBoundaryError, match="trace_unavailable"):
            invoke(broken)
        sink = JsonlTraceSink(tmp_path / "unsafe")
        sink.traces_dir.mkdir(parents=True, mode=0o700)
        visible = sink.traces_dir / (datetime.now(UTC).strftime("%Y-%m-%d") + ".jsonl")
        visible.write_text("unchanged")
        visible.chmod(0o644)
        sink.record_direct({"event": "ordinary"})
        with pytest.raises(AttemptBoundaryError, match="trace_unavailable"):
            invoke(broken)
        assert visible.read_text() == "unchanged"
        assert not rows and broken.counts == attempts.counts == [0] and not transport_log
        with pytest.raises(LLMTimeout):
            invoke(attempts)
        with pytest.raises(LLMError) as exc:
            invoke(attempts)
        assert "PRIVATE-REMOTE-DETAIL" not in str(exc.value)
        assert transport_log == ["POST", "POST"] and attempts.counts == [2]
        assert rows == [{"event": "model.dispatch", "provider": "nvidia", "run_id": "synthetic-run",
                         "node": "extract", "posting_ordinal": 1, "attempt": n} for n in (1, 2)]
    finally:
        RUN_TRACE_KEYS.reset(keys)
        RUN_TRACE.reset(token)


def test_draft_retry_spends_its_own_slot_outside_the_four_regular_dispatches() -> None:
    rows: list[dict[str, Any]] = []
    attempts = PostingAttempts("synthetic-run", 1, rows.append)
    keys = RUN_TRACE_KEYS.set({"posting_ordinal": 1})

    def charge(node: str, *, retry: bool = False) -> None:
        token, flag = RUN_TRACE.set((node, "synthetic-run")), DRAFT_RETRY.set(retry)
        try:
            attempts.charge()
        finally:
            DRAFT_RETRY.reset(flag)
            RUN_TRACE.reset(token)

    try:
        for node, retry in [("extract", False), ("extract", False), ("tailor", False), ("tailor", True),
                            ("tailor", False)]:  # extract + its fallback, failed draft, retry, revise
            charge(node, retry=retry)
        assert (attempts.counts, attempts.retries) == ([4], [1])
        assert [(r["node"], r["attempt"]) for r in rows] == [
            ("extract", 1), ("extract", 2), ("tailor", 3), ("tailor", 4), ("tailor", 5)]
        with pytest.raises(AttemptBoundaryError, match="posting_attempt_limit"):
            charge("tailor")  # a 5th regular dispatch
        with pytest.raises(AttemptBoundaryError, match="posting_attempt_limit"):
            charge("tailor", retry=True)  # a second retry for the same posting
        assert len(rows) == 5 and (attempts.counts, attempts.retries) == ([4], [1])
    finally:
        RUN_TRACE_KEYS.reset(keys)


def test_provider_selection_bootstrap_and_cli_flags(tmp_path: Path) -> None:
    ollama_cfg = _settings(tmp_path, llm_provider="ollama")
    nvidia_cfg = _settings(tmp_path, llm_provider="nvidia")
    groq_cfg = _settings(tmp_path, llm_provider="groq")

    assert isinstance(build_extraction_pipeline(ollama_cfg).llm.inner, OllamaLLMAdapter)  # type: ignore[attr-defined]  # EgressGuard
    assert isinstance(build_extraction_pipeline(nvidia_cfg).llm.inner, NvidiaLLMAdapter)  # type: ignore[attr-defined]  # EgressGuard
    assert isinstance(build_extraction_pipeline(groq_cfg).llm.inner, GroqLLMAdapter)  # type: ignore[attr-defined]  # EgressGuard

    require_form_model(nvidia_cfg, forms_enabled=True)
    require_form_model(groq_cfg, forms_enabled=True)

    assert nvidia_cfg.for_public_start().public_start is True
    assert groq_cfg.for_public_start().public_start is True

    with pytest.raises(ConfigurationError, match="config:nvidia_api_key_required"):
        _settings(tmp_path, llm_provider="nvidia", nvidia_api_key=SecretStr("")).for_public_start()
    with pytest.raises(ConfigurationError, match="config:groq_api_key_required"):
        _settings(tmp_path, llm_provider="groq", groq_api_key=SecretStr("")).for_public_start()

    namespaces = {
        _job_model_cache_namespace(ollama_cfg),
        _job_model_cache_namespace(nvidia_cfg),
        _job_model_cache_namespace(groq_cfg),
    }
    assert len(namespaces) == 3

    parser = build_parser()
    assert parser.parse_args(["load", "cv.pdf", "--provider", "nvidia"]).provider == "nvidia"
    assert parser.parse_args(["start", "cv.pdf", "--provider", "groq"]).provider == "groq"
    assert parser.parse_args(["run", "--title", "Dev", "--location", "CA", "--provider", "ollama"]).provider == "ollama"


def test_nvidia_structured_payload_disables_reasoning_but_groq_payload_is_unchanged(tmp_path: Path) -> None:
    # A reasoning model otherwise spends the whole output budget on reasoning (finish=length, empty content).
    bodies: dict[str, list[dict[str, Any]]] = {"nvidia": [], "groq": []}

    def handler_for(provider: str) -> Any:
        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            bodies[provider].append(body)
            if body["response_format"]["type"] == "json_schema":
                return httpx.Response(400, json={"error": {"message": "response_format json_schema unsupported"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"company": "A", "title": "B"}'}}]})
        return handler

    for provider, adapter_cls in (("nvidia", NvidiaLLMAdapter), ("groq", GroqLLMAdapter)):
        adapter = adapter_cls(
            _settings(tmp_path, llm_provider=provider),
            "MODEL_EXTRACT",
            async_transport=httpx.MockTransport(handler_for(provider)),
        )
        asyncio.run(adapter.invoke(_request(), _SampleOut))

    assert [b["chat_template_kwargs"] for b in bodies["nvidia"]] == [{"enable_thinking": False}] * 2
    assert all("chat_template_kwargs" not in b for b in bodies["groq"]) and len(bodies["groq"]) == 2


def test_strict_schema_keeps_a_field_named_title_and_drops_title_annotations(tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"company": "A", "title": "B"}'}}]})

    adapter = NvidiaLLMAdapter(
        _settings(tmp_path, llm_provider="nvidia"), "MODEL_EXTRACT", async_transport=httpx.MockTransport(handler),
    )
    asyncio.run(adapter.invoke(_request(), _SampleOut))
    schema = captured[0]["response_format"]["json_schema"]["schema"]

    assert schema["required"] == ["company", "title"]
    assert schema["properties"] == {"company": {"type": "string"}, "title": {"type": "string"}}
    assert "title" not in schema


@pytest.mark.parametrize(("status", "body", "error"), [
    (400, {"error": {"message": "response_format unsupported"}}, LLMError),
    (200, {"choices": [{"message": {"content": '{"company":"A","title":"B","extra":"X"}'}}]}, LLMSchemaError),
])
def test_nvidia_writer_uses_one_json_object_dispatch_and_enforces_schema(
    tmp_path: Path, status: int, body: dict[str, Any], error: type[Exception],
) -> None:
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(status, json=body)

    request = _request().model_copy(update={"model_role": "MODEL_WRITER"})
    adapter = NvidiaLLMAdapter(_settings(tmp_path), "MODEL_WRITER", async_transport=httpx.MockTransport(handler))
    with pytest.raises(error):
        asyncio.run(adapter.invoke(request, _SampleOut))
    payload, = sent
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["chat_template_kwargs"] == {"enable_thinking": False} and "reasoning_budget" not in payload
    system, human = payload["messages"]
    assert system["role"] == "system" and request.messages[0].content in system["content"]
    assert '"additionalProperties":false' in system["content"].replace(" ", "")
    assert human == {"role": "user", "content": request.messages[-1].content}


def test_malformed_http_envelope_does_not_retain_decoder_exception(tmp_path: Path) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=b"not-json PRIVATE-FIXTURE"))
    adapter = NvidiaLLMAdapter(_settings(tmp_path), "MODEL_EXTRACT", async_transport=transport)
    with pytest.raises(LLMSchemaError) as caught:
        asyncio.run(adapter.invoke(_request(), _SampleOut))
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert "PRIVATE-FIXTURE" not in str(caught.value) and caught.value.raw_text is None


@pytest.mark.parametrize(
    ("role", "status", "asked"),
    [
        ("MODEL_EXTRACT", 200, ["base/model"]),
        ("MODEL_WRITER", 200, ["strong/writer"]),
        ("MODEL_WRITER", 404, ["strong/writer", "base/model"]),
        ("MODEL_WRITER", 503, ["strong/writer", "base/model"]),
    ],
)
def test_each_role_has_its_model_and_falls_back_when_it_is_unavailable(
    tmp_path: Path, role: Any, status: int, asked: list[str]
) -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content)["model"])
        if seen[-1] == "strong/writer" and status != 200:
            return httpx.Response(status, json={"detail": "unavailable"})
        content = json.dumps({"company": "Acme", "title": "Dev"})
        choice = {"message": {"content": content}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice]})

    settings = _settings(tmp_path, nvidia_model="base/model", nvidia_writer_model="strong/writer")
    adapter = NvidiaLLMAdapter(settings, role, async_transport=httpx.MockTransport(answer))

    result = asyncio.run(adapter.invoke(_request().model_copy(update={"model_role": role}), _SampleOut))

    assert seen == asked and result.model_name == asked[-1]
    assert settings.effective_model_name(role) == asked[0]


def test_the_writer_default_is_its_own_model_and_empty_means_the_base_model(tmp_path: Path) -> None:
    assert _settings(tmp_path).effective_model_name("MODEL_WRITER") == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    plain = _settings(tmp_path, nvidia_model="base/model", nvidia_writer_model="")
    assert plain.effective_model_name("MODEL_WRITER") == "base/model"
