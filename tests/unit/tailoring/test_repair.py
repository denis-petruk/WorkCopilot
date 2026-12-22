"""Code repairs what the writer got wrong: repeats, filler, inventions, short letters and dropped bullets."""

from __future__ import annotations

import dataclasses

import pytest

from evals.runtime import candidates
from job_automation.candidate.domain.extraction import match_text, project_tech_stacks
from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.domain.documents import (
    LETTER_WORDS,
    EvidenceProject,
    FactBullet,
    Grounding,
    PositionBullets,
    ResumeParts,
    TailoringFacts,
    bullet_supported,
    check,
    ground_bullets,
    render_resume,
    select_evidence,
    tools_in,
)
from job_automation.tailoring.domain.repair import assemble_letter, repair_summary
from tests.unit.tailoring.builders import HIGHLIGHTS, brief, facts, grounding

FACTS = facts()
GROUNDING = grounding(FACTS.full_text(), "Harbor Labs", exempt=("Harbor Labs", "Engineer"))
BODY = (
    "In my current role as Developer at Northwind Ledger, I built a retrieval assistant with Python and FastAPI "
    "that 30 support staff use.\n\n"
    "At Northwind Ledger I also moved services to Docker on AWS and cut deploy time from 40 to 8 minutes.\n\n"
    "I wrote pytest suites for a billing API in Python. I also added SQL reports to PostgreSQL that the finance "
    "team uses."
)
TWO_FACTS = "\n\n".join(BODY.split("\n\n")[:2])


def _letter(text: str, found: Grounding = GROUNDING, evidence: TailoringFacts = FACTS) -> tuple[str, tuple[str, ...]]:
    return assemble_letter(text, found, evidence, title="Engineer")


def _with(evidence: TailoringFacts, **changes: object) -> Grounding:
    return dataclasses.replace(GROUNDING, allowed=evidence.full_text(), **changes)  # type: ignore[arg-type]


def test_code_writes_the_opening_and_closing_in_four_paragraphs() -> None:
    text, flags = _letter(BODY)
    paragraphs = text.split("\n\n")
    assert len(paragraphs) == 4 and not flags
    assert paragraphs[0].startswith("I am applying for the Engineer role at Harbor Labs.")
    assert "Harbor Labs" in paragraphs[-1]
    assert check(text, kind="letter", grounding=GROUNDING) == ()


def test_the_closing_varies_between_companies_but_not_between_runs() -> None:
    closings = {
        _letter(BODY, dataclasses.replace(GROUNDING, company=f"Harbor {i}"))[0]
        .rsplit("\n\n", 1)[1]
        .replace(f"Harbor {i}", "X")
        for i in range(20)
    }
    assert len(closings) > 1 and _letter(BODY) == _letter(BODY)


@pytest.mark.parametrize(
    "added",
    [
        "I also migrated services to Docker on AWS, cutting deploy time from 40 minutes to 8.",
        "My Python developer role.",
        "Proven ability to build services.",
        "These experiences have prepared me.",
        "I deliver robust AI-powered tools.",
        "I am legally authorized to work in Canada and ready to start on your team.",
        "I do not need visa sponsorship for this work.",
        "I have over nine years of experience with these services.",
        "I thrive in a fast-paced marketing environment with clear goals.",
        "That work complements the campaign needs of this role.",
        "I am skilled in Python and FastAPI for services.",
        "I am comfortable working in a hybrid office environment.",
        "I am available to discuss how Python can help you.",
    ],
)
def test_claims_legal_answers_and_restatements_never_reach_the_letter(added: str) -> None:
    text, _ = _letter(f"{BODY}\n\n{added}", dataclasses.replace(GROUNDING, posting="This role is hybrid."))
    assert added not in text
    assert added not in repair_summary(f"Built services in Python. {added}", GROUNDING, fallback="")


def test_a_repeated_letter_and_a_retold_fact_are_said_once() -> None:
    opener = "I am applying for the Engineer role at Harbor Labs."
    text, _ = _letter(f"{opener}\n\n{BODY}\n\n{opener}\n\n{BODY}")
    assert text.count(opener) == 1 and text.count("cut deploy time from 40 to 8 minutes") == 1
    joined = f"{HIGHLIGHTS[0]}, and {HIGHLIGHTS[1][0].lower()}{HIGHLIGHTS[1][1:]}."
    text, _ = _letter(f"{HIGHLIGHTS[0]}. {HIGHLIGHTS[2]}. {joined}")
    assert text.count("retrieval assistant") == 1 and text.count("oved services") == 1


