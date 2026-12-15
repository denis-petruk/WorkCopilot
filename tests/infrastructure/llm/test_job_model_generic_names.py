"""Generic names are dropped; industry phrases become domain requirements (S27-05)."""

from __future__ import annotations

import asyncio

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.jobs.domain.models import JobModel
from job_automation.shared.llm_trace import CallCompleted, TraceEvent, TracePublisher
from tests.support.job_extractor_fakes import _Port, payload


def _extract(text: str, names: tuple[str, ...], **overrides: object) -> tuple[JobModel, list[TraceEvent]]:
    events: list[TraceEvent] = []
    extractor = LLMJobModelExtractor(_Port(payload(**overrides)), trace_publisher=TracePublisher(events.append))
    return asyncio.run(extractor.extract(chunk_jd(text, names))), events


def test_generic_names_rejected() -> None:  # S27-05
    text = "Requirements\n- 3+ years of SQL\n- Applications Development and Programming languages\n"
    model, events = _extract(
        text,
        ("SQL",),
        required_skills=[{"name": n} for n in ("Applications Development", "Programming languages", "SQL")],
        preferred_skills=["Software Development", "SQL"],
    )
    assert [s.name for s in model.required_skills] == ["SQL"]
    assert not {"Software Development", "Applications Development"} & set(model.preferred_skills)
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert done[0].metrics is not None and done[0].metrics.generic_dropped == 3


def test_industry_phrase_becomes_domain() -> None:  # S27-05
    line = "Experience in the Financial Service industry"
    model, events = _extract(
        f"Requirements\n{line}\n- 3+ years of Python\n",
        ("Python",),
        required_skills=[{"name": "Python"}, {"name": "Financial Service industry"}],
    )
    assert [s.name for s in model.required_skills] == ["Python"]
    domain = [n for n in model.non_skill_requirements if n.kind == "domain"]
    assert [n.line for n in domain] == [line]
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert done[0].metrics is not None and done[0].metrics.domain_moved == 1  # R2-7


def test_domain_driven_design_stays_a_skill() -> None:  # R2-5
    model, _ = _extract(
        "Requirements\n- Experience with Domain-Driven Design\n",
        ("Domain-Driven Design",),
        required_skills=[{"name": "Domain-Driven Design"}],
    )
    assert [s.name for s in model.required_skills] == ["Domain-Driven Design"]


def test_bench_v7_answers_validate_without_salvage() -> None:  # R2-3: fixture exercises the intended path
    from job_automation.benchmarks import extraction_corpus as corpus
    from job_automation.infrastructure.llm.job_inference import JobModelExtraction

    for posting in corpus.build_corpus().postings[-15:]:
        for answer in posting.answers:
            JobModelExtraction.model_validate(answer)


# R2-2: 80 parity held-out postings + 7 v7 cases + 5 v8 held-out cases
def test_all_v7_cases_land_in_held_out() -> None:
    from job_automation.benchmarks import extraction_stage as stage

    jobs = [r for r in stage.run_benchmark("held-out") if r["kind"] == "job"]
    assert len(jobs) == 92
    assert sum(r["duty_lines"][1] for r in jobs) >= 3  # held-out has duty gold, so duty_recall cannot be vacuous
    assert sum(r["alternatives"][1] for r in jobs) >= 3
