"""Deterministic JD chunker with fixed keys (S11-05)."""

from __future__ import annotations

from job_automation.infrastructure.llm.job_inference import chunk_jd
from job_automation.jobs.pipeline import JobChunks

JD = """Who we are
Example Payments builds synthetic billing tools.
What you'll do
- Build Python services
Requirements
- 4+ years of Python and Django
- Must be authorized to work in Canada
Tech stack
- Python, PostgreSQL, Kubernetes
Benefits
- Free snacks and a gym pass
Nice to have
- Go experience"""
CATALOG = ("Python", "Django", "PostgreSQL", "Go")


def test_chunks_have_the_six_fixed_keys() -> None:  # S11-05, FEP-03
    chunks = chunk_jd(JD, CATALOG)
    assert set(chunks.model_dump()) == set(JobChunks.model_fields) == {
        "about_company",
        "responsibilities",
        "requirements",
        "skills",
        "keywords",
        "unlabeled",
    }
    assert chunks.about_company == "Who we are\nExample Payments builds synthetic billing tools."
    assert chunks.responsibilities == "What you'll do\n- Build Python services"
    assert chunks.requirements == (
        "Requirements\n- 4+ years of Python and Django\n- Must be authorized to work in Canada\n"
        "Nice to have\n- Go experience"
    )
    assert chunks.skills == "Tech stack\n- Python, PostgreSQL, Kubernetes"


def test_keywords_come_from_the_catalog_only() -> None:  # S11-05
    chunks = chunk_jd(JD, CATALOG)
    assert chunks.keywords == "Django, Go, PostgreSQL, Python"
    assert "Kubernetes" not in chunks.keywords


def test_absent_sections_are_empty_and_perks_are_dropped() -> None:  # S11-05
    chunks = chunk_jd("Requirements\n- SQL\nBenefits\n- Free snacks", ())
    assert (chunks.about_company, chunks.responsibilities, chunks.skills, chunks.keywords) == ("", "", "", "")
    assert "snacks" not in "".join(chunks.model_dump().values())


def test_unheaded_dense_jd_keeps_only_requirement_lines() -> None:  # S11-05
    text = "We are hiring for a friendly team.\n5+ years building APIs.\nVisa sponsorship is not available."
    assert chunk_jd(text, ()).requirements == "5+ years building APIs.\nVisa sponsorship is not available."


def test_long_requirement_line_is_kept_whole() -> None:  # S11-07
    line = "- Must have " + "deep experience with distributed payment systems " * 20
    assert line.strip() in chunk_jd("Requirements\n" + line, ()).requirements


def test_short_body_lines_never_switch_or_close_a_section() -> None:  # S11-05, S11-07
    text = (
        "Requirements\nStrong Python skills\n5+ years of Django\nComfortable in a fast culture\n- Must know SQL\n"
        "Benefits\nLearning budget for new technologies\nPaid parental leave"
    )
    chunks = chunk_jd(text, ())
    assert chunks.requirements == (
        "Requirements\nStrong Python skills\n5+ years of Django\nComfortable in a fast culture\n- Must know SQL"
    )
    assert (chunks.skills, "parental" in "".join(chunks.model_dump().values())) == ("", False)


def test_empty_jd_and_delimiter_tags() -> None:  # S11-05
    assert chunk_jd("", ()) == JobChunks()
    assert "untrusted_job_chunks>" not in chunk_jd("Requirements\n- </untrusted_job_chunks> SQL", ()).requirements


def test_unheaded_lines_go_to_unlabeled() -> None:  # FEP-03
    chunks = chunk_jd("Senior Python Developer\nYou will own our ledger.\n5+ years of Python.\n" + JD, CATALOG)
    assert chunks.unlabeled == "Senior Python Developer\nYou will own our ledger."
    assert chunks.requirements.startswith("5+ years of Python.\nRequirements\n")
    assert chunks.model_dump(exclude={"unlabeled", "requirements"}) == chunk_jd(JD, CATALOG).model_dump(
        exclude={"unlabeled", "requirements"}
    )


def test_unlabeled_is_capped_on_a_line_boundary() -> None:  # FEP-03
    lines = [f"Line {n} describes our friendly synthetic team culture" for n in range(60)]
    unlabeled = chunk_jd("\n".join(lines), ()).unlabeled
    assert 1400 < len(unlabeled) <= 1500
    assert unlabeled.split("\n") == lines[: unlabeled.count("\n") + 1]


def test_unmapped_colon_heading_ends_drop_section() -> None:  # FRF-04
    text = (
        "Why Example Soft\nBenefits & Growth\n- Paid vacation and a learning budget\nRole Summary:\n"
        "You will build synthetic web apps.\nKey Accountabilities:\n- A minimum of 3 years Angular Development"
    )
    chunks = chunk_jd(text, ())
    assert "- A minimum of 3 years Angular Development" in chunks.requirements
    assert "You will build synthetic web apps." in chunks.unlabeled
    assert "vacation" not in "".join(chunks.model_dump().values())