def test_filler_tails_gap_admissions_and_unsupported_sentences_are_removed() -> None:
    noisy = BODY.replace("support staff use.", "support staff use, demonstrating my ability to ship services.")
    text, flags = _letter(noisy + " Although my background is small, I learn fast.")
    assert "demonstrating" not in text and "Although" not in text
    assert "support staff use." in text and not flags
    text, flags = _letter(BODY + " I ran Kubernetes clusters for 9 years.")
    assert "Kubernetes" not in text and "unsupported_number" in flags
    text, _ = _letter(BODY.replace("a billing API", "billing APIs").replace("the finance team", "finance teams"))
    assert "billing APIs" not in text and "finance teams" not in text  # a plural is a bigger claim


@pytest.mark.parametrize(
    "tail",
    [", reducing manual processing time", ", which tracks stock levels and generates reports",
     " to reduce cycle times", " to resolve queries faster"],
)  # fmt: skip
def test_an_outcome_the_facts_do_not_state_is_cut_from_letter_and_bullet(tail: str) -> None:
    text, _ = _letter(BODY.replace("support staff use.", f"support staff use{tail}."))
    assert "support staff use." in text
    bullets = (FactBullet(fact_id="F1", text=HIGHLIGHTS[0] + tail),)
    parts = ResumeParts(summary="", positions=(PositionBullets(position_id="P1", bullets=bullets),))
    grounded, _ = ground_bullets(parts, brief(HIGHLIGHTS[0]), FACTS, GROUNDING)
    assert grounded.positions[0].bullets[0].text == HIGHLIGHTS[0]


def test_a_supported_outcome_and_a_list_are_not_cut() -> None:
    supported = "I moved services to Docker on AWS, cutting deploy time from 40 to 8 minutes."
    listed = "My current work includes Python, pytest, and SQL reports."
    body = "\n\n".join(p for p in BODY.split("\n\n") if "Docker" not in p)
    text, _ = _letter(f"{body}\n\n{supported} {listed}")
    assert supported in text and listed in text


@pytest.mark.parametrize(
    ("invented", "kept"),
    [
        ("I built reporting dashboards in PostgreSQL used by the finance team.",
         "I added SQL reports to PostgreSQL used by the finance team."),
        ("I wrote pytest suites for a billing API in Python, ensuring reliable releases.",
         "I wrote pytest suites for a billing API in Python."),
        ("I built a retrieval assistant with Python and FastAPI used by thousands of staff.",
         "I built a retrieval assistant with Python and FastAPI used by 30 support staff."),
    ],
)  # fmt: skip
def test_a_soft_invention_becomes_the_confirmed_fact(invented: str, kept: str) -> None:
    others = "\n\n".join(s for s in BODY.split("\n\n") if not set(kept.split()[2:5]) <= set(s.split()))
    text, _ = _letter(f"{others}\n\n{invented}")
    assert invented not in text and kept.removeprefix("I ")[1:] in text
    assert "dashboards" not in text and "thousands" not in text and "reliable" not in text


@pytest.mark.parametrize(
    "stitched",
    [
        "I am a Certified Cloud Operator and have moved services to Docker on AWS and cut deploy time.",
        "I designed data pipelines and moved services to Docker on AWS and cut deploy time.",
    ],
)
def test_a_fact_with_another_claim_stitched_to_it_is_reduced_to_the_fact(stitched: str) -> None:
    evidence = facts(("Moved services to Docker on AWS and cut deploy time", "Maintained data pipelines in Python"))
    profile = evidence.full_text() + " Certified Cloud Operator. Comfortable from design note to production."
    text, _ = _letter(stitched, grounding(profile, "Harbor Labs"), evidence)
    assert "I moved services to Docker on AWS and cut deploy time." in text
    assert "Certified" not in text and "designed" not in text


def test_a_short_real_letter_is_completed_with_confirmed_facts_in_first_person() -> None:
    short = (
        "I built a retrieval assistant with Python and FastAPI that 30 support staff use. I moved services to Docker "
        "on AWS and cut deploy time from 40 to 8 minutes, so releases became routine work for the team."
    )
    text, _ = _letter(short)
    assert len(text.split()) >= LETTER_WORDS[0]
    assert "At Northwind Ledger, I also wrote pytest suites for a billing API in Python." in text
    assert "At Northwind Ledger, I also added SQL reports to PostgreSQL used by the finance team." in text
    text, _ = _letter("\n\n".join(f"{h}." for h in HIGHLIGHTS))
    assert "I built a retrieval assistant" in text and "I moved services" in text


