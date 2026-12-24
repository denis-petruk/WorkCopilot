"""A running local page with synthetic data only: no keychain, no model, no job site."""

from __future__ import annotations

import asyncio
import http.client
import io
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from typing import Any

import pytest
from pydantic import BaseModel
from reportlab.pdfgen import canvas

from job_automation.candidate.domain.models import Candidate
from job_automation.entrypoints import _owner, bootstrap, web
from job_automation.entrypoints._search import Ending
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.run_ports import Documents, Person, RunEvent
from job_automation.shared.llm import LLMRequest, LLMResult
from job_automation.tailoring.domain.documents import Document, DocumentPair
from tests.support.sample_data import build_job

PDF_HEADERS = {"Content-Type": "application/pdf"}
KEY = "nvapi-" + "synthetic-0000000000000000"  # split so the repository guard does not take it for a real key
RESUME = (
    "# Alex Example\nalex@example.test | (555) 010-0100\n\n## Summary\nPython developer.\n\n"
    "## Experience\nDeveloper, Harbor Labs, 2022 - Present\n- Built internal tools in Python.\n"
)
LETTER = "Dear Hiring Team,\n\nI build internal tools in Python at Harbor Labs.\n\nSincerely,\nAlex Example"
HOSTILE = "<img src=x onerror=window.pwned=1>Python Developer"


class MemoryKeys:
    """Stands in for the OS keychain."""

    saved: dict[str, str] = {}

    def get_password(self, service: str, ref: str) -> str | None:
        return self.saved.get(ref)

    def set_password(self, service: str, ref: str, secret: str) -> None:
        self.saved[ref] = secret


