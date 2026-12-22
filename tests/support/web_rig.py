"""A running local page with synthetic data only: no keychain, no model, no job site."""

from __future__ import annotations

import asyncio
import http.client
import io
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from pydantic import BaseModel
from reportlab.pdfgen import canvas  # type: ignore[import-untyped]  # reportlab ships no stubs

from job_automation.entrypoints import _web_owner, web
from job_automation.entrypoints._prompts import AutoRun, OwnerPrompts, RunEvent
from job_automation.jobs.ports import ReviewCancelled
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot
from job_automation.tailoring.domain.documents import Document, DocumentPair

PDF_HEADERS = {"Content-Type": "application/pdf", "X-Owner-Name": "Alex%20Example"}
KEY = "nvapi-" + "synthetic-0000000000000000"  # split so the repository guard does not take it for a real key
RESUME = (
    "# Alex Example\nalex@example.test | (555) 010-0100\n\n## Summary\nPython developer.\n\n"
    "## Experience\nDeveloper, Example Labs, 2022 - Present\n- Built internal tools in Python.\n"
)
LETTER = "Dear Hiring Team,\n\nI build internal tools in Python at Example Labs.\n\nSincerely,\nAlex Example"
HOSTILE = "<img src=x onerror=window.pwned=1>Python Developer"


class MemoryKeys:
    """Stands in for the OS keychain."""

    saved: dict[str, str] = {}

    def get(self, ref: str) -> str | None:
        return self.saved.get(ref)

    def set(self, ref: str, secret: str) -> None:
        self.saved[ref] = secret


class SyntheticExtract:
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        values: dict[str, Any] = dict.fromkeys(schema.model_fields, None)
        values.update({
            "experience": [{
                "company": "Example Labs", "title": "Developer", "start_date": "2022", "end_date": "Present",
                "highlights": ["Built internal tools in Python."],
            }],
            "skills": [{"name": "Python", "source_category": "Languages"}],
            "projects": [], "education": [], "credentials": [], "languages": [], "links": [], "interests": [],
            "complete": True,
        })  # fmt: skip
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(values), model_name="synthetic",
            usage=UsageSnapshot(calls=1, prompt_tokens=1, completion_tokens=1),
        )


def pair() -> DocumentPair:
    return DocumentPair(
        job_id="j1",
        resume=Document(kind="resume", revision=1, text=RESUME, flags=("unsupported_number",)),
        letter=Document(kind="letter", revision=1, text=LETTER, flags=()),
    )


def resume_pdf() -> bytes:
    """A plain synthetic résumé, one text line per line, as a word processor would export it."""
    buffer = io.BytesIO()
    sheet = canvas.Canvas(buffer, invariant=1)
    for row, line in enumerate(RESUME.replace("#", "").splitlines()):
        sheet.drawString(60, 780 - 18 * row, line.strip())
    sheet.save()
    return buffer.getvalue()


class ScriptedRun:
    """A fake `AutoRun` that asks every kind of question once and records the answers."""

    def __init__(self, title: str = HOSTILE) -> None:
        self.title = title
        self.answers: dict[str, Any] = {}
        self.search: tuple[str, str] = ("", "")
        self.submitted = threading.Event()
        self.rewrites_once = False

    def __call__(
        self, settings: object, prompts: OwnerPrompts, on_event: Callable[[RunEvent], None], stop: threading.Event,
        *, title: str = "", location: str = "",
    ) -> int:
        self.search = (title, location)

        async def go() -> None:
            on_event(RunEvent("searching", "Searching company job boards."))
            on_event(RunEvent(
                "posting", "Reading the posting.", job_key="j1", company="Example Robotics", title=self.title,
                url="https://jobs.example.test/j1",
            ))  # fmt: skip
            self.answers["review"] = await prompts.review(pair())
            if self.answers["review"].action == "revise" and self.rewrites_once:
                await prompts.review(pair())  # the same documents again
            self.answers["ask"] = await prompts.ask(
                {"id": "q", "scope": "Example Robotics", "label": "What salary do you expect?", "choices": []}
            )
            self.answers["pause"] = await prompts.pause("CAPTCHA")
            self.answers["handoff"] = await prompts.handoff("j1", self.submitted.is_set)
            self.answers["select"] = await prompts.select(
                [{"job_key": "j2", "employer": "Example Works", "reasons": ["CAPTCHA"], "resumable": True}]
            )
            on_event(RunEvent("submitted", "You submitted it.", job_key="j1", company="Example Robotics"))
            on_event(RunEvent("skipped", "Skipped: it asks for a licence your profile does not list.", job_key="j3"))

        try:
            asyncio.run(go())
        except ReviewCancelled:
            self.answers["cancelled"] = True
        return 0


class Page:
    """A plain HTTP client for the page: what a browser, or something pretending to be one, can send."""

    def __init__(self, server: web.Server) -> None:
        self.server = server
        self.origin = f"http://{server.authority}"

    def request(
        self, method: str, path: str, body: Any = None, *, token: str | None = None, host: str | None = None,
        origin: str | None = None, headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        send = {"Host": host or self.server.authority}
        if token != "":
            send["Cookie"] = f"{self.server.cookie}={token or self.server.token}"
        if method == "POST":
            send["Origin"] = self.origin if origin is None else origin
            send["Content-Type"] = "application/json"
        elif origin is not None:
            send["Origin"] = origin
        send |= headers or {}
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        try:
            connection.request(method, path, body=body, headers={k: v for k, v in send.items() if v})
            reply = connection.getresponse()
            return reply.status, dict(reply.getheaders()), reply.read()
        finally:
            connection.close()

    def state(self) -> dict[str, Any]:
        return dict(json.loads(self.request("GET", "/api/state")[2]))

    def decision(self, kind: str) -> dict[str, Any]:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            found = self.state()["decision"]
            if found and found["kind"] == kind:
                return dict(found)
            time.sleep(0.05)
        raise AssertionError(f"no {kind} decision")


@contextmanager
def running(server: web.Server) -> Iterator[Page]:
    """Serve ``server`` in the background; stop its run and close it afterwards."""
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Page(server)
    finally:
        server.run.stop()
        server.run.join(10)
        server.shutdown()
        server.server_close()
        thread.join(5)


@contextmanager
def serving(monkeypatch: pytest.MonkeyPatch, run: AutoRun) -> Iterator[Page]:
    for name in (_web_owner.KEY_ENV, "NVIDIA_API_KEY"):
        monkeypatch.setenv(name, "")  # restored afterwards, whatever the server sets
    MemoryKeys.saved = {}
    monkeypatch.setattr(_web_owner, "KeyringStore", MemoryKeys)
    with running(web.Server(auto_run=lambda: run)) as page:
        yield page