@pytest.mark.parametrize(
    "written",
    ["Too short.", "I would love this job.", " ".join(["I champion bold transformation across enterprises."] * 8)],
)
def test_a_letter_the_model_did_not_really_write_is_not_filled_in(written: str) -> None:
    text, _ = _letter(written)
    assert len(text.split()) < LETTER_WORDS[0] and "Northwind" not in text


def test_a_long_letter_is_cut_at_sentence_ends() -> None:
    filler = " ".join(f"Item {word} of the daily work was mine to look after and to keep in good order for people."
                      for word in "abcdefghijklmnopqrstuvwxyz")  # fmt: skip
    text, _ = _letter(BODY + "\n\n" + filler)
    assert len(text.split()) <= LETTER_WORDS[1] and text.endswith(".")


def test_the_letter_names_what_the_posting_asks_beside_the_matching_fact() -> None:
    evidence = facts(skills=("Python", "Docker"))
    found = _with(evidence, asks=("PostgreSQL", "Docker", "Kafka"))
    text, _ = _letter(BODY, found, evidence)
    assert "You ask for Docker: at Northwind Ledger I also moved services to Docker on AWS" in text
    assert "You also ask for PostgreSQL: I also added SQL reports" in text
    assert "Kafka" not in text and "My skills also include" not in text  # asked skills are said once


def test_skills_are_only_listed_when_the_posting_asks_for_them() -> None:
    evidence = facts(HIGHLIGHTS[:2], skills=("Developer", "Git", "Linux"))
    assert "My skills also include" not in _letter(TWO_FACTS, _with(evidence), evidence)[0]
    text, _ = _letter(TWO_FACTS, _with(evidence, asks=("Linux",)), evidence)
    assert "My skills also include Linux." in text and "include Developer" not in text


def test_projects_and_skills_complete_a_letter_whose_job_facts_are_all_said() -> None:
    project = EvidenceProject(name="Shelfwise", highlights=("A stock app with automated tests",))
    evidence = facts(HIGHLIGHTS[:2], skills=("Python", "Git", "Linux"), projects=(project,))
    body = (
        "I built a retrieval assistant with Python and FastAPI that 30 support staff use every working day.\\n\\n"
        "I moved services to Docker on AWS and cut deploy time from 40 to 8 "
        "minutes, so every release now takes the team far less waiting."
    ).replace("\\n", "\n")
    text, _ = _letter(body, _with(evidence, asks=("Git", "Linux")), evidence)
    assert "My own project, Shelfwise, is a stock app with automated tests." in text
    assert "My skills also include Git and Linux." in text


def test_education_completes_a_thin_letter_and_filler_goes_one_sentence_at_a_time() -> None:
    school = ("Bachelor of Arts, Communications, Cedar Coast College (2022-05)",)
    evidence = facts(HIGHLIGHTS[:2], education=school)
    body = TWO_FACTS + " I am passionate about people. I support conversion goals."
    text, _ = _letter(body, _with(evidence), evidence)
    assert "passionate" not in text and "conversion" not in text and "Cedar Coast College" in text


def test_long_numbers_are_printed_with_separators_and_years_are_not() -> None:
    evidence = facts(("Ran email campaigns for 12000 subscribers since 2024", *HIGHLIGHTS))
    text, _ = _letter(BODY + " I ran email campaigns for 12000 subscribers since 2024.", _with(evidence), evidence)
    assert "12,000 subscribers since 2024" in text


@pytest.mark.parametrize(
    ("summary", "fallback", "bullets", "expected"),
    [
        ("I am applying for the Engineer role at Harbor Labs. I built a retrieval assistant with Python. "
         "Ran Kubernetes for 9 years.", "", (), "Built a retrieval assistant with Python."),
        ("Ran Kubernetes.", "Python developer.", (), "Python developer."),
        ("Proven ability to build reporting frameworks.", "Python developer.", (), "Python developer."),
        (f"{HIGHLIGHTS[0]}. Developer in Python.", "", HIGHLIGHTS, "Developer in Python."),
        (f"{HIGHLIGHTS[0]}.", "Python developer.", HIGHLIGHTS, "Python developer."),
        ("Built a retrieval assistant with Python and FastAPI at Northwind.", "Python developer.", HIGHLIGHTS,
         "Python developer."),
    ],
)  # fmt: skip
def test_a_summary_keeps_only_supported_sentences_that_no_bullet_says(
    summary: str, fallback: str, bullets: tuple[str, ...], expected: str
) -> None:
    assert repair_summary(summary, GROUNDING, fallback=fallback, bullets=bullets) == expected


