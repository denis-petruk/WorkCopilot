"""Requirement lines: code-taken qualification lines and verified model lines (S27-02)."""

from __future__ import annotations

import asyncio

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.shared.llm_trace import CallCompleted, TraceEvent, TracePublisher
from tests.support.job_extractor_fakes import _Port, payload

PORTFOLIO = "Portfolio of shipped analytics dashboards"
EXCEL = "Comfortable with Excel/Tableau for reporting"
DEGREE = "Degree in CS, or two years of experience"
POSTING = f"Qualifications\n- {PORTFOLIO}\n- {EXCEL}\n- {DEGREE}\n"


def test_skill_free_lines_kept_verbatim() -> None:  # S27-02
    port = _Port(payload())
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunk_jd(POSTING, ())))
    assert list(model.requirements) == [f"- {line}" for line in (PORTFOLIO, EXCEL, DEGREE)]
    assert not any("Qualifications" in r for r in model.requirements)


def test_long_qualification_line_counted_in_trace() -> None:  # F2
    long_line = "Experience " + "with distributed data pipelines " * 20 + "in production"
    assert len(long_line) > 500
    events: list[TraceEvent] = []
    extractor = LLMJobModelExtractor(_Port(payload()), trace_publisher=TracePublisher(events.append))
    asyncio.run(extractor.extract(chunk_jd(f"Qualifications\n- {PORTFOLIO}\n- {long_line}\n", ())))
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert len(done) == 1 and done[0].metrics is not None
    assert done[0].metrics.qualification_dropped == 1


def test_unverified_model_line_dropped() -> None:  # S27-02
    real = "Strong written communication in English"
    chunks = chunk_jd(f"{real}\n", ())
    assert real in chunks.unlabeled
    lines = [real, "Invented line the posting never states"]
    events: list[TraceEvent] = []
    port = _Port(payload(requirement_lines=lines))
    extractor = LLMJobModelExtractor(port, trace_publisher=TracePublisher(events.append))
    model = asyncio.run(extractor.extract(chunks))
    assert any(real in r for r in model.requirements)
    assert not any("Invented" in r for r in model.requirements)
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert len(done) == 1 and done[0].metrics is not None
    assert done[0].metrics.unverified_dropped == 1


def test_duplicate_requirement_keeps_first_occurrence_order() -> None:  # F3
    first = "Portfolio of shipped analytics dashboards"
    second = "Comfortable with Excel/Tableau for reporting"
    text = f"Qualifications\n- {first}\n- {second}\n- {first}\n"
    model = asyncio.run(LLMJobModelExtractor(_Port(payload())).extract(chunk_jd(text, ())))
    plain = [r.removeprefix("- ") for r in model.requirements]
    assert plain == [first, second]
