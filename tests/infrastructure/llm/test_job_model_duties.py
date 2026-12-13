"""Duties: whole responsibility lines, capped (S27-03)."""

from __future__ import annotations

import asyncio

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.shared.llm_trace import CallCompleted, TraceEvent, TracePublisher
from tests.support.job_extractor_fakes import _Port, payload


def _extract(text: str) -> tuple[list[TraceEvent], tuple[str, ...], tuple[str, ...]]:
    events: list[TraceEvent] = []
    extractor = LLMJobModelExtractor(_Port(payload()), trace_publisher=TracePublisher(events.append))
    model = asyncio.run(extractor.extract(chunk_jd(text, ("Python",))))
    return events, model.duties, model.requirements


def test_duties_equal_responsibilities() -> None:  # S27-03
    duties = [f"Own reporting workstream number {n}" for n in range(5)]
    text = "Responsibilities\n" + "\n".join(f"- {d}" for d in duties) + "\nRequirements\n- 3+ years of Python\n"
    _, got, requirements = _extract(text)
    assert list(got) == [f"- {d}" for d in duties]
    assert not set(duties) & {r.removeprefix("- ") for r in requirements}


def test_duty_cap_whole_lines() -> None:  # S27-03
    duties = [f"Own reporting workstream number {n:02d}" for n in range(30)]
    text = "Responsibilities\n" + "\n".join(f"- {d}" for d in duties) + "\nRequirements\n- 3+ years of Python\n"
    events, got, _ = _extract(text)
    assert len(got) == 20 and sum(map(len, got)) <= 2000
    assert list(got) == [f"- {d}" for d in duties[:20]]
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert len(done) == 1 and done[0].metrics is not None
    assert done[0].metrics.duties_capped == 10 and done[0].metrics.duties_n == 20


def test_duty_only_skill_not_required() -> None:  # S27-03
    text = "Responsibilities\n- Build dashboards in Looker\nRequirements\n- 3+ years of Python\n"
    required = [{"name": "Python"}, {"name": "Looker"}]
    extractor = LLMJobModelExtractor(_Port(payload(required_skills=required)))
    model = asyncio.run(extractor.extract(chunk_jd(text, ("Python", "Looker"))))
    assert "Looker" not in [s.name for s in model.required_skills]
    assert "Looker" in model.preferred_skills


def test_moved_duty_skill_evidence_is_source_line() -> None:  # B1
    from job_automation.jobs.application.pipeline import model_requirements

    line = "- Build dashboards in Looker for finance"
    text = f"Responsibilities\n{line}\nRequirements\n- 3+ years of Python\n"
    required = [{"name": "Python"}, {"name": "Looker"}]
    extractor = LLMJobModelExtractor(_Port(payload(required_skills=required)))
    model = asyncio.run(extractor.extract(chunk_jd(text, ("Python", "Looker"))))
    assert "Looker" in model.preferred_skills
    quotes = {t.name: t.evidence.quote for g in model_requirements(model).professional for t in g.terms}
    assert quotes["Looker"] == line


def test_duties_and_requirements_share_no_lines() -> None:  # RF-1, D6
    text = "Responsibilities\n- Build dashboards in Looker for finance\nRequirements\n- 3+ years of Python\n"
    required = [{"name": "Python"}, {"name": "Looker"}]
    extractor = LLMJobModelExtractor(_Port(payload(required_skills=required)))
    model = asyncio.run(extractor.extract(chunk_jd(text, ("Python", "Looker"))))
    assert "Looker" in model.preferred_skills
    assert model.duties
    assert not set(model.duties) & set(model.requirements)


def test_requirements_n_counts_refined_model() -> None:  # RF-2, RF2-3
    shared = "- 3+ years of Python"
    text = (
        f"Responsibilities\n{shared}\n- Build dashboards weekly\n"
        f"Requirements\n{shared}\n- Degree in computer science\n- Portfolio of shipped work\n"
    )
    raw_requirement_lines = 3
    events, _, requirements = _extract(text)
    done = [e for e in events if isinstance(e, CallCompleted)]
    assert len(requirements) < raw_requirement_lines
    assert shared not in requirements
    assert done[0].metrics is not None and done[0].metrics.requirements_n == len(requirements)