def test_a_summary_is_never_written_as_a_letter_or_as_joined_bullets() -> None:
    found = grounding("Python developer at Northwind Ledger", "Harbor Labs")
    written = (
        "I am a Python developer at Northwind Ledger. My work includes Python. "
        "Python developer at Harbor Labs. You have a Python developer."
    )
    assert repair_summary(written, found, fallback="") == "Python developer at Northwind Ledger."
    bullets = ("Maintained 12 pipelines loading data into PostgreSQL", "Replaced a nightly export with a REST API")
    joined = "Maintained 12 pipelines loading data into PostgreSQL and replaced a nightly export with a REST API."
    found = grounding(". ".join(bullets), "Harbor Labs")
    assert repair_summary(joined, found, fallback="Developer.", bullets=bullets) == "Developer."


@pytest.mark.parametrize(
    ("rewrite", "supported"),
    [
        ("Ran k8s and JS builds, cutting failures 45 percent", True),
        ("Cut build failures by 45% across the builds", True),
        ("Led a team of engineers and owned hiring", False),
        ("Ran Kubernetes and JavaScript build dashboards, cutting failures 45%", False),
    ],
)
def test_a_rewrite_may_respell_a_fact_but_not_change_it(rewrite: str, supported: bool) -> None:
    fact = "Ran Kubernetes and JavaScript builds, cutting failures 45%"
    bullet = FactBullet(fact_id="F1", text=rewrite)
    assert bullet_supported(bullet, brief(fact).items[0], True, grounding(fact, "")) is supported


def test_go_is_a_tool_only_as_the_capitalised_language() -> None:
    assert not tools_in("Helped teams go to market") and not tools_in("Planned the Go-to-market launch")
    assert tools_in("Wrote services in Go") == {"go"}


def test_a_bad_rewrite_keeps_the_true_fact_and_unused_facts_fill_the_role() -> None:
    bullets = (FactBullet(fact_id="F1", text="Built a retrieval assistant with Kafka"),)
    parts = ResumeParts(summary="", positions=(PositionBullets(position_id="P1", bullets=bullets),))
    grounded, reasons = ground_bullets(parts, brief(HIGHLIGHTS[0]), FACTS, GROUNDING)
    assert tuple(b.text for b in grounded.positions[0].bullets) == HIGHLIGHTS
    assert reasons == ("bullet_dropped",)


def _candidate(**changes: object) -> Candidate:
    return Candidate.model_validate(candidates()["software"] | changes)


def _rendered(evidence: TailoringFacts) -> str:
    return render_resume(evidence, ResumeParts(summary="", positions=()))


def test_resume_omits_an_empty_summary_and_prints_readable_education_dates() -> None:
    text = _rendered(facts(education=("BSc, Lakeshore University (2023-04)",)))
    assert "## Summary" not in text and "Lakeshore University (Apr 2023)" in text


def test_a_project_is_printed_once_even_when_the_stored_stack_holds_its_description() -> None:
    about = "An agent that answers questions about tide tables from open data, with retries and an approval step."
    project = {
        "project_id": "p1", "name": "Tide Table Explainer", "description": about, "highlights": [],
        "tech_stack": "Python, SQLite, Flask. An agent that answers questions about tide tables from open",
    }  # fmt: skip
    text = _rendered(select_evidence(_candidate(projects=[project]), ()))
    block = text.split("## Projects\n")[1].split("\n\n")[0]
    assert block == f"**Tide Table Explainer** · Python, SQLite, Flask\n- {about}"
    wrapped = "Projects\nTide Table Explainer\nPython, SQLite, Flask. An agent for tide tables from open\ndata.\n"
    assert project_tech_stacks(wrapped) == {match_text("Tide Table Explainer"): "Python, SQLite, Flask"}
    prose = "Projects\nTide Table Explainer\nAn agent that answers questions about tides from open data, with tools\n"
    assert project_tech_stacks(prose) == {}


def test_every_skill_and_certification_stays_and_the_asked_ones_lead() -> None:
    extra = [{"candidate_skill_id": f"x{n}", "name": f"Inhouse Tool {n}"} for n in range(20)]
    skills = [*candidates()["software"]["skills"], *extra]
    credential = {"credential_id": "c1", "name": "Forklift Certificate", "date": "2024"}
    evidence = select_evidence(_candidate(skills=skills, credentials=[credential]), ("Linux",))
    assert set(evidence.skills) == {s["name"] for s in skills} and evidence.skills[0] == "Linux"
    assert [c.name for c in evidence.certifications] == ["Forklift Certificate"]
    assert all(f"Inhouse Tool {n}" in _rendered(evidence) for n in range(20))
