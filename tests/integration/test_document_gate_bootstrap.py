"""Bootstrap tailor closure: real TailoringService + fake LLM through run_pipeline, writer_raw.json (stage 30, S7)."""

from __future__ import annotations

import asyncio
import json
import stat
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from job_automation.benchmarks.tailor import build_candidate
from job_automation.entrypoints.bootstrap import _write_private, gated_tailor
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.jobs.application.pipeline import FormOutcome, PipelinePorts, run_pipeline
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.application.service import TailoringService
from tests.support.gate_fakes import (
    RAISING,
    GateLLM,
    clean_draft,
    clean_revision,
    flagged_revision,
    gap_letter_draft,
    gate_service,
    letter,
    long_letter_draft,
)
from tests.support.pipeline_fakes import _Fakes, posting
from tests.support.tailoring_fakes import _CASE, _job


def _run(tmp_path: Path, service: Any, tailored: Any = None) -> tuple[Any, list[str], list[str], Path]:
    """run_pipeline with the real bootstrap closure; the form port is backed by a recording fake open_page."""
    fakes = _Fakes([posting("good")])
    tailor = gated_tailor(service, render_resume=lambda text: b"%PDF-r", render_letter=lambda *a, **k: b"%PDF-l")
    opened: list[str] = []
    form_keys: list[str] = []
    out = tmp_path / "out"

    async def tailor_port(job: Job) -> Any:
        return await tailor(tailored or _job())

    async def form(job: Job, key: str) -> FormOutcome:
        form_keys.append(key)
        opened.append("browser")
        return FormOutcome("applied")

    def write(key: str, name: str, data: object) -> None:
        folder = out / key
        folder.mkdir(parents=True, exist_ok=True)
        _write_private(folder / name, data if isinstance(data, (str, bytes)) else json.dumps(data))

    ports: PipelinePorts = replace(fakes.ports(), tailor=tailor_port, form=form, write=write)
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    return report, form_keys, opened, out


async def _call(tailor: Any) -> Any:
    return await tailor(_job())


def test_gate_clean_draft_no_extra_call(tmp_path: Path) -> None:  # S30-04
    service, llm = gate_service(tmp_path, clean_draft())
    report, form_keys, _, _ = _run(tmp_path, service)
    assert llm.dispatched_calls == 1 and report.postings[0].gate == "passed" and form_keys


def test_gate_revision_clean_proceeds(tmp_path: Path) -> None:  # S30-04
    service, llm = gate_service(tmp_path, long_letter_draft(), clean_revision())
    report, form_keys, _, _ = _run(tmp_path, service)
    assert llm.dispatched_calls == 2 and report.postings[0].gate == "revised" and form_keys
    feedback = "\n".join(str(m.content) for m in llm.recorded_requests[1].messages if m.role == "user")
    assert "letter_length" in feedback


def test_gate_revision_still_flagged_parks(tmp_path: Path) -> None:  # S30-04
    service, llm = gate_service(tmp_path, gap_letter_draft(), flagged_revision())
    report, form_keys, opened, _ = _run(tmp_path, service)
    assert llm.dispatched_calls == 2 and report.postings[0].gate == "parked"
    assert report.form_status == "parked" and "DOCS:gap_admission" in report.form_reasons
    assert form_keys == [] and opened == []


def test_gate_revision_call_fails_parks(tmp_path: Path) -> None:  # S30-04
    service, _ = gate_service(tmp_path, gap_letter_draft(), RAISING)
    report, form_keys, opened, _ = _run(tmp_path, service)
    assert report.postings[0].gate == "parked" and "DOCS:gap_admission" in report.form_reasons
    assert form_keys == [] and opened == []


def test_gate_cache_hit_no_second_revision(tmp_path: Path) -> None:  # S30-04
    service, llm = gate_service(tmp_path, long_letter_draft(), clean_revision())
    tailor = gated_tailor(service, render_resume=lambda t: b"r", render_letter=lambda *a, **k: b"l")
    asyncio.run(_call(tailor))
    again = asyncio.run(_call(tailor))
    assert llm.dispatched_calls == 2 and again.gate_calls == 0 and again.gate == "passed"


def test_writer_raw_written_0600(tmp_path: Path) -> None:  # S30-06
    service, _ = gate_service(tmp_path, long_letter_draft(), clean_revision())
    _, _, _, out = _run(tmp_path, service)
    path = next(out.rglob("writer_raw.json"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"draft", "revision", "bullet_drops"} and data["revision"] is not None
    assert data["draft"]["letter"] == long_letter_draft()["letter"]


def test_writer_raw_absent_on_cache_hit(tmp_path: Path) -> None:  # S30-06
    service, _ = gate_service(tmp_path, clean_draft())
    tailor = gated_tailor(service, render_resume=lambda t: b"r", render_letter=lambda *a, **k: b"l")
    first = asyncio.run(_call(tailor))
    second = asyncio.run(_call(tailor))
    assert "writer_raw.json" in first.files and "writer_raw.json" not in second.files


def test_letter_resume_mismatch_soft(tmp_path: Path) -> None:  # S30-07
    draft = clean_draft()
    draft["letter"] = letter(250, "I containerised services with Docker.")
    data = json.loads(json.dumps(_CASE["candidate"]))
    data["employment"][0]["positions"][0]["highlights"].append("Containerised services with Docker")  # not in résumé
    llm = CountingLLMPort(GateLLM(draft), record_requests=True)
    candidate = build_candidate(data)
    service = TailoringService(
        port=LLMTailoringWriter(llm), repository=FileDocumentRepository(tmp_path / "data"),
        candidate=lambda: candidate, today=lambda: date(2026, 12, 12),
    )  # fmt: skip
    report, form_keys, _, _ = _run(tmp_path, service)
    assert "letter_resume_mismatch" in report.postings[0].letter_flags
    assert llm.dispatched_calls == 1 and report.postings[0].gate == "passed" and form_keys
