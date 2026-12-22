"""The scripted NVIDIA endpoint and public board shared by the offline run tests."""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import bootstrap
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter


def schema_of(body: dict[str, Any]) -> str:
    """Which answer a chat request asks for."""
    fmt = body.get("response_format") or {}
    if fmt.get("type") == "json_schema":
        return str(fmt["json_schema"]["name"])
    shape = json.loads(body["messages"][0]["content"].split("matching this schema: ", 1)[1])
    props = set(shape["properties"])
    if "required_skills" in props:
        return "JobModelExtraction"
    return "_DraftDTO" if "resume" in props else "_LetterDTO" if props == {"letter"} else "form"


def reply(message: dict[str, Any]) -> httpx.Response:
    usage = {"prompt_tokens": 8, "completion_tokens": 5}
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})


def draft_open_answer(body: dict[str, Any], done: str = "Done.") -> httpx.Response:
    """The form tool loop: draft the open answer once, then finish."""
    if any(m.get("role") == "tool" for m in body["messages"]):
        return reply({"content": done})
    arguments = json.dumps({"field_ids": ["why"]})
    call = {"id": "c1", "type": "function", "function": {"name": "draft_open_response", "arguments": arguments}}
    return reply({"content": "", "tool_calls": [call]})


def install(
    monkeypatch: pytest.MonkeyPatch,
    model: Callable[[httpx.Request], httpx.Response],
    board: Callable[[httpx.Request], list[dict[str, Any]]],
) -> None:
    """Answer model calls with ``model`` and public board requests with the rows ``board`` returns."""

    async def get(self: object, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jobs": board(request)})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", get)
    transport = httpx.MockTransport(model)
    monkeypatch.setattr(
        bootstrap, "NvidiaLLMAdapter", partial(NvidiaLLMAdapter, async_transport=transport, sync_transport=transport)
    )
