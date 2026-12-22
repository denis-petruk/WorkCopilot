"""The résumé keeps every confirmed skill, prints each project line once and whole, and its summary is a summary."""

from __future__ import annotations

import pytest

from evals.runtime import candidates
from job_automation.candidate.domain.extraction import match_text, project_tech_stacks
from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.domain.documents import (
    EvidencePosition,
    Grounding,
    ResumeParts,
    TailoringFacts,
    render_resume,
    select_evidence,
)
from job_automation.tailoring.domain.repair import assemble_letter, repair_summary

WRAPPED = """Projects
Tide Table Explainer
Python, SQLite, Flask. An agent that answers questions about tide tables from open
data, with retries.
"""
ABOUT = "An agent that answers questions about tide tables from open data, with retries and an approval step."


def _candidate(**changes: object) -> Candidate:
    return Candidate.model_validate(candidates()["software"] | changes)


def test_a_wrapped_line_gives_the_stack_and_not_the_sentence_after_it() -> None:
    assert project_tech_stacks(WRAPPED) == {match_text("Tide Table Explainer"): "Python, SQLite, Flask"}
    prose = "Projects\nTide Table Explainer\nAn agent that answers questions about tides from open data, with tools\n"
    assert project_tech_stacks(prose) == {}


def test_a_project_is_printed_once_even_when_the_stored_stack_holds_its_description() -> None:
    project = {
        "project_id": "p1", "name": "Tide Table Explainer", "description": ABOUT, "highlights": [],
        "tech_stack": "Python, SQLite, Flask. An agent that answers questions about tide tables from open",
    }  # fmt: skip
    text = render_resume(select_evidence(_candidate(projects=[project]), ()), ResumeParts(summary="", positions=()))
    block = text.split("## Projects\n")[1].split("\n\n")[0]
    assert block == f"**Tide Table Explainer** · Python, SQLite, Flask\n- {ABOUT}"


def test_every_skill_and_certification_stays_and_the_asked_ones_lead() -> None:
    credential = {"credential_id": "c1", "name": "Forklift Certificate", "date": "2024"}
    evidence = select_evidence(_candidate(credentials=[credential]), ("Linux",))
    assert set(evidence.skills) == {s.name for s in _candidate().skills} and evidence.skills[0] == "Linux"
    assert [c.name for c in evidence.certifications] == ["Forklift Certificate"]


def test_a_summary_is_never_written_as_a_letter() -> None:
    grounding = Grounding("Python developer at Northwind Ledger", frozenset(), (), (), "Harbor Labs")
    written = (
        "I am a Python developer at Northwind Ledger. My work includes Python. "
        "Python developer at Harbor Labs. You have a Python developer."
    )
    assert repair_summary(written, grounding, fallback="") == "Python developer at Northwind Ledger."


def test_a_summary_made_of_bullets_gives_way_to_the_profile_summary() -> None:
    bullets = ("Maintained 12 pipelines loading data into PostgreSQL", "Replaced a nightly export with a REST API")
    grounding = Grounding(". ".join(bullets), frozenset(), (), (), "Harbor Labs")
    joined = "Maintained 12 pipelines loading data into PostgreSQL and replaced a nightly export with a REST API."
    assert repair_summary(joined, grounding, fallback="Developer.", bullets=bullets) == "Developer."


def test_a_confirmed_skill_the_catalog_does_not_know_is_printed() -> None:
    extra = [{"candidate_skill_id": f"x{n}", "name": f"Inhouse Tool {n}"} for n in range(20)]
    profile = candidates()["software"]
    evidence = select_evidence(_candidate(skills=[*profile["skills"], *extra]), ("Python",))
    text = render_resume(evidence, ResumeParts(summary="", positions=()))
    assert all(f"Inhouse Tool {n}" in text for n in range(20)) and "Linux" in text


@pytest.mark.parametrize(
    "stitched",
    [
        "I am a Certified Cloud Operator and have moved services to Docker on AWS and cut deploy time.",
        "I designed data pipelines and moved services to Docker on AWS and cut deploy time.",
    ],
)
def test_a_fact_with_another_claim_stitched_to_it_is_reduced_to_the_fact(stitched: str) -> None:
    facts = ("Moved services to Docker on AWS and cut deploy time", "Maintained data pipelines in Python")
    position = EvidencePosition(
        position_id="p1", title="Developer", company="Northwind Ledger", dates="2024", highlights=facts
    )
    evidence = TailoringFacts(header=(), education=(), positions=(position,), skills=())
    profile = evidence.full_text() + " Certified Cloud Operator. Comfortable from design note to production."
    grounding = Grounding(profile, frozenset(), (), (), "Harbor Labs")
    text, _ = assemble_letter(stitched, grounding, evidence, title="Engineer")
    assert "I moved services to Docker on AWS and cut deploy time." in text
    assert "Certified" not in text and "designed" not in text
