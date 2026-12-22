"""Bounded Greenhouse runs that stop at documents: nothing durable, no browser, every model call accounted."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from tests.entrypoints.test_run_diary import _SLUG, _rig
from tests.support.html_page import HtmlPage


def test_bounded_nvidia_rejects_disabled_trace_before_storage(tmp_path: Path) -> None:
    root = tmp_path / "untouched"
    settings = AppSettings(app_data_root=root, llm_provider="nvidia", trace_enabled=False)
    with pytest.raises(ValueError, match="attempt_trace_required"):
        bootstrap.build_pipeline_ports(
            settings, title="Developer", location="CA", greenhouse_board="example", max_postings=1
        )
    assert not root.exists()


class _Bounded:
    """``run --no-form --max-postings N`` over the diary rig's board and scripted model wire."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        limit: int = 3, **knobs: Any,
    ) -> None:
        self.limit, self.capsys, self.root = limit, capsys, tmp_path / "data"
        self.wire: list[tuple[str, str]] = []
        _rig(monkeypatch, tmp_path, HtmlPage([]), wire=self.wire, **knobs)
        monkeypatch.setattr(_job_search, "attach_form_stage", lambda *a, **k: pytest.fail("a form stage was attached"))
        self.args = ["run", "--provider", "nvidia", "--greenhouse-board", _SLUG, "--no-form",
                     "--max-postings", str(limit)]  # fmt: skip
        self.before = self._row()

    def _row(self) -> tuple[Any, ...]:
        with SQLiteDatabase(self.root / "application.db").transaction(write=False) as conn:
            for table in ("pipeline_postings", "posting_outcomes", "submit_attempts"):
                assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
            return tuple(conn.execute("SELECT * FROM candidates").fetchone())

    def extracted(self) -> list[str]:
        return list(dict.fromkeys(marker for marker, schema in self.wire if schema == "JobModelExtraction"))

    def drafts(self) -> list[str]:
        return [marker for marker, schema in self.wire if schema == "_DraftDTO"]

    def run(self, expect_code: int = 0) -> tuple[Path, dict[str, Any]]:
        """Run the command and check what holds for every bounded run; returns the report and its path."""
        assert app.main(self.args) == expect_code
        path = Path(json.loads(self.capsys.readouterr().out.splitlines()[-1])["report"])
        report = json.loads(path.read_text())
        assert report["form_status"] == "not_run" and self._row() == self.before
        assert not (self.root / "run-state.db").exists() and not (self.root / "documents").exists()
        self.reconcile(path.parent.name)
        # response order joined to the public ids, even for postings that used no attempt
        assert [row["key"] for row in report["postings"]] == [
            hashlib.sha256(f"greenhouse:{_SLUG}:{n}".encode()).hexdigest()[:12] for n in range(1, self.limit + 1)
        ]
        return path, report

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
) -> Callable[..., _Bounded]:
    return lambda **knobs: _Bounded(monkeypatch, tmp_path, capsys, **knobs)


def _assert_one_ready_document(run: _Bounded, path: Path, report: dict[str, Any]) -> None:
    rows = report["postings"]
    assert report["stopped"] == "after_tailoring" and report["counts"]["screened"] == run.limit
    assert run.drafts() == (["Amber"] if run.limit == 1 else ["Birch", "Amber"])  # strongest first, not API order
    assert run.extracted() == ["Amber", "Birch"][: run.limit]
    [ready] = [row for row in rows if row["status"] == "document_ready"]
    assert set(ready["documents"]) == {"resume.txt", "letter.txt", "resume.pdf", "letter.pdf"}
    assert not list(path.parent.rglob("writer_raw.json"))
    assert ready["gate"] == "passed" and ready["reason"] is None
    assert (path.parent / ready["key"] / "resume.pdf").read_bytes().startswith(b"%PDF-")
    assert report["counts"]["parked"] == (0 if run.limit == 1 else 1)
    if run.limit == 3:
        [park] = [row for row in rows if row["status"] == "parked"]
        assert park["gate"] == "parked" and park["reason"] == "DOCS:letter_length"
        assert any(row["reason"] == "jd_not_found" for row in rows)


def test_a_cohort_of_one_writes_its_documents(bounded: Callable[..., _Bounded]) -> None:
    run = bounded(limit=1)
    _assert_one_ready_document(run, *run.run())


def test_every_attempt_is_metered_and_the_cache_saves_the_extractions(bounded: Callable[..., _Bounded]) -> None:
    run = bounded(extract="flaky")  # a refused response format and one unusable answer, then good ones
    path, report = run.run()
    _assert_one_ready_document(run, path, report)
    writing = [("Birch", "_DraftDTO"), ("Birch", "_LetterDTO"), ("Amber", "_DraftDTO")]
    assert run.wire == [("Amber", "JobModelExtraction")] * 2 + [("Birch", "JobModelExtraction")] * 2 + writing
    assert report["model_calls"] == 6  # logical invocations exclude format negotiation
    run.wire.clear()
    assert app.main(run.args) == 0
    cached = Path(json.loads(run.capsys.readouterr().out.splitlines()[-1])["report"])
    assert cached != path and run.wire == writing
    run.reconcile(cached.parent.name)


def test_without_work_authorization_nothing_is_written(bounded: Callable[..., _Bounded]) -> None:
    run = bounded(profile={"work_authorizations": []})
    path, report = run.run()
    assert not run.drafts() and report["counts"]["eligible"] == 0
    assert {row["status"] for row in report["postings"]} == {"skipped"}
    assert not list(path.parent.glob("*/resume.pdf"))


def test_a_posting_that_reaches_its_attempt_limit_stops_the_run(bounded: Callable[..., _Bounded]) -> None:
    run = bounded(extract="at_limit")
    _, report = run.run(expect_code=1)
    rows = report["postings"]
    assert report["stopped"] == "error" and "run:posting_attempt_limit" in report["error"]
    assert run.wire.count(("Birch", "JobModelExtraction")) == 3 and run.drafts() == ["Birch"]
    assert ("Birch", "_LetterDTO") not in run.wire and report["counts"]["parked"] == report["counts"]["tailored"] == 0
    assert rows[0]["reason"] == "not_processed_after_error" and rows[1]["status"] == "failed"
    assert [row["status"] for row in rows if row["last_step"] == "tailor"] == ["failed"]


def test_an_outage_at_extraction_processes_no_other_posting(bounded: Callable[..., _Bounded]) -> None:
    run = bounded(extract="outage")
    _, report = run.run(expect_code=1)
    assert [(row["status"], row["reason"]) for row in report["postings"]] == [
        ("failed", "scoring_failed"), ("skipped", "not_processed_after_error"),
        ("skipped", "not_processed_after_error")]  # fmt: skip
    assert run.wire == [("Amber", "JobModelExtraction")] and report["counts"]["screened"] == 1


def test_an_unusable_extraction_is_reported_and_its_text_is_not_kept(bounded: Callable[..., _Bounded]) -> None:
    run = bounded(extract="invalid", fail="Birch")
    path, report = run.run()
    assert report["postings"][1]["reason"] == "extraction_invalid"
    assert not list(path.parent.rglob("extract_raw.txt"))
    assert all(b"RAW-WITNESS" not in file.read_bytes() for file in path.parent.rglob("*") if file.is_file())
