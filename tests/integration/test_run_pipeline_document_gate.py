"""Run loop tailor step with the document gate: park branch, pass-through, report fields (S30-04, S30-05, D4, D18)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from job_automation.jobs.application.pipeline import FormOutcome, PipelinePorts, TailoredPosting, run_pipeline
from job_automation.jobs.domain.models import Job
from tests.support.pipeline_fakes import _Fakes, posting


def _gated_ports(fakes: _Fakes, result: TailoredPosting | dict[str, str]) -> tuple[PipelinePorts, list[str], list[str]]:
    """Ports whose tailor returns ``result``; the form port records its calls, and the opener is a fake browser."""
    form_keys: list[str] = []
    opened: list[str] = []

    async def tailor(job: Job) -> TailoredPosting | dict[str, str]:
        fakes.tailored.append(job)
        return result

    async def form(job: Job, key: str) -> FormOutcome:
        form_keys.append(key)
        opened.append("browser")
        return FormOutcome("applied")

    return replace(fakes.ports(), tailor=tailor, form=form), form_keys, opened


def _parked() -> TailoredPosting:
    return TailoredPosting(
        files={"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"},
        resume_flags=(),
        letter_flags=("gap_admission",),
        gate="parked",
        hard=("gap_admission",),
        gate_calls=2,
    )


def _passed() -> TailoredPosting:
    return TailoredPosting(
        files={"resume.txt": "Synthetic résumé", "letter.txt": "Synthetic letter"},
        resume_flags=(),
        letter_flags=(),
        gate="passed",
        hard=(),
        gate_calls=0,
    )


def test_pipeline_parked_skips_form_and_record() -> None:  # S30-04
    fakes = _Fakes([posting("good")])
    ports, form_keys, opened = _gated_ports(fakes, _parked())
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert form_keys == [] and opened == []
    assert fakes.recorded == []
    assert report.form_status == "parked"


def test_pipeline_parked_reasons_docs_prefixed() -> None:  # S30-04
    fakes = _Fakes([posting("good")])
    ports, _, _ = _gated_ports(fakes, _parked())
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert report.form_reasons == ("DOCS:gap_admission",)
    assert report.postings[0].letter_flags == ("gap_admission",)
    assert report.postings[0].gate == "parked"


def test_pipeline_passed_posting_reaches_form() -> None:  # S30-04
    fakes = _Fakes([posting("good")])
    ports, form_keys, _ = _gated_ports(fakes, _passed())
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert form_keys == [report.postings[0].key]
    assert (report.stopped, report.form_status) == ("after_form", "applied")
    assert fakes.recorded[-1][1:] == ("tailored", None)
    assert report.postings[0].gate == "passed"


def test_pipeline_plain_mapping_port_unchanged() -> None:  # D4
    fakes = _Fakes([posting("good")])
    ports, form_keys, _ = _gated_ports(fakes, {"resume.txt": "r", "letter.txt": "l"})
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert form_keys == [report.postings[0].key]
    assert report.postings[0].gate is None and report.postings[0].letter_flags == ()
    written = {name for key, name in fakes.files if key == report.postings[0].key}
    assert {"resume.txt", "letter.txt"} <= written


def test_report_lists_flags_and_gate() -> None:  # S30-05
    fakes = _Fakes([posting("good")])
    ports, _, _ = _gated_ports(fakes, _parked())
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    entry = fakes.files[("", "report.json")]["postings"][0]
    assert (entry["resume_flags"], entry["letter_flags"], entry["gate"]) == ([], ["gap_admission"], "parked")
    assert report.postings[0].resume_flags == ()


def test_pipeline_model_calls_include_gate_calls() -> None:  # D18
    plain, _, _ = _gated_ports(_Fakes([posting("good")]), {"a": "b"})
    base = asyncio.run(run_pipeline(plain, max_requests=3, backoff=0.0))
    ports, _, _ = _gated_ports(_Fakes([posting("good")]), _parked())
    report = asyncio.run(run_pipeline(ports, max_requests=3, backoff=0.0))
    assert report.model_calls == base.model_calls + 2
