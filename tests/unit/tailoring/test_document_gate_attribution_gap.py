"""S2: project attribution and gap admission checks, letter-only scope (AC S30-01, S30-02; D9, D11, PD3)."""

from __future__ import annotations

import json
from pathlib import Path

from job_automation.tailoring.domain.documents import (
    DatedEntity,
    Grounding,
    ProjectFact,
    check,
)

ROOT = Path(__file__).resolve().parents[3]
RUN1_GAP = (
    "While my experience is primarily in software development rather than dedicated business intelligence, "
    "I learn quickly."
)
NEW_FLAGS = {"project_attribution", "gap_admission"}


def _g(**kw: object) -> Grounding:
    base: dict[str, object] = {
        "allowed": "Acme Corp ProjectX Python",
        "terms": frozenset(),
        "exempt": (),
        "expected": (),
        "company": "Zed",
    }
    return Grounding(**{**base, **kw})  # type: ignore[arg-type]


def _attr_grounding(project_text: str = "Personal tool in Python.") -> Grounding:
    return _g(
        employers=frozenset({"Acme Corp"}),
        projects=(ProjectFact("ProjectX", project_text),),
    )


def test_attribution_wrong_employer_flags() -> None:  # S30-01 failure
    flags = check("As a developer at Acme Corp, I built ProjectX.", kind="letter", grounding=_attr_grounding())
    assert "project_attribution" in flags


def test_attribution_project_alone_or_named_employer_clean() -> None:  # S30-01 happy
    assert "project_attribution" not in check("I built ProjectX.", kind="letter", grounding=_attr_grounding())
    named = _attr_grounding("Built for Acme Corp in Python.")
    assert "project_attribution" not in check("At Acme Corp, I built ProjectX.", kind="letter", grounding=named)
    cross = check("I built ProjectX. I worked at Acme Corp.", kind="letter", grounding=_attr_grounding())
    assert "project_attribution" not in cross


def test_attribution_education_program_no_flag() -> None:  # D9, R1-04
    g = _g(
        employers=frozenset({"Acme Corp"}),
        positions=(DatedEntity("Diploma", "Conestoga College", (), None, None),),
        projects=(ProjectFact("ProjectX", "Personal tool in Python."),),
    )
    assert "project_attribution" not in check("With my Diploma I built ProjectX.", kind="letter", grounding=g)


def test_attribution_generic_title_no_flag() -> None:  # D9
    g = _g(
        employers=frozenset({"Acme Corp"}),
        positions=(
            DatedEntity("Software Developer Co-op", "Acme Corp", ("co-op",), None, None),
        ),
        projects=(ProjectFact("ProjectX", "Personal tool in Python."),),
    )
    assert "project_attribution" not in check("As a developer, I built ProjectX.", kind="letter", grounding=g)
    assert "project_attribution" not in check(
        "As a Developer at Lakeside, I built ProjectX.", kind="letter", grounding=g
    )


def test_gap_admission_run1_sentence_flags() -> None:  # S30-02 failure
    assert "gap_admission" in check(RUN1_GAP, kind="letter", grounding=_g())
    para = "Dear team,\n\nI am keen to join Zed. " + RUN1_GAP + " Thank you for your time."
    assert "gap_admission" in check(para, kind="letter", grounding=_g())


def test_gap_admission_paraphrases_flag() -> None:  # S30-02
    limited = "I bring energy, but I have limited experience with BI tools."
    chance = "I have not yet had the chance to build a warehouse, but I learn fast."
    background = "Although my background is in software development, I can ramp up quickly."
    opportunity = "I have not had the opportunity to lead a migration."
    while_bg = "While my background is in support, I am eager to learn."
    for text in (limited, chance, background, opportunity, while_bg):
        assert "gap_admission" in check(text, kind="letter", grounding=_g()), text


def test_gap_admission_clean_letters_no_flag() -> None:  # S30-02 happy
    letters: list[str] = []
    for split in ("tuning", "held-out"):
        data = json.loads((ROOT / "benchmarks/03-tailor" / split / "cases-v1.json").read_text())
        for c in data["cases"]:
            seeded = "gap_admission" in c["expected"].get("expect_hard_flags", ())  # S9: the draft is the seeded defect
            parked = c["expected"].get("expect_gate") == "parked"
            skip = {0} if seeded else set()
            letters += [
                r["letter"]
                for i, r in enumerate(c["responses"])
                if "letter" in r and i not in skip and not (seeded and parked)
            ]
    assert letters
    for letter in letters:
        assert "gap_admission" not in check(letter, kind="letter", grounding=_g())
    assert "gap_admission" not in check("I chose testing rather than guessing.", kind="letter", grounding=_g())


def test_new_checks_skip_resume_kind() -> None:  # PD3
    g = _attr_grounding()
    text = "As a developer at Acme Corp, I built ProjectX. " + RUN1_GAP
    flags = check(text, kind="resume", grounding=g)
    assert not NEW_FLAGS & set(flags)
