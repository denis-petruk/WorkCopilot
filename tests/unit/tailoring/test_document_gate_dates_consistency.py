"""S3: date_mismatch and letter/resume cross_check (AC S30-03, S30-07; D5, D10)."""

from __future__ import annotations

from datetime import date

from job_automation.tailoring.domain.documents import (
    HARD_FLAGS,
    DatedEntity,
    Grounding,
    check,
    cross_check,
    hard_flags,
)

COOP = DatedEntity("Software Engineer Co-op", "Acme Corp", ("co-op",), date(2026, 5, 1), date(2026, 8, 1))


def _g(*positions: DatedEntity) -> Grounding:
    return Grounding(
        allowed="Acme Corp Python Tableau",
        terms=frozenset(),
        exempt=(),
        expected=(),
        company="Zed",
        positions=positions,
    )


def _flags(sentence: str, *positions: DatedEntity, kind: str = "letter") -> tuple[str, ...]:
    return check(sentence, kind=kind, grounding=_g(*positions))


def test_date_mismatch_coop_until_december() -> None:
    assert "date_mismatch" in _flags("My co-op term runs until December 2026.", COOP)


def test_date_within_range_clean() -> None:
    assert "date_mismatch" not in _flags("My co-op runs through August 2026.", COOP)
    assert "date_mismatch" not in _flags("I have been on the co-op since May 2026.", COOP)
    assert "date_mismatch" not in _flags("My co-op ends until June 2026.", COOP)
    assert "date_mismatch" in _flags("My co-op started in a role since January 2026.", COOP)


def test_date_mismatch_resolves_by_org() -> None:  # D10, R1-10
    sentence = "At Acme Corp I worked until December 2026."
    assert "date_mismatch" in _flags(sentence, COOP)
    second = DatedEntity("Data Analyst", "Acme Corp", (), date(2024, 1, 1), date(2025, 1, 1))
    assert "date_mismatch" not in _flags(sentence, COOP, second)


def test_date_ambiguous_entity_no_flag() -> None:
    other = DatedEntity("Data Co-op", "Beta Inc", ("co-op",), date(2025, 1, 1), date(2025, 4, 1))
    assert "date_mismatch" not in _flags("My co-op term runs until December 2026.", COOP, other)


def test_date_mismatch_letter_only() -> None:
    assert "date_mismatch" not in _flags("My co-op term runs until December 2026.", COOP, kind="resume")


def test_cross_check_tech_missing_from_resume() -> None:
    assert cross_check("I used Tableau and Python daily.", "Skills: Python") == ("letter_resume_mismatch",)


def test_cross_check_all_terms_present_clean() -> None:
    assert cross_check("I used Python daily.", "Skills: Python, SQL") == ()


def test_letter_resume_mismatch_not_hard() -> None:
    assert "letter_resume_mismatch" not in HARD_FLAGS
    assert hard_flags(("letter_resume_mismatch", "gap_admission")) == ("gap_admission",)
    assert cross_check("Tableau", "") == ("letter_resume_mismatch",)
