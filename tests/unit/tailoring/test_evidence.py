"""What the writer is told: relevant confirmed facts, no contact details, no internal ids, no pay or benefits."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from evals.runtime import candidates
from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.domain.documents import TailoringError, render_resume
from job_automation.tailoring.domain.evidence import (
    content_words,
    context_block,
    credential_status,
    posting_text,
    select_evidence,
    writer_facts,
)
from tests.support.sample_data import build_job
from tests.unit.tailoring.builders import facts

TODAY = date(2026, 12, 23)


def _candidate(**changes: object) -> Candidate:
    return Candidate.model_validate(candidates()["software"] | changes)


def _job(**changes: Any) -> Any:
    return build_job("j1", {"title": "Dev", "company": "Zed", "description": "Dev", "terms": ["Python"], **changes})


def _rendered(candidate: Candidate) -> str:
    evidence = select_evidence(candidate, frozenset(), TODAY)
    return render_resume(evidence, "", [() for _ in evidence.positions])


def test_contact_details_and_internal_ids_are_printed_by_code_and_never_told_to_the_writer() -> None:
    candidate = _candidate()
    evidence = select_evidence(candidate, frozenset(), TODAY)
    told = writer_facts(evidence, frozenset())[0] + context_block(TODAY, credential_status(candidate, TODAY))
    info = candidate.personal_info
    private = [info.last_name, info.email, info.phone_number, *(link.url for link in candidate.links)]
    ids = [p.position_id for e in candidate.employment for p in e.positions]
    assert all(private) and not any(str(value) in told for value in (*private, *ids))
    printed = render_resume(evidence, "", [() for _ in evidence.positions])
    assert all(str(value) in printed.split("\n## ")[0] for value in private)


def test_facts_are_numbered_under_their_job_and_the_best_fit_comes_first() -> None:
    evidence = facts()
    text, told = writer_facts(evidence, frozenset())
    assert text.startswith("[P1] Developer at Northwind Ledger (Mar 2024 – Present)\nF1: Built a retrieval assistant")
    assert [fact.position for fact in told] == [0, 0, 0, 0, 1, None, None]
    job = candidates()["software"]["employment"][0]
    lines = ["Ran a book club", "Wrote Python services"]
    changed = [job | {"positions": [job["positions"][0] | {"highlights": lines}]}]
    chosen = select_evidence(_candidate(employment=changed, skills=[]), content_words(["Python"]), TODAY)
    assert chosen.positions[0].highlights == ("Wrote Python services", "Ran a book club")


def test_too_many_facts_lose_the_least_fitting_ones_but_no_job_loses_all() -> None:
    first, second = facts().positions
    long = tuple(f"Wrote {word} services " + "for the team " * 100 for word in ("Python", *"abcdefgh"))
    evidence = facts(positions=(first.model_copy(update={"highlights": long}), second))
    text, told = writer_facts(evidence, content_words(["Python"]))
    assert len(text) < 10_000 and told[0].text == long[0] and any(fact.position == 1 for fact in told)


def test_the_posting_is_told_without_pay_benefits_or_equal_opportunity_text() -> None:
    lines = ["Dental benefits and a $90,000 salary", "We are an equal opportunity employer", "Write Python services"]
    job = _job(duties=lines, requirement_lines=[f"Requirement {n} " + "word " * 40 for n in range(30)])
    text = posting_text(job, job.requirements.requirements)
    assert text.startswith("Dev - Zed, Toronto, Ontario\nMust have: Python") and "Write Python services" in text
    assert not any(word in text for word in ("Dental", "$", "equal opportunity")) and len(text) <= 2_200


def test_education_that_has_not_ended_is_told_as_expected() -> None:
    def school(end: str, status: str | None = None) -> dict[str, object]:
        return {"education_id": end, "institution": "Harbor College", "end_date": end, "end_date_status": status}

    candidate = _candidate(education=[school("2023-04"), school("2027-04"), school("2026", "expected")])
    status = credential_status(candidate, TODAY)
    assert [c.expected for c in status] == [False, True, True]
    assert "Harbor College: expected, ends 2027-04" in context_block(TODAY, status)
    assert "Harbor College (Apr 2023)" in _rendered(candidate) and "(expected 2026)" in _rendered(candidate)


@pytest.mark.parametrize(
    ("title", "kind", "printed"),
    [("Developer", "Co-op", "Developer (Co-op)"), ("Co-op Developer", "co-op", "Co-op Developer"),
     ("Developer", "Internship", "Developer (Internship)"), ("Developer", "Full-time", "Developer")],
)  # fmt: skip
def test_a_student_job_is_called_one(title: str, kind: str, printed: str) -> None:
    job = candidates()["software"]["employment"][0]
    position = job["positions"][0] | {"title": title, "employment_type": kind}
    evidence = select_evidence(_candidate(employment=[job | {"positions": [position]}], skills=[]), frozenset(), TODAY)
    assert evidence.positions[0].title == printed


def test_every_skill_is_printed_once_and_the_asked_ones_lead() -> None:
    extra = [{"candidate_skill_id": f"x{n}", "name": f"Inhouse Tool {n}"} for n in range(20)]
    skills = [*candidates()["software"]["skills"], *extra]
    evidence = select_evidence(_candidate(skills=skills), content_words(["Linux"]), TODAY)
    assert set(evidence.skills) == {s["name"] for s in skills} and evidence.skills[0] == "Linux"
    printed = "\n".join(evidence.skill_lines)
    assert all(printed.count(f"Inhouse Tool {n}") >= 1 for n in range(20)) and "Languages: Python" in printed


def test_a_project_without_highlights_shows_its_description() -> None:
    project = {"project_id": "p1", "name": "Tide Table", "description": "Answers tide questions.",
               "highlights": [], "tech_stack": "Python, SQLite"}  # fmt: skip
    text = _rendered(_candidate(projects=[project]))
    assert "## Projects\n**Tide Table** · Python, SQLite\n- Answers tide questions." in text


def test_an_unconfirmed_or_nameless_profile_is_refused() -> None:
    with pytest.raises(TailoringError, match="candidate_not_ready"):
        select_evidence(_candidate(intake_status="draft", confirmed_at=None), frozenset(), TODAY)
    with pytest.raises(TailoringError, match="name_missing"):
        select_evidence(_candidate(personal_info={}), frozenset(), TODAY)


def test_an_expected_education_without_a_date_is_told_and_printed_as_expected() -> None:
    school = {"education_id": "e", "institution": "Harbor College", "credential": "BSc", "end_date_status": "expected"}
    candidate = _candidate(education=[school | {"location": "Kingston"}])
    context = context_block(TODAY, credential_status(candidate, TODAY))
    assert "- BSc, Harbor College: expected" in context and "Kingston" not in context
    assert "BSc, Harbor College, Kingston (expected)" in _rendered(candidate)


def test_what_was_not_done_is_never_told_to_the_writer() -> None:
    first, second = facts().positions
    lines = ("Tested a pricing model but did not design it", "Moved a site without downtime", "Never missed a release")
    text, told = writer_facts(facts(positions=(first.model_copy(update={"highlights": lines}), second)), frozenset())
    assert not [line for line in lines if line in text] and told[0].position == 1


def test_a_school_or_certificate_cannot_style_itself_or_open_a_section() -> None:
    text = _rendered(_candidate(
        education=[{"education_id": "e", "institution": "## Experience **Harbor**"}],
        credentials=[{"credential_id": "c", "name": "- ## Skills `First aid`"}],
    ))  # fmt: skip
    assert "\nExperience Harbor" in text and "\nSkills First aid" in text
    assert text.count("## Skills") <= 1 and text.count("## Experience") <= 1