class SyntheticExtract:
    """Reads the same history out of any résumé, and keeps what it was sent."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.sent.append(str(request.messages))
        values: dict[str, Any] = dict.fromkeys(schema.model_fields, None)
        values.update({
            "experience": [{
                "company": "Harbor Labs", "title": "Developer", "start_date": "2022", "end_date": "Present",
                "highlights": ["Built internal tools in Python."],
            }],
            "skills": [{"name": "Python", "source_category": "Languages"}],
            "projects": [], "education": [], "credentials": [], "languages": [], "links": [], "interests": [],
            "complete": True,
        })  # fmt: skip
        return LLMResult(
            parsed=schema.model_validate(values),
            prompt_tokens=1, completion_tokens=1,
        )


def pair() -> DocumentPair:
    return DocumentPair(
        resume=Document(text=RESUME, flags=("bullet_dropped",)),
        letter=Document(text=LETTER),
    )


def documents() -> Documents:
    written = pair()
    return Documents(written, {
        "resume.pdf": render_resume_pdf(RESUME), "resume.txt": RESUME,
        "letter.pdf": render_letter_pdf(
            LETTER, RESUME, company="Example Robotics", role="Developer", today=date(2026, 1, 5)
        ),
    })  # fmt: skip


def resume_pdf(text: str = RESUME) -> bytes:
    """A plain synthetic résumé, one text line per line, as a word processor would export it."""
    buffer = io.BytesIO()
    sheet = canvas.Canvas(buffer, invariant=1)
    for row, line in enumerate(text.replace("#", "").splitlines()):
        sheet.drawString(60, 780 - 18 * row, line.strip())
    sheet.save()
    return buffer.getvalue()


class ScriptedRun:
    """Stands in for ``search_jobs``: one job with its two stops, and what the owner answered at each."""

    def __init__(self, title: str = HOSTILE) -> None:
        self.title = title
        self.answers: list[Any] = []
        self.search: tuple[str, str] = ("", "")
        self.clicked = threading.Event()  # the owner pressed Submit in Chrome
        self.recheck: tuple[str, ...] = ("What salary do you expect?",)
        self.stopped = False
        self.auto_clicks, self.confirms = 0, True  # by auto submit
        self.windows = 0  # how often the filled form was opened for the owner
        self.sent_here = 0  # applications this company already got

    def job(self) -> Job:
        found = build_job({"title": "x", "company": "Example Robotics", "description": "x", "terms": ["Python"]})
        return found.model_copy(update={"posting": found.posting.model_copy(update={"title": self.title})})

    async def __call__(
        self, settings: object, person: Person, say: Callable[[RunEvent], None], *, title: str = "", location: str = ""
    ) -> Ending:
        self.search, job = (title, location), self.job()
        where = {"job_key": "j1", "company": "Example Robotics", "title": self.title,
                 "url": "https://jobs.example.test/j1"}
        say(RunEvent("searching", "Looking through the job boards."))
        say(RunEvent("posting", "Writing your résumé and letter.", **where))

        async def clicked() -> bool:
            return self.clicked.is_set()

        async def submit() -> bool:
            self.auto_clicks += 1
            return self.confirms

        async def show() -> tuple[str, ...]:
            self.windows += 1
            return self.recheck

        try:
            self.answers.append(await person.approve(job, documents(), self.sent_here))
            if self.answers[-1]:
                say(RunEvent("waiting", "The form is filled in.", **where))
                self.answers.append(await person.hand_over(job, self.recheck, clicked, submit, show))
                say(RunEvent("submitted", "You sent it.", **where))
        except asyncio.CancelledError:
            self.stopped = True
            raise
        say(RunEvent("skipped", "Skipped. The form couldn’t be filled in.", job_key="j3"))
        return Ending("That’s all of them. No matching jobs left.")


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

    def post(self, path: str, body: Any) -> dict[str, Any]:
        """A request the page must accept."""
        headers = PDF_HEADERS if isinstance(body, bytes) else None
        status, _, reply = self.request("POST", path, body, headers=headers)
        assert status == 200, reply
        return dict(json.loads(reply))

    def load(self, text: str = RESUME, name: str = "Alex Example") -> dict[str, Any]:
        """Upload a résumé and say whose it is, unless the page already knows."""
        now = self.post("/api/resume", resume_pdf(text))
        return self.post("/api/name", {"name": name}) if now["step"] == "name" else now

    def details(self) -> dict[str, Any]:
        return dict(json.loads(self.request("GET", "/api/details")[2]))

    def form(self, **typed: str) -> dict[str, Any]:
        """What the check screen sends: the contacts as shown or ``typed`` over."""
        contacts = {row["key"]: row["value"] for row in self.details()["contacts"]} | {"country": "Canada"} | typed
        return {"title": "", "location": "", "contacts": contacts, "private": []}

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
def serving(monkeypatch: pytest.MonkeyPatch, search: Any, model: Any = None) -> Iterator[Page]:
    """The page with ``search`` in place of the real one and ``model`` answering for NVIDIA."""
    for name in (_owner.KEY_ENV, "NVIDIA_API_KEY"):
        monkeypatch.setenv(name, "")  # restored afterwards, whatever the server sets
    MemoryKeys.saved = {}
    monkeypatch.setattr(_owner, "keyring", MemoryKeys())
    monkeypatch.setattr(web, "search_jobs", search)
    port = model or SyntheticExtract()
    monkeypatch.setattr(bootstrap, "NvidiaLLMAdapter", lambda *_: port)
    with running(web.Server()) as page:
        yield page


def began(page: Page, **search: str) -> Mapping[str, Any]:
    """The whole set-up: key, résumé, the one screen, the one button."""
    page.post("/api/key", {"key": KEY})
    page.load()
    return page.post("/api/begin", page.form() | search)


def read_resume(
    settings: AppSettings, data: bytes, *, port: Any = None, name: str = "Alex Example",
    private: list[str] | None = None,
) -> Candidate:
    """Read a résumé as the page does; ``private`` is None while nobody has checked the lines."""
    service = bootstrap.build_intake_container(settings, llm_port=port or SyntheticExtract()).service
    return asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=data, owner_name=name, private_lines=private
    ))  # fmt: skip
