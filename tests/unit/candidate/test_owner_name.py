"""``load`` sends nothing until the owner has typed their name, and then masks it everywhere (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.identity import owner_words, withhold_identity
from job_automation.shared.egress import Identifiers, mask
from job_automation.shared.errors import OwnerNameRequiredError

_CONTACT = "zephyrine.quillfeather@example.test\n\nExperience\nDeveloper, Example Corp\n"


def test_the_owner_name_is_accepted_only_when_the_resume_contains_it() -> None:
    text = f"Cloud Architect\nZEPHYRINE QUILLFEATHER\n{_CONTACT}"
    assert owner_words(text, "zephyrine  quillfeather") == ("Zephyrine", "Quillfeather")
    with pytest.raises(OwnerNameRequiredError):
        owner_words(text, "Zephyrine Quilfether")  # a typo would leave the real name unmasked


def test_the_name_email_and_handles_are_masked_wherever_the_body_repeats_them() -> None:
    text = (
        "Cloud Architect\nZéphyrine Quillfeather\nzq.dev42@example.test | github.com/zq-handle\n\n"
        "Experience\nDeveloper, Example Corp\nZephyrine Quillfeather - Page 1 of 2\n"
        "QUILLFEATHER | page 2\nDemo at quillfeather-tools.example.dev/app and zephyrine_q.example.io\n"
        "Write to zq.dev42 or @zq-handle. I will ship.\n"
    )
    held = withhold_identity(text, owner_words(text, "Zephyrine Quillfeather"))
    folded = held.text.casefold()
    for private in ("zephyrine", "zéphyrine", "quillfeather", "zq.dev42", "zq-handle"):
        assert private not in folded, private
    assert "I will ship." in held.text and "Page 1 of 2" not in held.text  # page footers stay here
    assert mask(held.text, held.identifiers)[1] == {}


def test_accents_and_hyphenated_parts_are_matched() -> None:
    known = Identifiers(names=("Zoe Dupre-Lane",))
    clean, _ = mask("Zoë Dupré-Lane wrote it; see dupre.example.dev", known)
    assert "Zo" not in clean and "upr" not in clean
