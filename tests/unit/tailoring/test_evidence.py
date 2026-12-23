"""What the writer is told: relevant confirmed facts, no contact details, no internal ids, no pay or benefits."""

from __future__ import annotations

import io
from datetime import date
from typing import Any

import pytest
from pypdf import PdfReader

from evals.runtime import candidates
from job_automation.candidate.domain.models import Candidate
from job_automation.infrastructure.documents.pdf_writer import render_resume_pdf
from job_automation.tailoring.domain.documents import TailoringError, printed_lines, render_resume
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


def test_a_profile_link_is_printed_without_the_repositories_under_it() -> None:
    urls = ("https://github.com/zed", "https://github.com/zed/", "https://github.com/zed/tide-clock",
            "https://github.com/zedekiah", "https://zed.example/work")  # fmt: skip
    links = [{"link_id": f"l{n}", "type": "GitHub", "url": url} for n, url in enumerate(urls)]
    evidence = select_evidence(_candidate(links=links), frozenset(), TODAY)
    assert evidence.contact is not None and evidence.contact.links == (urls[0], urls[3], urls[4])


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


def _held(*names: str) -> list[dict[str, str]]:
    return [{"candidate_skill_id": f"s{n}", "name": name} for n, name in enumerate(names)]


def _printed_skills(names: tuple[str, ...], *asked: str, **changes: object) -> list[str]:
    candidate = _candidate(skills=_held(*names), **changes)
    lines = select_evidence(candidate, content_words(asked), TODAY, asked).skill_lines
    assert len(lines) <= 5 and sum(map(printed_lines, lines)) <= 5
    return [name for line in lines for name in line.partition(": ")[2].split(", ")]


def test_a_short_profile_prints_every_skill() -> None:
    names = ("First aid", "Git", "Python", "SQL", "Welding")
    assert sorted(_printed_skills(names, "Git")) == sorted(names)


def test_a_long_profile_prints_what_is_asked_then_what_its_work_shows() -> None:
    names = (*(f"Lathe {n}" for n in range(180)), "Shown Widget", "Linux")
    job = candidates()["software"]["employment"][0]
    work = [job | {"positions": [job["positions"][0] | {"highlights": ["Ran the Shown Widget for 3 teams"]}]}]
    printed = _printed_skills(names, "Linux", employment=work, projects=[])
    assert printed[:2] == ["Linux", "Shown Widget"] and len(printed) == 30


def test_a_skill_is_a_name_and_is_said_once() -> None:
    names = (
        "Python", "Python integration", "Python microservices", "python", "REST", "REST APIs", "Azure",
        "Microsoft Azure", "Azure OpenAI", "LLM-powered website generation pipeline", "Google Cloud Vertex AI",
        "structured extraction and exception handling", "Infection prevention and control",
    )  # fmt: skip
    kept = {"python", "REST", "Azure", "Azure OpenAI", "Google Cloud Vertex AI"}
    assert set(_printed_skills(names)) == kept
    assert set(_printed_skills(names, "infection prevention and control")) == {*kept, names[-1]}


def _large(jobs: int, bullets: int, words: int, projects: int, names: int) -> Candidate:
    """An invented profile of any size."""
    text = "Kept the harbour ledger current for the night crew and checked each entry against the paper record "
    line = (text * 9)[: words * 6]
    work = [
        {"employment_id": f"e{n}", "company": f"Harbour Company {n}", "positions": [{
            "position_id": f"p{n}", "title": f"Senior Ledger Coordinator {n}", "start_date": f"{2024 - n}-01",
            "end_date": f"{2025 - n}-01", "is_current": False,
            "highlights": [f"J{n}B{b} {line}" for b in range(bullets)],
        }]}
        for n in range(jobs)
    ]  # fmt: skip
    own = [{"project_id": f"r{n}", "name": f"Project {n}", "highlights": [line] * 5} for n in range(projects)]
    school = {"education_id": "ed", "institution": "Harbor College", "credential": "BSc", "end_date": "2015"}
    return _candidate(
        employment=work, projects=own, skills=_held(*(f"Inhouse Tool {n}" for n in range(names))),
        professional_summary="Coordinator.", education=[school | {"coursework": [f"Course {n}" for n in range(30)]}],
    )  # fmt: skip


@pytest.mark.parametrize(
    "size",
    [(1, 1, 6, 0, 5), (2, 4, 20, 1, 20), (3, 13, 45, 4, 200), (8, 8, 30, 6, 200), (8, 8, 75, 6, 200)],
)
def test_any_profile_becomes_one_page_with_most_lines_for_the_newest_job(size: tuple[int, ...]) -> None:
    evidence = select_evidence(_large(*size), frozenset(), TODAY)
    summary = "Coordinator with ten years of work. " * 8
    text = render_resume(evidence, summary, [p.highlights[:4] for p in evidence.positions])
    assert len(PdfReader(io.BytesIO(render_resume_pdf(text))).pages) == 1
    counts = [text.count(f"- J{n}B") for n in range(min(size[0], 4))]
    assert counts == sorted(counts, reverse=True) and min(counts) >= 1
    assert "BSc, Harbor College (2015)" in text


def test_a_project_without_highlights_shows_its_description() -> None:
    project = {"project_id": "p1", "name": "Tide Table", "description": "Answers tide questions.",
               "highlights": [], "tech_stack": "Python, SQLite"}  # fmt: skip
    text = _rendered(_candidate(projects=[project]))
    assert "## Projects\n**Tide Table** · Python, SQLite\n- Answers tide questions." in text


def test_a_degree_its_programme_already_names_is_printed_once() -> None:
    school = {"education_id": "e", "institution": "Harbor College", "credential": "Diploma"}
    assert "\nDiploma, Welding, Harbor College" in _rendered(_candidate(education=[school | {"program": "Welding"}]))
    assert "\nDiploma in Welding, Harbor College" in _rendered(
        _candidate(education=[school | {"program": "Diploma in Welding"}])
    )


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
