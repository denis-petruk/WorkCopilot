"""model_requirements evidence lookup order: requirements first, then duties (RF-1)."""

from __future__ import annotations

from job_automation.jobs.application.pipeline import model_requirements
from job_automation.jobs.domain.models import JobModel


def _quotes(model: JobModel) -> dict[str, str]:
    return {t.name: t.evidence.quote for g in model_requirements(model).professional for t in g.terms}


def test_duty_only_skill_quote_is_verbatim_duty_line() -> None:
    duty = "- Build dashboards in Looker for finance"
    model = JobModel(requirements=("- 3+ years of Python",), duties=(duty,), preferred_skills=("Looker",))
    assert _quotes(model)["Looker"] == duty


def test_requirement_line_wins_over_duty_line() -> None:
    req = "- Experience with Looker"
    duty = "- Build dashboards in Looker for finance"
    model = JobModel(requirements=(req,), duties=(duty,), preferred_skills=("Looker",))
    assert _quotes(model)["Looker"] == req
