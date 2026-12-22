"""``load`` sends nothing until code is sure of the name, and then masks it everywhere (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.identity import owner_words, withhold_identity
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.shared.egress import Identifiers, mask
from job_automation.shared.errors import OwnerNameRequiredError

_CONTACT = "zephyrine.quillfeather@example.test\n\nExperience\nDeveloper, Example Corp\n"


def _words(text: str, owner_name: str | None = None) -> tuple[str, ...]:
    return owner_words(text, extract_and_scrub_local_pii(text), owner_name=owner_name)


def test_a_name_on_the_first_line_that_the_email_confirms_is_read_by_code() -> None:
    assert _words(f"Zephyrine Quillfeather\n{_CONTACT}") == ("Zephyrine", "Quillfeather")
    assert _words("Zephyrine Quillfeather\ngithub.com/zquillfeather\n\nExperience\nDev\n")[1] == "Quillfeather"


@pytest.mark.parametrize(
    "text",
    [
        f"{_CONTACT}",  # a header with no name
        f"Toronto\nZephyrine Quillfeather\n{_CONTACT}",  # the name on a later line
        f"Cloud Architect\nZephyrine Quillfeather\n{_CONTACT}",  # a title above the name
        f"ZEPHYRINE QUILLFEATHER\n{_CONTACT}",
        "Zéphyrine Quillfeather\n" + _CONTACT,
        "Zephyrine Quillfeather\n416-555-0147\n\nExperience\nDev\n",  # nothing confirms the first line
    ],
)
def test_an_uncertain_name_stops_with_one_code(text: str) -> None:
    with pytest.raises(OwnerNameRequiredError, match="^candidate:owner_name_required$"):
        _words(text)


def test_the_owner_name_is_accepted_only_when_the_resume_contains_it() -> None:
    text = f"Cloud Architect\nZEPHYRINE QUILLFEATHER\n{_CONTACT}"
    assert _words(text, owner_name="zephyrine  quillfeather") == ("Zephyrine", "Quillfeather")
    with pytest.raises(OwnerNameRequiredError):
        _words(text, owner_name="Zephyrine Quilfether")  # a typo would leave the real name unmasked


def test_the_name_email_and_handles_are_masked_wherever_the_body_repeats_them() -> None:
    text = (
        "Cloud Architect\nZéphyrine Quillfeather\nzq.dev42@example.test | github.com/zq-handle\n\n"
        "Experience\nDeveloper, Example Corp\nZephyrine Quillfeather - Page 1 of 2\n"
        "QUILLFEATHER | page 2\nDemo at quillfeather-tools.example.dev/app and zephyrine_q.example.io\n"
        "Write to zq.dev42 or @zq-handle. I will ship.\n"
    )
    local = extract_and_scrub_local_pii(text)
    held = withhold_identity(text, local, owner_words(text, local, owner_name="Zephyrine Quillfeather"))
    folded = held.text.casefold()
    for private in ("zephyrine", "zéphyrine", "quillfeather", "zq.dev42", "zq-handle"):
        assert private not in folded, private
    assert "I will ship." in held.text and "Page 1 of 2" not in held.text  # page footers stay here
    assert mask(held.text, held.identifiers)[1] == {}


def test_accents_and_hyphenated_parts_are_matched() -> None:
    known = Identifiers(names=("Zoe Dupre-Lane",))
    clean, _ = mask("Zoë Dupré-Lane wrote it; see dupre.example.dev", known)
    assert "Zo" not in clean and "upr" not in clean
