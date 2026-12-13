"""JD chunking routes company-description headings to about_company and drops job-summary sections (S27-07)."""

from __future__ import annotations

from job_automation.infrastructure.llm.job_inference import chunk_jd

COMPANY = "Acme Payments builds synthetic billing tools for small clinics."
SUMMARY = "You will own the synthetic ledger service end to end."
JD = f"""Company Description
{COMPANY}
Job Summary
{SUMMARY}
Qualifications
- 5+ years of Python
- Portfolio of synthetic data projects"""


def test_company_description_to_about_company() -> None:  # S27-07
    chunks = chunk_jd(JD, ("Python",))
    assert COMPANY in chunks.about_company
    assert "Job Summary" not in chunks.requirements
    assert SUMMARY not in chunks.requirements
    assert chunks.requirements.endswith("- Portfolio of synthetic data projects")
    assert "Job Summary" not in chunks.unlabeled
    assert not chunks.unlabeled.endswith(SUMMARY)
    assert SUMMARY not in chunks.unlabeled


def test_role_summary_colon_heading_discarded() -> None:  # S27-07, D12
    text = f"Role Summary:\n{SUMMARY}\nQualifications\n- 5+ years of Python"
    chunks = chunk_jd(text, ("Python",))
    assert "Role Summary" not in chunks.unlabeled
    assert SUMMARY not in chunks.unlabeled
    assert SUMMARY not in chunks.requirements
    assert "Python" in chunks.requirements
