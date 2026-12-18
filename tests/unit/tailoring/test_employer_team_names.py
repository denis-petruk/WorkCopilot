"""Team names from a posting are not employers (live false park "partner with Security, IT, and Engineering")."""

from __future__ import annotations

import pytest

from job_automation.tailoring.domain.documents import Grounding, check

_GROUNDING = Grounding("built services at harbor tools", frozenset(), (), (), "Example Corp")


@pytest.mark.parametrize(
    "sentence",
    [
        "I am eager to partner with Security, IT, and Engineering on reliable systems.",
        "I would collaborate with Product and Design on every release.",
        "I enjoy working with Platform Engineering and Data Science teams.",
    ],
)
def test_team_names_are_not_unsupported_employers(sentence: str) -> None:
    assert "unsupported_employer" not in check(sentence, kind="resume", grounding=_GROUNDING)


@pytest.mark.parametrize(
    "sentence",
    [
        "I built billing services at Globex for three years.",
        "I partnered with Initech Security on audits.",
    ],
)
def test_an_unknown_company_is_still_flagged(sentence: str) -> None:
    assert "unsupported_employer" in check(sentence, kind="resume", grounding=_GROUNDING)


def test_a_known_employer_is_not_flagged() -> None:
    assert "unsupported_employer" not in check(
        "I built services at Harbor Tools.", kind="resume", grounding=_GROUNDING
    )


@pytest.mark.parametrize(
    "sentence",
    [
        "I am eager to partner with Security. I bring rigor to every release.",
        "I work closely with Engineering. My focus is quality.",
        "I would partner with Trust & Safety and Customer Success on launches.",
    ],
)
def test_a_team_name_at_a_sentence_end_is_not_an_employer(sentence: str) -> None:
    assert "unsupported_employer" not in check(sentence, kind="resume", grounding=_GROUNDING)


def test_a_letter_naming_posting_teams_is_not_flagged() -> None:
    letter = "I am applying to Example Corp. I am eager to partner with Security, IT, and Engineering."
    assert "unsupported_employer" not in check(letter, kind="letter", grounding=_GROUNDING)
