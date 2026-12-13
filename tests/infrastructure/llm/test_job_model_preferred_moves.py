"""Preferred blocks move required skills to preferred (S27-04)."""

from __future__ import annotations

import asyncio

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.jobs.domain.models import JobModel
from job_automation.shared.llm_trace import CallCompleted, TraceEvent, TracePublisher
from tests.support.job_extractor_fakes import _Port, payload

_TEXT = (
    "We analyse payments data for synthetic clients.\n"
    "- 3+ years of Python\n"
    "\n"
    "Bonus points if you have:\n"
    "- Azure and Google Cloud platforms\n"
    "- dbt for analytics modeling\n"
)
_BLOCK = ["- Azure and Google Cloud platforms", "- dbt for analytics modeling"]


def _extract(preferred_lines: list[str]) -> JobModel:
    required = [{"name": n} for n in ("Python", "Azure", "dbt")]
    port = _Port(payload(required_skills=required, preferred_lines=preferred_lines))
    return asyncio.run(LLMJobModelExtractor(port).extract(chunk_jd(_TEXT, ("Python", "Azure", "dbt"))))


def test_unlabeled_extras_block_preferred() -> None:  # S27-04
    model = _extract(_BLOCK)
    assert {"Azure", "dbt"} <= set(model.preferred_skills)
    assert [s.name for s in model.required_skills] == ["Python"]


def test_cue_block_moves_even_if_model_misses() -> None:  # S27-04
    model = _extract([])
    assert {"Azure", "dbt"} <= set(model.preferred_skills)
    assert [s.name for s in model.required_skills] == ["Python"]


def test_inline_cue_bullet_does_not_demote_later_required() -> None:  # R2-1
    text = (
        "Requirements\n"
        "- Experience with Power BI is an asset\n"
        "- 3+ years of SQL\n"
        "- Python and Airflow experience\n"
    )
    names = ("Power BI", "SQL", "Python", "Airflow")
    port = _Port(payload(required_skills=[{"name": n} for n in names]))
    model = asyncio.run(LLMJobModelExtractor(port).extract(chunk_jd(text, names)))
    assert {"SQL", "Python", "Airflow"} <= {s.name for s in model.required_skills}


_CUELESS = (
    "We analyse payments data for synthetic clients.\n"
    "- 3+ years of Python\n"
    "\n"
    "Would be great:\n"
    "- Azure and Google Cloud platforms\n"
    "- dbt for analytics modeling\n"
)


def test_cueless_block_moves_only_via_model_lines() -> None:  # R2-4
    required = [{"name": n} for n in ("Python", "Azure", "dbt")]
    names = ("Python", "Azure", "dbt")

    def run(lines: list[str]) -> JobModel:
        port = _Port(payload(required_skills=required, preferred_lines=lines))
        return asyncio.run(LLMJobModelExtractor(port).extract(chunk_jd(_CUELESS, names)))

    moved = run(_BLOCK)
    assert {"Azure", "dbt"} <= set(moved.preferred_skills)
    assert [s.name for s in moved.required_skills] == ["Python"]
    kept = run([])
    assert {"Azure", "dbt"} <= {s.name for s in kept.required_skills}


def test_preferred_moved_count_traced() -> None:  # R2-7
    events: list[TraceEvent] = []
    required = [{"name": n} for n in ("Python", "Azure", "dbt")]
    port = _Port(payload(required_skills=required, preferred_lines=_BLOCK))
    extractor = LLMJobModelExtractor(port, trace_publisher=TracePublisher(events.append))
    asyncio.run(extractor.extract(chunk_jd(_TEXT, ("Python", "Azure", "dbt"))))
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert done[0].metrics is not None and done[0].metrics.preferred_moved == 2
