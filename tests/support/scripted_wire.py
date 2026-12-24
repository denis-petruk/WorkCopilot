"""The scripted NVIDIA endpoint and public board shared by the offline run tests."""

from __future__ import annotations

import asyncio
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
    if "titles" in props:
        return "SearchIdea"
    if "required_skills" in props:
        return "JobModel"
    return "_DraftDTO" if "resume" in props else "_LetterDTO" if props == {"letter"} else "form"


def reply(message: dict[str, Any]) -> httpx.Response:
    usage = {"prompt_tokens": 8, "completion_tokens": 5}
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})


def install(
    monkeypatch: pytest.MonkeyPatch,
    model: Callable[[httpx.Request], httpx.Response],
    board: Callable[[httpx.Request], list[dict[str, Any]]],
) -> None:
    """Answer model calls with ``model`` and public board requests with the rows ``board`` returns."""

    async def get(self: object, request: httpx.Request) -> httpx.Response:
        rows, number = board(request), request.url.path.rpartition("/")[2]
        if number == "jobs":  # a listing comes without the posting texts
            return httpx.Response(200, json={"jobs": [{k: v for k, v in r.items() if k != "content"} for r in rows]})
        return httpx.Response(200, json=next(row for row in rows if str(row["id"]) == number))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", get)
    async def answer(request: httpx.Request) -> httpx.Response:
        return await asyncio.to_thread(model, request)  # as on a real wire, the program goes on while it waits

    transport = httpx.MockTransport(answer)
    monkeypatch.setattr(bootstrap, "NvidiaLLMAdapter", partial(NvidiaLLMAdapter, async_transport=transport))
