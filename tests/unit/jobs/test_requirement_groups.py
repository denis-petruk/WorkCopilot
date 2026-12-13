"""S1 contract: the professional-group builder lives in the domain as requirement_groups (D1)."""

from __future__ import annotations

from job_automation.jobs.application.pipeline import model_requirements
from job_automation.jobs.domain.models import JobModel
from job_automation.jobs.domain.policies import requirement_groups


def test_requirement_groups_equals_model_requirements_professional() -> None:
    model = JobModel(
        requirements=("- Experience with Looker or Power BI",),
        duties=("- Build dashboards in Looker for finance",),
        preferred_skills=("Looker", "Power BI"),
    )
    assert requirement_groups(model) == model_requirements(model).professional
