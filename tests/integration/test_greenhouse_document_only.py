"""Offline CLI-to-PDF boundary: public board, generated profile, scripted model responses."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.llm import LLMError, LLMRequest, LLMResult
from job_automation.skills.application.service import SkillCatalogService
from tests.support.offline import seed_candidate
from tests.support.sample_data import Recorded, sample_tailor_case


@pytest.mark.parametrize(("limit", "scenario"), [
    (1, "normal"), (3, "normal"), (3, "no_authorization"), (3, "writer_error"),
])
def test_bounded_documents(
    limit: int, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "fiction"
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(root))
    monkeypatch.setenv("JOB_AGENT_TRACE", "0")
    db = SQLiteDatabase(root / "application.db")
    db.apply_migrations()
    seed_candidate(db, {"work_authorizations": []} if scenario == "no_authorization" else None)
    SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()
    with db.transaction(write=False) as conn:
        before = tuple(conn.execute("SELECT * FROM candidates").fetchone())
    board_requests: list[str] = []
    extracted: list[str] = []
    drafts: list[str] = []

    async def board(self: object, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "https://boards-api.greenhouse.io/v1/boards/example/jobs?content=true"
        board_requests.append(str(request.url))
        rows = [
            {"id": i, "title": "Software Engineer " + marker, "company_name": "Example Corp",
             "location": {"name": "Remote - Canada"},
             "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{i}",
             "content": f"Required: {skills}. Team: {marker}." if marker != "Cedar" else None}
            for i, marker, skills in [
                (1, "Amber", "Python"), (1, "Amber", "Python"), (2, "Birch", "Python and SQL"),
                (3, "Cedar", "Python"), (4, "Violet", "Python"),
            ]
        ]
        return httpx.Response(200, json={"jobs": rows})

    class Model:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            content = request.messages[-1].content
            marker = next(word for word in ("Amber", "Birch", "Cedar", "Violet") if word in content)
            if request.schema_name == "JobModel":
                extracted.append(marker)
                skills = ["Python", "SQL"] if marker == "Birch" else ["Python"]
                return await Recorded([{"required_skills": [{"name": s} for s in skills]}]).invoke(request, schema)
            if request.schema_name == "_DraftDTO":
                drafts.append(marker)
                if scenario == "writer_error":
                    raise LLMError("fictional_writer_failure")
                draft = sample_tailor_case()["responses"][0]
                if marker == "Birch":
                    draft["letter"] = "Too short."
                return await Recorded([draft]).invoke(request, schema)
            assert request.schema_name == "_LetterDTO" and marker == "Birch"
            return await Recorded([{"letter": "Still short."}]).invoke(request, schema)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("application, browser or checkpoint capability constructed")

    for name in ("ChromeJDPage", "build_resolve_service", "SQLiteOutcomeStore", "SQLiteSubmitLedger", "open_run_state"):
        monkeypatch.setattr(bootstrap, name, forbidden)
    monkeypatch.setattr(_job_search, "attach_form_stage", forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", board)
    monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: Model())
    monkeypatch.setenv("JOB_AGENT_RUN_TITLE", "Software Engineer")
    monkeypatch.setenv("JOB_AGENT_RUN_LOCATION", "CA")
    rc = app.main(["run", "--greenhouse-board", "example", "--no-form", "--max-postings", str(limit)])
    assert rc == (1 if scenario == "writer_error" else 0)
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    path = Path(summary["report"])
    report = json.loads(path.read_text())
    assert len(board_requests) == 1
    assert extracted == (["Amber"] if limit == 1 else ["Amber", "Birch"])
    assert report["counts"]["screened"] == limit
    assert report["form_status"] == "not_run"
    assert not (root / "run-state.db").exists() and not (root / "documents").exists()
    with db.transaction(write=False) as conn:
        assert tuple(conn.execute("SELECT * FROM candidates").fetchone()) == before
        for table in ("pipeline_postings", "posting_outcomes", "submit_attempts"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
    rows = report["postings"]
    if scenario == "no_authorization":
        assert not drafts and report["counts"]["eligible"] == 0
        assert {r["status"] for r in rows} == {"skipped"}
        assert not list(path.parent.glob("*/resume.pdf"))
    elif scenario == "writer_error":
        assert report["stopped"] == "error" and len(drafts) == 1
        assert report["counts"]["tailored"] == 0
        assert [r["status"] for r in rows if r["last_step"] == "tailor"] == ["failed"]
        assert not any(r["status"] == "document_ready" for r in rows)
    else:
        assert report["stopped"] == "after_tailoring"
        assert drafts == (["Amber"] if limit == 1 else ["Birch", "Amber"])  # strongest first, not API order
        ready, = [r for r in rows if r["status"] == "document_ready"]
        assert ready["gate"] == "passed" and ready["reason"] is None
        assert (path.parent / ready["key"] / "resume.pdf").read_bytes().startswith(b"%PDF-")
        assert report["counts"]["parked"] == (0 if limit == 1 else 1)
        if limit == 3:
            park, = [r for r in rows if r["status"] == "parked"]
            assert park["gate"] == "parked" and park["reason"] == "DOCS:letter_length"
            assert any(r["reason"] == "jd_not_found" for r in rows)
