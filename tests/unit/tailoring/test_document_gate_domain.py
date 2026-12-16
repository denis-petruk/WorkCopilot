"""S1: gate types, hard split and feedback templates (AC S30-04, S30-07)."""

from __future__ import annotations

from job_automation.tailoring.domain.documents import (
    GATE_TEMPLATES,
    HARD_FLAGS,
    LETTER_WORDS,
    Grounding,
    check,
    gate_feedback,
    hard_flags,
)

SEVEN = {
    "letter_length",
    "gap_admission",
    "project_attribution",
    "date_mismatch",
    "unsupported_employer",
    "status_mismatch",
    "commute_unconfirmed",
}


def test_hard_flags_splits_ticket_set() -> None:
    got = hard_flags(("banned_phrase", "gap_admission", "date_mismatch", "gap_admission", "unsupported_tech"))
    assert got == ("date_mismatch", "gap_admission")


def test_hard_flags_soft_only_empty() -> None:
    assert hard_flags(("letter_resume_mismatch", "banned_phrase")) == ()


def test_gate_feedback_names_each_flag() -> None:
    text = gate_feedback(("project_attribution", "gap_admission", "banned_phrase"))
    lines = text.split("\n")
    assert len(lines) == 2
    assert "gap_admission" in lines[0]
    assert "project_attribution" in lines[1]


def test_gate_feedback_empty_without_hard_flag() -> None:
    assert gate_feedback(()) == ""
    assert gate_feedback(("letter_resume_mismatch",)) == ""


def test_gate_templates_cover_hard_flags() -> None:
    assert set(HARD_FLAGS) == SEVEN
    assert set(GATE_TEMPLATES) == set(HARD_FLAGS)
    for code, template in GATE_TEMPLATES.items():
        assert code in template
    assert str(LETTER_WORDS[0]) in GATE_TEMPLATES["letter_length"]
    assert str(LETTER_WORDS[1]) in GATE_TEMPLATES["letter_length"]


def test_grounding_new_fields_default_empty() -> None:
    g = Grounding(allowed="Acme Corp ProjectX Python", terms=frozenset(), exempt=(), expected=(), company="Zed")
    assert g.employers == frozenset()
    assert g.positions == ()
    assert g.projects == ()


def test_grounding_without_entities_adds_no_new_flag() -> None:  # compat
    g = Grounding(allowed="Acme Corp ProjectX Python", terms=frozenset(), exempt=(), expected=(), company="Zed")
    text = "As a developer at Acme Corp, I built ProjectX. My co-op runs until December 2026."
    assert not {"project_attribution", "date_mismatch", "gap_admission"} & set(check(text, kind="letter", grounding=g))
    explicit = Grounding(
        allowed="Acme Corp ProjectX Python",
        terms=frozenset(),
        exempt=(),
        expected=(),
        company="Zed",
        employers=frozenset(),
        positions=(),
        projects=(),
    )
    assert not {"project_attribution", "date_mismatch", "gap_admission"} & set(
        check(text, kind="letter", grounding=explicit)
    )
