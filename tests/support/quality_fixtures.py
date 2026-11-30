"""Synthetic résumé-quality fixtures: golden package inputs and per-metric mutations."""

from __future__ import annotations

from datetime import datetime

from domain.candidate import Candidate, Education, Experience, Outcome, Project, Skill
from domain.job import Job
from domain.tailoring import (
    METRIC_KEYS,
    METRIC_SPEC,
    CoverLetter,
    MetricBand,
    ResumeQualityReport,
    TailoringDelta,
)

GOLDEN_KEY = "Cedar Labs | Data Analyst | 2022-01"


def golden_candidate() -> Candidate:
    """Synthetic Jordan Lee profile with two quantified outcomes and one project."""
    return Candidate(
        first_name="Jordan",
        last_name="Lee",
        email="jordan.lee@example.test",
        experience=[
            Experience(
                company="Cedar Labs",
                title="Data Analyst",
                start="2022-01",
                end="Present",
                skills=[Skill(name="SQL"), Skill(name="Excel")],
                outcomes=[
                    Outcome(
                        numeric=22, change_type="decrease", skill="SQL", evaluation_type="%", process="picking errors"
                    ),
                    Outcome(
                        numeric=15, change_type="decrease", skill="Excel", evaluation_type="%", process="stockouts"
                    ),
                ],
                key_takeaways=["Built weekly inventory reporting", "Automated reorder alerts"],
            )
        ],
        projects=[
            Project(
                name="Ops Dashboard",
                skills=[Skill(name="Python")],
                outcomes=[
                    Outcome(
                        numeric=15, change_type="decrease", skill="Python", evaluation_type="%", process="stockouts"
                    ),
                ],
                key_takeaways=["Automated reorder alerts"],
            )
        ],
        education=[Education(school="Cedar College", degree="Diploma", field_of_study="Analytics")],
        skills=[Skill(name="SQL"), Skill(name="Python"), Skill(name="Excel")],
    )


def golden_job() -> Job:
    """Synthetic analyst job requiring SQL/Python and preferring Excel."""
    return Job(
        title="Data Analyst",
        company="Cedar Labs",
        required_skills=["SQL", "Python"],
        preferred_skills=["Excel"],
    )


def golden_delta() -> TailoringDelta:
    """Delta whose eight bands all measure 1.0 against the golden candidate."""
    return TailoringDelta(
        summary="Data analyst using SQL and Python to cut picking errors by 22% and stockouts by 15%.",
        experience_bullets={
            GOLDEN_KEY: [
                "Reduced picking errors by 22% using SQL audits.",
                "Cut stockouts by 15% with Excel models.",
            ]
        },
        project_bullets={"Ops Dashboard": ["Automated reorder alerts in Python, cutting stockouts by 15%."]},
        supported_skills=["SQL", "Python", "Excel"],
    )


def golden_letter() -> CoverLetter:
    """Synthetic five-slot letter with no numeric claims."""
    return CoverLetter(
        hook="Cedar Labs needs an analyst who can turn warehouse data into decisions the operations team trusts.",
        deep_story=(
            "At Cedar Labs I built SQL audits that traced picking errors to their source and paired them with "
            "weekly reporting the floor team could act on."
        ),
        second_proof=(
            "I also maintain the Ops Dashboard in Python, which gives planners a single view of reorder risk and "
            "keeps the weekly review short."
        ),
        logistics=(
            "I am based locally, available to start on short notice, and comfortable working onsite "
            "with operations."
        ),
        close=(
            "I would welcome the chance to walk through the reporting work and learn where the team "
            "wants to go next."
        ),
    )


def resume_text(delta: TailoringDelta) -> str:
    """The exact R_text used by the report, for PDF-text fixtures."""
    bullets = [b for group in (*delta.experience_bullets.values(), *delta.project_bullets.values()) for b in group]
    return "\n".join([delta.summary, *delta.supported_skills, *bullets])


def golden_report() -> ResumeQualityReport:
    """A directly constructed all-pass report for package constructors in unrelated slices."""
    return ResumeQualityReport(
        metrics=[
            MetricBand(
                key=key,
                value=1.0,
                floor=METRIC_SPEC[key][0],
                passed=True,
                hard=METRIC_SPEC[key][2],
            )
            for key in METRIC_KEYS
        ],
        quality_score=100,
        hard_floors_passed=True,
    )


def reference_created_at() -> datetime:
    """Fixed timestamp for résumé summaries in tests."""
    return datetime(2026, 1, 2, 3, 4, 5)
