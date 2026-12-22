"""A placeholder in model output never reaches a document: the existing gate rejects it."""

from __future__ import annotations

from job_automation.tailoring.domain.documents import (
    BriefFact,
    FactBullet,
    Grounding,
    bullet_supported,
    check,
    drop_unsupported,
    gate_feedback,
    hard_flags,
)

_GROUNDING = Grounding(allowed="Acme Corp Python", terms=frozenset(), exempt=(), expected=(), company="Zed")


def test_a_placeholder_is_a_hard_flag_and_its_sentence_is_dropped() -> None:
    for text in ("Dear [NAME], hello.", "Reach me at [EMAIL].", "See [URL_1].", "Call [REDACTED_CONTACT]."):
        flags = hard_flags(check(text, kind="resume", grounding=_GROUNDING))
        assert flags == ("placeholder_in_output",) and gate_feedback(flags)
    kept, flags = drop_unsupported("I built services. Write to [EMAIL]. I use Python.", _GROUNDING)
    assert kept == "I built services. I use Python." and flags == ("placeholder_in_output",)


def test_a_bullet_with_a_placeholder_is_not_supported() -> None:
    fact = BriefFact(fact_id="f1", text="Built services at Acme Corp", position_id="P1")
    bullet = FactBullet(fact_id="f1", text="Built services for [NAME]")
    assert not bullet_supported(bullet, fact, True, _GROUNDING)
