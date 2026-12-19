"""Offline CLI-to-PDF boundary: public board, generated profile, scripted model responses."""

from __future__ import annotations

import hashlib
import json
from functools import partial
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.llm import LLMError, LLMRequest, LLMResult
from job_automation.skills.application.service import SkillCatalogService
from tests.support.offline import seed_candidate
from tests.support.sample_data import Recorded, sample_tailor_case


def test_bounded_nvidia_rejects_disabled_trace_before_storage(tmp_path: Path) -> None:
    root = tmp_path / "untouched"
    settings = AppSettings(app_data_root=root, llm_provider="nvidia", trace_enabled=False)
    with pytest.raises(ValueError, match="attempt_trace_required"):
        bootstrap.build_pipeline_ports(
            settings, title="Developer", location="CA", greenhouse_board="example", max_postings=1
        )
    assert not root.exists()


@pytest.mark.parametrize(("limit", "scenario"), [
    (1, "normal"), (3, "normal"), (3, "no_authorization"), (3, "writer_error"),
    (3, "metered"), (3, "revision_at_limit"), (3, "extract_error"), (3, "invalid_extract"),
])
def test_bounded_documents(
    limit: int, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    metered = scenario in {"metered", "revision_at_limit", "extract_error", "invalid_extract"}
    root = tmp_path / "fiction"
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(root))
    monkeypatch.setenv("JOB_AGENT_TRACE", "1" if metered else "0")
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
        assert str(request.url) == "https://boards-api.greenhouse.io/v1/boards/example/jobs"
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

    # Independent wire log uses only the fixture marker and request schema, not production trace metadata.
    wire: list[tuple[str, str]] = []

    def dispatch(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        body = json.loads(req.content)
        marker = next(w for w in ("Amber", "Birch") if w in body["messages"][-1]["content"])
        fmt = body["response_format"]
        if fmt["type"] == "json_schema":
            schema = fmt["json_schema"]["name"]
        else:
            assert fmt == {"type": "json_object"}
            shape = json.loads(body["messages"][0]["content"].split("matching this schema: ", 1)[1])
            props = shape["properties"]
            if "required_skills" in props:
                schema = "JobModelExtraction"
            else:
                assert set(props) in ({"resume", "letter"}, {"letter"})
                schema = "_DraftDTO" if "resume" in props else "_LetterDTO"
        wire.append((marker, schema))
        if schema == "JobModelExtraction":
            n = wire.count((marker, schema))
            if marker not in extracted:
                extracted.append(marker)
            if scenario == "extract_error" and marker == "Amber":
                return httpx.Response(503)
            if scenario == "invalid_extract" and marker == "Birch":
                return httpx.Response(200, json={"choices": [{"message": {"content": "RAW-WITNESS"}}]})
            if n == 1 and (marker == "Amber" or scenario == "revision_at_limit"):
                return httpx.Response(400, json={"error": {"message": "response_format unsupported"}})
            if marker == "Birch" and n == (2 if scenario == "revision_at_limit" else 1):
                content = "invalid synthetic response"
            else:
                skills = ["Python", "SQL"] if marker == "Birch" else ["Python"]
                content = json.dumps({"required_skills": [{"name": s} for s in skills]})
        elif schema == "_DraftDTO":
            drafts.append(marker)
            draft = sample_tailor_case()["responses"][0]
            if marker == "Birch":
                draft["letter"] = "Too short."
            content = json.dumps(draft)
        else:
            assert schema == "_LetterDTO" and marker == "Birch"
            content = json.dumps({"letter": "Still short."})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}],
                                         "usage": {"prompt_tokens": 8, "completion_tokens": 5}})

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("application, browser or checkpoint capability constructed")

    for name in ("ChromeJDPage", "build_resolve_service", "SQLiteOutcomeStore", "SQLiteSubmitLedger", "open_run_state"):
        monkeypatch.setattr(bootstrap, name, forbidden)
    monkeypatch.setattr(_job_search, "attach_form_stage", forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", board)
    if metered:
        monkeypatch.setenv("JOB_AGENT_NVIDIA_API_KEY", "fiction-secret")
        monkeypatch.setattr(
            bootstrap, "NvidiaLLMAdapter", partial(NvidiaLLMAdapter, async_transport=httpx.MockTransport(dispatch))
        )
    else:
        monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")  # unmetered path; nvidia (the default) needs a trace
        monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: Model())
    monkeypatch.setenv("JOB_AGENT_RUN_TITLE", "Software Engineer")
    monkeypatch.setenv("JOB_AGENT_RUN_LOCATION", "CA")
    args = ["run", "--greenhouse-board", "example", "--no-form", "--max-postings", str(limit)]
    if metered:
        args.extend(["--provider", "nvidia"])
    rc = app.main(args)
    assert rc == (1 if scenario in {"writer_error", "revision_at_limit", "extract_error"} else 0)
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    path = Path(summary["report"])
    report = json.loads(path.read_text())
    assert len(board_requests) == 1
    assert extracted == (["Amber"] if limit == 1 or scenario == "extract_error" else ["Amber", "Birch"])
    assert report["counts"]["screened"] == (1 if scenario == "extract_error" else limit)
    assert report["form_status"] == "not_run"
    assert not (root / "run-state.db").exists() and not (root / "documents").exists()
    with db.transaction(write=False) as conn:
        assert tuple(conn.execute("SELECT * FROM candidates").fetchone()) == before
        for table in ("pipeline_postings", "posting_outcomes", "submit_attempts"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
    def reconcile(run_id: str) -> None:
        rows = [row for file in (root / "traces").glob("*.jsonl") for line in file.read_text().splitlines()
                if (row := json.loads(line)).get("run_id") == run_id and row["event"] == "model.dispatch"]
        seen: dict[int, int] = {}
        assert len(rows) == len(wire)
        for row, (marker, schema) in zip(rows, wire, strict=True):
            ordinal = 1 if marker == "Amber" else 2
            seen[ordinal] = seen.get(ordinal, 0) + 1
            assert row == {"event": "model.dispatch", "provider": "nvidia", "run_id": run_id,
                           "posting_ordinal": ordinal, "attempt": seen[ordinal],
                           "node": "extract" if schema == "JobModelExtraction" else "tailor"}
        assert all(n <= 4 for n in seen.values())

    if metered:
        reconcile(path.parent.name)
    rows = report["postings"]
    # Independently join response order to the public IDs, even for zero-attempt postings.
    assert [r["key"] for r in rows] == [
        hashlib.sha256(f"greenhouse:example:{n}".encode()).hexdigest()[:12] for n in range(1, limit + 1)
    ]
    if scenario == "extract_error":
        assert [(row["status"], row["reason"]) for row in rows] == [
            ("failed", "scoring_failed"), ("skipped", "not_processed_after_error"),
            ("skipped", "not_processed_after_error")]
        assert wire == [("Amber", "JobModelExtraction")]
        assert not drafts and report["counts"]["parked"] == report["counts"]["tailored"] == 0
        return
    if scenario == "invalid_extract":
        assert rows[1]["reason"] == "extraction_invalid"
        assert not list(path.parent.rglob("extract_raw.txt"))
        assert all(b"RAW-WITNESS" not in p.read_bytes() for p in path.parent.rglob("*") if p.is_file())
        return
    if scenario == "no_authorization":
        assert not drafts and report["counts"]["eligible"] == 0
        assert {r["status"] for r in rows} == {"skipped"}
        assert not list(path.parent.glob("*/resume.pdf"))
    elif scenario in {"writer_error", "revision_at_limit"}:
        assert report["stopped"] == "error" and len(drafts) == 1
        if scenario == "revision_at_limit":
            assert "run:posting_attempt_limit" in report["error"]
            assert wire.count(("Birch", "JobModelExtraction")) == 3
            assert wire.count(("Birch", "_DraftDTO")) == 1 and ("Birch", "_LetterDTO") not in wire
            assert report["counts"]["parked"] == 0
        assert rows[0]["reason"] == "not_processed_after_error" and rows[1]["status"] == "failed"
        assert rows[2]["reason"] == "jd_not_found"
        assert report["counts"]["tailored"] == 0
        assert [r["status"] for r in rows if r["last_step"] == "tailor"] == ["failed"]
        assert not any(r["status"] == "document_ready" for r in rows)
    else:
        assert report["stopped"] == "after_tailoring"
        assert drafts == (["Amber"] if limit == 1 else ["Birch", "Amber"])  # strongest first, not API order
        ready, = [r for r in rows if r["status"] == "document_ready"]
        assert not list(path.parent.rglob("writer_raw.json"))
        assert set(ready["documents"]) == {"resume.txt", "letter.txt", "resume.pdf", "letter.pdf"}
        assert all(not name.endswith("writer_raw.json") for name in report["documents"])
        assert ready["gate"] == "passed" and ready["reason"] is None
        assert (path.parent / ready["key"] / "resume.pdf").read_bytes().startswith(b"%PDF-")
        assert report["counts"]["parked"] == (0 if limit == 1 else 1)
        if limit == 3:
            park, = [r for r in rows if r["status"] == "parked"]
            assert park["gate"] == "parked" and park["reason"] == "DOCS:letter_length"
            assert any(r["reason"] == "jd_not_found" for r in rows)
    if scenario == "metered":
        assert wire == [("Amber", "JobModelExtraction")] * 2 + [("Birch", "JobModelExtraction")] * 2 + [
            ("Birch", "_DraftDTO"), ("Birch", "_LetterDTO"), ("Amber", "_DraftDTO")]
        assert report["model_calls"] == 6  # logical invocations exclude format negotiation
        wire.clear()
        assert app.main(args) == 0
        cached_path = Path(json.loads(capsys.readouterr().out.splitlines()[-1])["report"])
        assert cached_path != path
        reconcile(cached_path.parent.name)
        assert wire == [("Birch", "_DraftDTO"), ("Birch", "_LetterDTO"), ("Amber", "_DraftDTO")]
