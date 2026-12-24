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
from job_automation.tailoring.domain.documents import (
    TailoringError,
    printed_lines,
    render_resume,
    without_contact_header,
)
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
    return build_job({"title": "Dev", "company": "Zed", "description": "Dev", "terms": ["Python"], **changes})


def _rendered(candidate: Candidate) -> str:
    evidence = select_evidence(candidate, frozenset(), TODAY)
    return render_resume(evidence, "", [() for _ in evidence.positions])


def test_contact_details_are_printed_by_code_and_never_told_to_the_writer() -> None:
    candidate = _candidate()
    evidence = select_evidence(candidate, frozenset(), TODAY)
    told = writer_facts(evidence)[0] + context_block(TODAY, credential_status(candidate, TODAY))
    info = candidate.personal_info
    private = [info.last_name, info.email, info.phone_number, *(link.url for link in candidate.links)]
    assert all(private) and not any(str(value) in told for value in private)
    printed = render_resume(evidence, "", [() for _ in evidence.positions])
    assert all(str(value) in printed.split("\n## ")[0] for value in private)


def test_a_profile_saved_with_one_account_twice_prints_it_once() -> None:
    twice = ("https://ca.linkedin.com/in/mokonkwo?trk=x", "https://linkedin.com/in/mokonkwo/")
    header = _rendered(_candidate(links=[{"type": "LinkedIn", "url": url} for url in twice])).split("\n## ")[0]
    assert header.count("linkedin.com") == 1 and "https://linkedin.com/in/mokonkwo" in header


def test_a_repository_is_printed_at_its_project_and_never_in_the_header() -> None:
    account, repository = "https://github.com/mokonkwo", "https://github.com/mokonkwo/ledger"
    links = [{"type": "GitHub", "url": repository}]
    project = {"name": "Ledger", "tech_stack": "Python", "highlights": ["Counts"], "links": links}
    for listed, shown in (([account, repository], True), ([repository], False)):
        links = [{"type": "GitHub", "url": url} for url in listed]
        candidate = _candidate(projects=[project], links=links)
        header, rest = _rendered(candidate).split("\n## ", 1)
        assert (account in header) is shown and "ledger" not in header
        assert f"**Ledger** · {repository} · Python" in rest
        assert "github.com" not in without_contact_header(_rendered(candidate))
        assert "github.com" not in writer_facts(select_evidence(candidate, frozenset(), TODAY))[0]


def test_facts_are_numbered_under_their_job() -> None:
    evidence = facts()
    text, told = writer_facts(evidence)
    assert text.startswith("[P1] Developer at Northwind Ledger (Mar 2024 – Present)\nF1: Built a retrieval assistant")
    assert [fact.position for fact in told] == [0, 0, 0, 0, 1, None, None]


def test_a_job_with_very_many_lines_is_told_by_its_first_ones() -> None:
    first, second = facts().positions
    many = tuple(f"Wrote service {word}" for word in "abcdefghijklmnopqrst")
    _, told = writer_facts(facts(positions=(first.model_copy(update={"highlights": many}), second)))
    assert [fact.text for fact in told if fact.position == 0] == list(many[:12])
    assert any(fact.position == 1 for fact in told)


def test_the_posting_is_told_from_its_extracted_lines_and_is_capped() -> None:
    lines = ["Write Python services"]
    job = _job(duties=lines, requirement_lines=[f"Requirement {n} " + "word " * 60 for n in range(30)])
    text = posting_text(job)
    assert text.startswith("Dev - Zed\nMust have: Python") and len(text) <= 2_200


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
    lines = select_evidence(candidate, content_words(asked), TODAY).skill_lines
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
    assert set(printed[:2]) == {"Linux", "Shown Widget"} and len(printed) == 30


def test_a_category_once_begun_takes_every_skill_the_work_names() -> None:
    tools = tuple(f"Lathe {n}" for n in range(32))
    job = candidates()["software"]["employment"][0]
    done = f"Python work, tested in Python, {', '.join(tools)}"
    work = [job | {"positions": [job["positions"][0] | {"highlights": [done]}]}]
    held = [skill | {"source_category": "Tools"} for skill in _held(*tools)]
    held += [skill | {"candidate_skill_id": f"l{n}", "source_category": "Languages"}
             for n, skill in enumerate(_held("SQL", "Haskell", "Python"))]  # fmt: skip
    candidate = _candidate(skills=held, employment=work, projects=[])
    lines = select_evidence(candidate, content_words(["SQL"]), TODAY).skill_lines
    assert lines[0] == "Languages: Python, SQL"
    lines = select_evidence(candidate, content_words([f"Lathe {n}" for n in range(32)]), TODAY).skill_lines
    assert lines[0].startswith("Languages: Python")  # asked skills of another kind do not push it out


def test_a_skill_is_a_name_and_is_said_once() -> None:
    names = ("Python", "python", "REST APIs", "LLM powered website generation pipeline")
    assert set(_printed_skills(names)) == {"python", "REST APIs"}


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


def test_the_page_is_filled_before_a_job_is_cut_to_one_line() -> None:
    evidence = select_evidence(_large(4, 6, 25, 2, 60), frozenset(), TODAY)
    text = render_resume(evidence, "Coordinator. " * 12, [p.highlights[:4] for p in evidence.positions])
    counts = [text.count(f"- J{n}B") for n in range(4)]
    assert counts[0] >= 3 and sum(counts) >= 8
    assert len(PdfReader(io.BytesIO(render_resume_pdf(text))).pages) == 1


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
    text, told = writer_facts(facts(positions=(first.model_copy(update={"highlights": lines}), second)))
    assert not [line for line in lines if line in text] and told[0].position == 1


def test_a_school_or_certificate_cannot_style_itself_or_open_a_section() -> None:
    text = _rendered(_candidate(
        education=[{"education_id": "e", "institution": "## Experience **Harbor**"}],
        credentials=[{"credential_id": "c", "name": "- ## Skills `First aid`"}],
    ))  # fmt: skip
    assert "\nExperience Harbor" in text and "\nSkills First aid" in text
    assert text.count("## Skills") <= 1 and text.count("## Experience") <= 1
