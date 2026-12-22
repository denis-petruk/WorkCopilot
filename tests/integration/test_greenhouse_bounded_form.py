"""Offline bounded form run: public board, scripted NVIDIA wire, a fake page; the run stops before Submit."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.skills.application.service import SkillCatalogService
from job_automation.tailoring.application.service import Decision
from tests.support.forms_rig import _KNOWN, _form
from tests.support.html_page import HtmlPage
from tests.support.offline import seed_candidate
from tests.support.sample_data import sample_tailor_case

_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
_CV = '<label for="cv">Resume</label><input id="cv" type="file" required>'


@dataclass
class _Page(HtmlPage):
    """Keeps the full upload path, which the base fake reduces to a file name."""

    uploads: list[str] = field(default_factory=list)

    async def upload(self, field_id: str, path: str) -> None:
        self.uploads.append(path)
        await super().upload(field_id, path)


def _board(rows: list[dict[str, Any]]) -> Any:
    async def handle(self: object, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "https://boards-api.greenhouse.io/v1/boards/example/jobs"
        return httpx.Response(200, json={"jobs": rows})

    return handle


def _postings() -> list[dict[str, Any]]:
    return [
        {"id": i, "title": "Software Engineer " + marker, "company_name": "Example Corp",
         "location": {"name": "Remote - Canada"},
         "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{i}",
         "content": f"Required: {skills}. Team: {marker}." if marker != "Cedar" else None}
        for i, marker, skills in [(1, "Amber", "Python"), (2, "Birch", "Python and SQL"), (3, "Cedar", "Python")]
    ]


def _completion(message: dict[str, Any]) -> httpx.Response:
    usage = {"prompt_tokens": 8, "completion_tokens": 5}
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})


def _tool_turn(body: dict[str, Any]) -> httpx.Response:
    """The form tool loop: draft the open answer once, then finish."""
    assert "park_application" in {t["function"]["name"] for t in body["tools"]}
    if any(m.get("role") == "tool" for m in body["messages"]):
        return _completion({"content": "Done."})
    draft = {"name": "draft_open_response", "arguments": json.dumps({"field_ids": ["why"]})}
    return _completion({"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": draft}]})


def _schema_name(body: dict[str, Any]) -> str:
    """Which stage asks, from the response format or the schema quoted in the system message."""
    fmt = body.get("response_format") or {}
    if fmt.get("type") == "json_schema":
        return str(fmt["json_schema"]["name"])
    shape = json.loads(body["messages"][0]["content"].split("matching this schema: ", 1)[1])
    props = set(shape["properties"])
    if "required_skills" in props:
        return "JobModelExtraction"
    if "resume" in props:
        return "_DraftDTO"
    return "_LetterDTO" if props == {"letter"} else "form"


def _scripted_content(schema: str, marker: str) -> dict[str, Any]:
    if schema == "JobModelExtraction":
        skills = ["Python", "SQL"] if marker == "Birch" else ["Python"]
        return {"required_skills": [{"name": s} for s in skills]}
    if schema == "_DraftDTO":
        draft: dict[str, Any] = sample_tailor_case()["responses"][0]
        if marker == "Birch":
            draft["letter"] = "Too short."
        return draft
    if schema == "_LetterDTO":
        return {"letter": "Still short."}
    return {"answers": [{"id": "why", "value": "I enjoy building reliable services."}]}  # one open answer, no submit


def _nvidia(wire: list[tuple[str, str]], req: httpx.Request) -> httpx.Response:
    body = json.loads(req.content)
    if "tools" in body:
        wire.append(("", "tools"))
        return _tool_turn(body)
    text = json.dumps(body["messages"])
    marker = next((w for w in ("Amber", "Birch") if w in text), "")
    schema = _schema_name(body)
    wire.append((marker, schema))
    return _completion({"content": json.dumps(_scripted_content(schema, marker))})


def _seed_app(root: Path, monkeypatch: pytest.MonkeyPatch) -> SQLiteDatabase:
    for name, value in (
        ("APP_DATA_ROOT", str(root)), ("TRACE", "1"), ("NVIDIA_API_KEY", "fiction-secret"),
        ("RUN_TITLE", "Software Engineer"), ("RUN_LOCATION", "CA"),
    ):  # fmt: skip
        monkeypatch.setenv(f"JOB_AGENT_{name}", value)
    db = SQLiteDatabase(root / "application.db")
    db.apply_migrations()
    seed_candidate(db)
    SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()
    return db


def _script_network(monkeypatch: pytest.MonkeyPatch, wire: list[tuple[str, str]]) -> None:
    """A public board and a scripted model; nothing that could apply, checkpoint or resolve may be built."""

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("application, checkpoint or resolve capability constructed")

    for name in ("ChromeJDPage", "build_resolve_service", "SQLiteOutcomeStore", "open_run_state"):
        monkeypatch.setattr(bootstrap, name, forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _board(_postings()))
    wired = httpx.MockTransport(partial(_nvidia, wire))  # the tool loop posts synchronously, the rest asynchronously
    monkeypatch.setattr(
        bootstrap, "NvidiaLLMAdapter", partial(NvidiaLLMAdapter, async_transport=wired, sync_transport=wired)
    )


@dataclass
class _Owner:
    """The browser and the terminal: what was opened, reviewed and handed over."""

    page: _Page
    opened: list[str] = field(default_factory=list)
    reviews: list[str] = field(default_factory=list)
    handoffs: list[int] = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        @asynccontextmanager
        async def browser(settings: object, job: object, text: str, *, resume_pdf: Path | None = None
                          ) -> AsyncIterator[tuple[_Page, str]]:
            self.opened.append(str(resume_pdf))
            yield self.page, str(resume_pdf)

        async def review(pair: object) -> Decision:
            self.reviews.append("doc_review")
            return Decision("approve")

        monkeypatch.setattr(_job_search, "_browser", browser)
        monkeypatch.setattr(_job_search, "_terminal_review", review)
        monkeypatch.setattr(_job_search, "_manual_handoff", lambda: self.handoffs.append(self.page.clicks))


def _form_for(pages: str) -> str:
    if pages == "clean":
        return _form(*_KNOWN, _CV, _WHY, final=True)
    return _form(*_KNOWN, _CV, '<label for="ssn">Social security number</label><input id="ssn" type="text" required>')


@pytest.mark.parametrize("pages", ["clean", "missing"])
def test_bounded_form_run_stops_at_no_submit(
    pages: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "fiction"
    db = _seed_app(root, monkeypatch)
    wire: list[tuple[str, str]] = []
    _script_network(monkeypatch, wire)
    owner = _Owner(_Page([_form_for(pages)]))
    owner.install(monkeypatch)
    page = owner.page

    args = ["run", "--provider", "nvidia", "--greenhouse-board", "example", "--form-site", "greenhouse",
            "--no-submit", "--max-postings", "3"]
    assert app.main(args) == 0
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    path = Path(summary["report"])
    report = json.loads(path.read_text())
    keys = [hashlib.sha256(f"greenhouse:example:{n}".encode()).hexdigest()[:12] for n in range(1, 4)]
    rows = report["postings"]
    assert [r["key"] for r in rows] == keys

    # Only the proceed posting (Amber) reached the form; the gate-parked one (Birch) never opened a page.
    assert owner.reviews == ["doc_review"] and len(owner.opened) == 1 and page.clicks == 0
    amber, birch, cedar = rows
    assert birch["status"] == "parked" and birch["reason"] == "DOCS:letter_length"
    assert cedar["reason"] == "jd_not_found"
    assert page.uploads and all(Path(p).is_absolute() and Path(p).is_file() for p in page.uploads)
    assert Path(page.uploads[0]).parent == path.parent / keys[0]
    check = _check_stopped if pages == "clean" else _check_parked
    check(owner, amber, report)
    assert report["counts"]["tailored"] == 2
    assert not (root / "run-state.db").exists()
    with db.transaction(write=False) as conn:
        for table in ("pipeline_postings", "posting_outcomes", "submit_attempts"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
    _check_traces(root, path.parent.name, wire, clean=pages == "clean")


def _check_stopped(owner: _Owner, amber: dict[str, Any], report: dict[str, Any]) -> None:
    assert owner.handoffs == [0]
    assert amber["status"] == "cancelled" and "NO_SUBMIT" in amber["detail"]
    assert report["form_status"] == "cancelled" and report["form_reasons"] == ["NO_SUBMIT"]
    assert "Stopped before Submit" in report["next_step"]
    assert owner.page.values["why"] == "I enjoy building reliable services."


def _check_parked(owner: _Owner, amber: dict[str, Any], report: dict[str, Any]) -> None:
    assert owner.handoffs == []
    assert amber["status"] == "parked" and amber["reason"] == "MISSING:Social security number"
    assert "MISSING:Social security number" in amber["detail"]


def _check_traces(root: Path, run_id: str, wire: list[tuple[str, str]], *, clean: bool) -> None:
    traces = [json.loads(line) for file in (root / "traces").glob("*.jsonl") for line in file.read_text().splitlines()]
    dispatches = [r for r in traces if r.get("run_id") == run_id and r.get("event") == "model.dispatch"]
    per_ordinal: dict[int, int] = {}
    for row in dispatches:
        assert row["node"] in ("extract", "tailor")
        per_ordinal[row["posting_ordinal"]] = per_ordinal.get(row["posting_ordinal"], 0) + 1
    assert per_ordinal and all(n <= 4 for n in per_ordinal.values())
    form_rows = [r for r in traces if r.get("workflow") == "forms"]
    assert len(form_rows) == sum(schema in ("form", "tools") for _, schema in wire)
    if clean:
        assert form_rows
    assert all(r["run_id"] == run_id and r["posting_ordinal"] == 1 and r["node"] for r in form_rows)
