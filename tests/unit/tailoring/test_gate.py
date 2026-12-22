"""``check`` flags what the confirmed facts do not carry; the flags in ``HARD_FLAGS`` stop the posting."""

from __future__ import annotations

import io
from datetime import date
from typing import Any

import pytest
from pypdf import PdfReader

from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf
from job_automation.shared.egress import Identifiers, mask
from job_automation.tailoring.domain.documents import (
    BriefFact,
    DatedEntity,
    FactBullet,
    ProjectFact,
    ResumeParts,
    TailoringError,
    TailoringFacts,
    bullet_supported,
    check,
    cross_check,
    gate_feedback,
    ground_bullets,
    hard_flags,
    sentence_flags,
    writer_prose,
)
from tests.support.sample_data import sample_tailor_case
from tests.unit.tailoring.builders import facts, grounding

COOP = DatedEntity("Software Engineer Co-op", "Acme Corp", ("co-op",), date(2026, 5, 1), date(2026, 8, 1))
ANALYST = DatedEntity("Data Analyst", "Acme Corp", (), date(2024, 1, 1), date(2025, 1, 1))
OTHER_COOP = DatedEntity("Data Co-op", "Beta Inc", ("co-op",), date(2025, 1, 1), date(2025, 4, 1))
RUN1_GAP = (
    "While my experience is primarily in software development rather than dedicated business intelligence, "
    "I learn quickly."
)
PERSONAL: dict[str, Any] = {
    "employers": frozenset({"Acme Corp"}),
    "projects": (ProjectFact("ProjectX", "Personal tool in Python."),),
}
AT_WORK = PERSONAL | {"projects": (ProjectFact("ProjectX", "Built for Acme Corp in Python."),)}
DIPLOMA = PERSONAL | {"positions": (DatedEntity("Diploma", "Conestoga College", (), None, None),)}
TITLED = PERSONAL | {"positions": (COOP,)}
ADMITS_GAP = [
    RUN1_GAP,
    "Dear team,\n\nI am keen to join Zed. " + RUN1_GAP + " Thank you for your time.",
    "I bring energy, but I have limited experience with BI tools.",
    "I have not yet had the chance to build a warehouse, but I learn fast.",
    "Although my background is in software development, I can ramp up quickly.",
    "I have not had the opportunity to lead a migration.",
    "While my background is in support, I am eager to learn.",
]


@pytest.mark.parametrize(
    ("flag", "flagged", "text", "facts"),
    [
        *[("gap_admission", True, text, {}) for text in ADMITS_GAP],
        ("gap_admission", False, "I chose testing rather than guessing.", {}),
        *[("gap_admission", False, r["letter"], {}) for r in sample_tailor_case()["responses"] if "letter" in r],
        ("project_attribution", True, "As a developer at Acme Corp, I built ProjectX.", PERSONAL),
        ("project_attribution", False, "I built ProjectX.", PERSONAL),
        ("project_attribution", False, "I built ProjectX. I worked at Acme Corp.", PERSONAL),
        ("project_attribution", False, "At Acme Corp, I built ProjectX.", AT_WORK),
        ("project_attribution", False, "With my Diploma I built ProjectX.", DIPLOMA),
        ("project_attribution", False, "As a developer, I built ProjectX.", TITLED),
        ("project_attribution", False, "As a Developer at Lakeside, I built ProjectX.", TITLED),
        ("date_mismatch", True, "My co-op term runs until December 2026.", {"positions": (COOP,)}),
        ("date_mismatch", False, "My co-op runs through August 2026.", {"positions": (COOP,)}),
        ("date_mismatch", False, "I have been on the co-op since May 2026.", {"positions": (COOP,)}),
        ("date_mismatch", False, "My co-op ends until June 2026.", {"positions": (COOP,)}),
        ("date_mismatch", True, "My co-op started in a role since January 2026.", {"positions": (COOP,)}),
        ("date_mismatch", True, "At Acme Corp I worked until December 2026.", {"positions": (COOP,)}),
        ("date_mismatch", False, "At Acme Corp I worked until December 2026.", {"positions": (COOP, ANALYST)}),
        ("date_mismatch", False, "My co-op term runs until December 2026.", {"positions": (COOP, OTHER_COOP)}),
    ],
)
def test_letter_only_rules(flag: str, flagged: bool, text: str, facts: dict[str, Any]) -> None:
    found = grounding("Acme Corp ProjectX Python Tableau", **facts)
    assert (flag in check(text, kind="letter", grounding=found)) is flagged
    assert flag not in check(text, kind="resume", grounding=found)


@pytest.mark.parametrize(
    ("sentence", "flagged"),
    [
        ("I am eager to partner with Security, IT, and Engineering on reliable systems.", False),
        ("I would collaborate with Product and Design on every release.", False),
        ("I enjoy working with Platform Engineering and Data Science teams.", False),
        ("I built services at Harbor Tools.", False),
        ("I am eager to partner with Security. I bring rigor to every release.", False),
        ("I work closely with Engineering. My focus is quality.", False),
        ("I would partner with Trust & Safety and Customer Success on launches.", False),
        ("I built billing services at Globex for three years.", True),
        ("I partnered with Initech Security on audits.", True),
    ],
)
def test_team_names_are_not_employers_but_unknown_companies_are(sentence: str, flagged: bool) -> None:
    found = grounding("built services at harbor tools", "Example Corp")
    for kind in ("resume", "letter"):
        assert ("unsupported_employer" in check(sentence, kind=kind, grounding=found)) is flagged


