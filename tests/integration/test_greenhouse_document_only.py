"""Offline CLI-to-PDF boundary: public board, generated profile, scripted model responses."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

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


_ROWS = [(1, "Amber", "Python"), (1, "Amber", "Python"), (2, "Birch", "Python and SQL"), (3, "Cedar", "Python"),
         (4, "Violet", "Python")]
_METERED = {"metered", "revision_at_limit", "extract_error", "invalid_extract"}


def _draft(marker: str) -> dict[str, Any]:
    draft: dict[str, Any] = sample_tailor_case()["responses"][0]
    if marker == "Birch":
        draft["letter"] = "Too short."
    return draft


def _skills(marker: str) -> list[str]:
    return ["Python", "SQL"] if marker == "Birch" else ["Python"]


class _Bounded:
    """A bounded CLI run over a fake public board; the model is scripted at the wire (metered) or at the port."""

    def __init__(self, limit: int, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                 capsys: pytest.CaptureFixture[str]) -> None:
        self.limit, self.scenario, self.capsys = limit, scenario, capsys
        self.metered = scenario in _METERED
        self.root = tmp_path / "fiction"
        self.board_requests: list[str] = []
        self.extracted: list[str] = []
        self.drafts: list[str] = []
        # Independent wire log uses only the fixture marker and request schema, not production trace metadata.
        self.wire: list[tuple[str, str]] = []
        self.db = self._seed(monkeypatch)
        self._isolate(monkeypatch)
        self.args = ["run", "--greenhouse-board", "example", "--no-form", "--max-postings", str(limit)]
        if self.metered:
            self.args.extend(["--provider", "nvidia"])

    def _seed(self, monkeypatch: pytest.MonkeyPatch) -> SQLiteDatabase:
        monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(self.root))
        monkeypatch.setenv("JOB_AGENT_TRACE", "1" if self.metered else "0")
        db = SQLiteDatabase(self.root / "application.db")
        db.apply_migrations()
        seed_candidate(db, {"work_authorizations": []} if self.scenario == "no_authorization" else None)
        SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()
        with db.transaction(write=False) as conn:
            self.candidate_before = tuple(conn.execute("SELECT * FROM candidates").fetchone())
        return db

    def _isolate(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def forbidden(*args: object, **kwargs: object) -> None:
            pytest.fail("application, browser or checkpoint capability constructed")

        for name in ("ChromeJDPage", "build_resolve_service", "SQLiteOutcomeStore", "open_run_state"):
            monkeypatch.setattr(bootstrap, name, forbidden)
        monkeypatch.setattr(_job_search, "attach_form_stage", forbidden)

        async def board(client: object, request: httpx.Request) -> httpx.Response:
            return self._board(request)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", board)
        if self.metered:
            monkeypatch.setenv("JOB_AGENT_NVIDIA_API_KEY", "fiction-secret")
            transport = httpx.MockTransport(self._dispatch)
            monkeypatch.setattr(bootstrap, "NvidiaLLMAdapter", partial(NvidiaLLMAdapter, async_transport=transport))
        else:
            monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")  # unmetered; nvidia (the default) needs a trace
            monkeypatch.setattr(bootstrap, "_llm_adapter", lambda *_: self)
        monkeypatch.setenv("JOB_AGENT_RUN_TITLE", "Software Engineer")
        monkeypatch.setenv("JOB_AGENT_RUN_LOCATION", "CA")

    def _board(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "https://boards-api.greenhouse.io/v1/boards/example/jobs"
        self.board_requests.append(str(request.url))
        rows = [
            {"id": i, "title": "Software Engineer " + marker, "company_name": "Example Corp",
             "location": {"name": "Remote - Canada"},
             "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{i}",
             "content": f"Required: {skills}. Team: {marker}." if marker != "Cedar" else None}
            for i, marker, skills in _ROWS
        ]
        return httpx.Response(200, json={"jobs": rows})

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        content = request.messages[-1].content
        marker = next(word for word in ("Amber", "Birch", "Cedar", "Violet") if word in content)
        if request.schema_name == "JobModel":
            self.extracted.append(marker)
            answer: dict[str, Any] = {"required_skills": [{"name": s} for s in _skills(marker)]}
        elif request.schema_name == "_DraftDTO":
            self.drafts.append(marker)
            if self.scenario == "writer_error":
                raise LLMError("fictional_writer_failure")
            answer = _draft(marker)
        else:
            assert request.schema_name == "_LetterDTO" and marker == "Birch"
            answer = {"letter": "Still short."}
        return await Recorded([answer]).invoke(request, schema)

    def _dispatch(self, req: httpx.Request) -> httpx.Response:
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
        self.wire.append((marker, schema))
        if schema == "JobModelExtraction":
            return self._extraction(marker)
        if schema == "_DraftDTO":
            self.drafts.append(marker)
            return self._answer(json.dumps(_draft(marker)))
        assert schema == "_LetterDTO" and marker == "Birch"
        return self._answer(json.dumps({"letter": "Still short."}))

    def _extraction(self, marker: str) -> httpx.Response:
        """One scripted extraction attempt: transport faults and one unusable answer before the good one."""
        n = self.wire.count((marker, "JobModelExtraction"))
        if marker not in self.extracted:
            self.extracted.append(marker)
        if self.scenario == "extract_error" and marker == "Amber":
            return httpx.Response(503)
        if self.scenario == "invalid_extract" and marker == "Birch":
            return httpx.Response(200, json={"choices": [{"message": {"content": "RAW-WITNESS"}}]})
        at_limit = self.scenario == "revision_at_limit"
        if n == 1 and (marker == "Amber" or at_limit):
            return httpx.Response(400, json={"error": {"message": "response_format unsupported"}})
        if marker == "Birch" and n == (2 if at_limit else 1):
            return self._answer("invalid synthetic response")
        return self._answer(json.dumps({"required_skills": [{"name": s} for s in _skills(marker)]}))

    def _answer(self, content: str) -> httpx.Response:
        usage = {"prompt_tokens": 8, "completion_tokens": 5}
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": usage})

    def run(self, expect_code: int = 0) -> tuple[Path, dict[str, Any]]:
        """Run the command and check what holds for every bounded run; returns the report and its path."""
        assert app.main(self.args) == expect_code
        path = Path(json.loads(self.capsys.readouterr().out.splitlines()[-1])["report"])
        report = json.loads(path.read_text())
        assert len(self.board_requests) == 1
        stopped_early = self.scenario == "extract_error"
        assert self.extracted == (["Amber"] if self.limit == 1 or stopped_early else ["Amber", "Birch"])
        assert report["counts"]["screened"] == (1 if stopped_early else self.limit)
        assert report["form_status"] == "not_run"
        self._assert_nothing_durable()
        if self.metered:
            self.reconcile(path.parent.name)
        # Independently join response order to the public IDs, even for zero-attempt postings.
        assert [r["key"] for r in report["postings"]] == [
            hashlib.sha256(f"greenhouse:example:{n}".encode()).hexdigest()[:12] for n in range(1, self.limit + 1)
        ]
        return path, report

    def _assert_nothing_durable(self) -> None:
        assert not (self.root / "run-state.db").exists() and not (self.root / "documents").exists()
        with self.db.transaction(write=False) as conn:
            assert tuple(conn.execute("SELECT * FROM candidates").fetchone()) == self.candidate_before
            for table in ("pipeline_postings", "posting_outcomes", "submit_attempts"):
                assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()

    def reconcile(self, run_id: str) -> None:
        """Every dispatched model call has its own trace row, in wire order, at most four per posting."""
        rows = [row for file in (self.root / "traces").glob("*.jsonl") for line in file.read_text().splitlines()
                if (row := json.loads(line)).get("run_id") == run_id and row["event"] == "model.dispatch"]
        seen: dict[int, int] = {}
        assert len(rows) == len(self.wire)
        for row, (marker, schema) in zip(rows, self.wire, strict=True):
            ordinal = 1 if marker == "Amber" else 2
            seen[ordinal] = seen.get(ordinal, 0) + 1
            assert row == {"event": "model.dispatch", "provider": "nvidia", "run_id": run_id,
                           "posting_ordinal": ordinal, "attempt": seen[ordinal],
                           "node": "extract" if schema == "JobModelExtraction" else "tailor"}
        assert all(n <= 4 for n in seen.values())


@pytest.fixture
def bounded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Callable[[int, str], _Bounded]:
    return lambda limit, scenario: _Bounded(limit, scenario, monkeypatch, tmp_path, capsys)


def _assert_one_ready_document(run: _Bounded, path: Path, report: dict[str, Any]) -> None:
    rows = report["postings"]
    assert report["stopped"] == "after_tailoring"
    assert run.drafts == (["Amber"] if run.limit == 1 else ["Birch", "Amber"])  # strongest first, not API order
    ready, = [r for r in rows if r["status"] == "document_ready"]
    assert not list(path.parent.rglob("writer_raw.json"))
    assert set(ready["documents"]) == {"resume.txt", "letter.txt", "resume.pdf", "letter.pdf"}
    assert all(not name.endswith("writer_raw.json") for name in report["documents"])
    assert ready["gate"] == "passed" and ready["reason"] is None
    assert (path.parent / ready["key"] / "resume.pdf").read_bytes().startswith(b"%PDF-")
    assert report["counts"]["parked"] == (0 if run.limit == 1 else 1)
    if run.limit == 3:
        park, = [r for r in rows if r["status"] == "parked"]
        assert park["gate"] == "parked" and park["reason"] == "DOCS:letter_length"
        assert any(r["reason"] == "jd_not_found" for r in rows)


@pytest.mark.parametrize("limit", [1, 3])
def test_bounded_documents(limit: int, bounded: Callable[[int, str], _Bounded]) -> None:
    run = bounded(limit, "normal")
    _assert_one_ready_document(run, *run.run())


def test_bounded_documents_are_metered_and_the_cache_saves_the_extractions(
    bounded: Callable[[int, str], _Bounded]
) -> None:
    run = bounded(3, "metered")
    path, report = run.run()
    _assert_one_ready_document(run, path, report)
    writing = [("Birch", "_DraftDTO"), ("Birch", "_LetterDTO"), ("Amber", "_DraftDTO")]
    assert run.wire == [("Amber", "JobModelExtraction")] * 2 + [("Birch", "JobModelExtraction")] * 2 + writing
    assert report["model_calls"] == 6  # logical invocations exclude format negotiation
    run.wire.clear()
    assert app.main(run.args) == 0
    cached_path = Path(json.loads(run.capsys.readouterr().out.splitlines()[-1])["report"])
    assert cached_path != path
    run.reconcile(cached_path.parent.name)
    assert run.wire == writing


def test_bounded_documents_without_authorization_write_nothing(bounded: Callable[[int, str], _Bounded]) -> None:
    run = bounded(3, "no_authorization")
    path, report = run.run()
    assert not run.drafts and report["counts"]["eligible"] == 0
    assert {r["status"] for r in report["postings"]} == {"skipped"}
    assert not list(path.parent.glob("*/resume.pdf"))


@pytest.mark.parametrize("scenario", ["writer_error", "revision_at_limit"])
def test_a_failure_while_writing_stops_the_bounded_run(
    scenario: str, bounded: Callable[[int, str], _Bounded]
) -> None:
    run = bounded(3, scenario)
    _, report = run.run(expect_code=1)
    rows = report["postings"]
    assert report["stopped"] == "error" and len(run.drafts) == 1
    if scenario == "revision_at_limit":
        assert "run:posting_attempt_limit" in report["error"]
        assert run.wire.count(("Birch", "JobModelExtraction")) == 3
        assert run.wire.count(("Birch", "_DraftDTO")) == 1 and ("Birch", "_LetterDTO") not in run.wire
        assert report["counts"]["parked"] == 0
    assert rows[0]["reason"] == "not_processed_after_error" and rows[1]["status"] == "failed"
    assert rows[2]["reason"] == "jd_not_found"
    assert report["counts"]["tailored"] == 0
    assert [r["status"] for r in rows if r["last_step"] == "tailor"] == ["failed"]
    assert not any(r["status"] == "document_ready" for r in rows)


def test_an_outage_at_extraction_processes_no_other_posting(bounded: Callable[[int, str], _Bounded]) -> None:
    run = bounded(3, "extract_error")
    _, report = run.run(expect_code=1)
    assert [(row["status"], row["reason"]) for row in report["postings"]] == [
        ("failed", "scoring_failed"), ("skipped", "not_processed_after_error"),
        ("skipped", "not_processed_after_error")]
    assert run.wire == [("Amber", "JobModelExtraction")]
    assert not run.drafts and report["counts"]["parked"] == report["counts"]["tailored"] == 0


def test_an_unusable_extraction_is_reported_and_its_text_is_not_kept(
    bounded: Callable[[int, str], _Bounded]
) -> None:
    run = bounded(3, "invalid_extract")
    path, report = run.run()
    assert report["postings"][1]["reason"] == "extraction_invalid"
    assert not list(path.parent.rglob("extract_raw.txt"))
    assert all(b"RAW-WITNESS" not in p.read_bytes() for p in path.parent.rglob("*") if p.is_file())