@pytest.mark.parametrize(
    "text", ["Dear [NAME], hello.", "Reach me at [EMAIL].", "See [URL_1].", "Call [REDACTED_CONTACT]."]
)
def test_a_placeholder_is_a_hard_flag_and_rejects_its_sentence(text: str) -> None:
    found = grounding("Acme Corp Python")
    flags = hard_flags(check(text, kind="resume", grounding=found))
    assert flags == ("placeholder_in_output",) and gate_feedback(flags)
    assert sentence_flags(text, found)[1]
    fact = BriefFact(fact_id="f1", text="Built services at Acme Corp", position_id="P1")
    for claim in (f"Built services. {text}", "Built services for [NAME]"):  # the second adds nothing else
        assert not bullet_supported(FactBullet(fact_id="f1", text=claim), fact, True, found)


@pytest.mark.parametrize(
    ("fact", "claim", "supported"),
    [
        ("Integrated external reporting APIs with Python.", "Built reporting APIs with Python.", False),
        ("Integrated external reporting APIs with Python.", "Integrated reporting APIs using Python.", True),
        ("Integrated reporting APIs with Python.", "Integrated reporting **APIs** with Python.", True),
        ("Integrated reporting APIs with Python.", "Built reporting **APIs** with Python.", False),
        ("Maintained REST endpoints and Git based review", "I designed REST endpoints.", False),
        ("Maintained REST endpoints and Git based review", "I maintained REST endpoints.", True),
    ],
)
def test_using_or_keeping_a_thing_is_not_creating_it(fact: str, claim: str, supported: bool) -> None:
    found = grounding(fact)
    bullet = FactBullet(fact_id="F1", text=claim)
    assert bullet_supported(bullet, BriefFact(fact_id="F1", position_id="P1", text=fact), True, found) is supported
    flags = hard_flags(check(writer_prose(claim), kind="resume", grounding=found))
    assert ("ownership_mismatch" in flags) is not supported


def test_a_creation_elsewhere_backs_the_letter_but_not_a_bullet_citing_another_fact() -> None:
    fact = BriefFact(fact_id="F1", position_id="P1", text="Integrated reporting APIs with Python.")
    found = grounding(fact.text + "\nBuilt an API for the team.")
    assert "ownership_mismatch" not in check("I designed an API.", kind="letter", grounding=found)
    assert not bullet_supported(FactBullet(fact_id="F1", text="Built reporting APIs."), fact, True, found)


def test_markup_that_cannot_be_read_is_refused() -> None:
    with pytest.raises(TailoringError, match="ambiguous_markup"):
        writer_prose("Used **Python for reporting.")


def test_a_summary_cannot_add_posting_tools_or_metrics() -> None:
    found = grounding("Used Python.", terms=frozenset({"ToolX"}))
    evidence = TailoringFacts(header=(), education=(), positions=(), skills=())
    for text, bad in (("Used ToolX.", True), ("Reduced latency by 75%.", True), ("Used Python.", False)):
        _, flags = ground_bullets(ResumeParts(summary=text, positions=()), None, evidence, found)
        assert ("unsupported_summary" in hard_flags(flags)) is bad, text


@pytest.mark.parametrize(
    ("letter", "resume", "flagged"),
    [
        ("I used Tableau and Python daily.", "Skills: Python", True),
        ("Tableau", "", True),
        ("I used Python daily.", "Skills: Python, SQL", False),
    ],
)
def test_a_tool_only_the_letter_names_is_a_soft_flag(letter: str, resume: str, flagged: bool) -> None:
    flags = cross_check(letter, resume)
    assert flags == (("letter_resume_mismatch",) if flagged else ()) and not hard_flags(flags)


def _letter(words: int) -> str:
    """Four paragraphs of exactly ``words`` words, the company in the first and last."""
    base, extra = divmod(words, 4)
    paragraphs = []
    for index in range(4):
        size = base + (1 if index < extra else 0)
        head = ["Harbor"] if index in (0, 3) else []
        paragraphs.append(" ".join([*head, *["steady"] * (size - len(head) - 1), "work."]))
    return "\n\n".join(paragraphs)


@pytest.mark.parametrize(("words", "flagged"), [(59, True), (60, False), (369, False), (400, False), (401, True)])
def test_letter_length_flag_uses_the_60_to_400_range(words: int, flagged: bool) -> None:
    flags = check(_letter(words), kind="letter", grounding=grounding(company="Harbor"))
    assert ("letter_length" in flags) is flagged and "letter_shape" not in flags


def test_a_400_word_letter_still_renders_on_one_page() -> None:
    data = render_letter_pdf(_letter(400), "# Pat Doe", company="Harbor", role="Engineer", today=date(2026, 12, 18))
    assert len(PdfReader(io.BytesIO(data)).pages) == 1


def test_a_random_position_id_that_reads_as_a_phone_number_is_never_sent() -> None:
    position = facts().positions[0].model_copy(update={"position_id": "pos-ab4165550147"})
    assert mask(f"[{position.position_id}]", Identifiers())[1]  # the guard would blank part of it
    sent = facts(positions=(position,)).model_text()
    assert mask(sent, Identifiers()) == (sent, {}) and sent.startswith("Developer at Northwind Ledger (2024)\n")


def test_digits_in_an_internal_id_do_not_back_an_invented_number() -> None:
    position = facts().positions[0].model_copy(update={"position_id": "pos-3f9a12c7"})
    found = grounding(facts(positions=(position,)).full_text())
    assert "unsupported_number" in check("Built 12 services.", kind="resume", grounding=found)
