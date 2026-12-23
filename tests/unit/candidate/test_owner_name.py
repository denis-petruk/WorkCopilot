"""``load`` sends nothing until code is sure of the name, and then masks it everywhere (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.contacts import read_contacts
from job_automation.candidate.domain.identity import owner_words, withhold_identity
from job_automation.shared.egress import Identifiers, mask
from job_automation.shared.errors import OwnerNameRequiredError

_CONTACT = "zephyrine.quillfeather@example.test\n\nExperience\nDeveloper, Example Corp\n"


def _words(text: str, owner_name: str | None = None) -> tuple[str, ...]:
    return owner_words(text, owner_name=owner_name)


@pytest.mark.parametrize(
    ("header", "name"),
    [
        ("Zephyrine Quillfeather\nzephyrine.quillfeather@example.test", ("Zephyrine", "Quillfeather")),
        ("Zephyrine Quillfeather\ngithub.com/zquillfeather", ("Zephyrine", "Quillfeather")),
        ("ZEPHYRINE QUILLFEATHER\nzq@example.test | github.com/zephyrine", ("Zephyrine", "Quillfeather")),
        ("Zéphyrine Quillféather\nzquillfeather@example.test", ("Zéphyrine", "Quillféather")),
        ("Zephyrine Quillfeather Marchbank\nz.marchbank@example.test", ("Zephyrine", "Quillfeather", "Marchbank")),
        ("Cloud Architect\nZephyrine Quillfeather\nzquillfeather@example.test", ("Zephyrine", "Quillfeather")),
        ("Page 1 | Résumé\nRésumé - Zephyrine Quillfeather\nzephyrine@example.test", ("Zephyrine", "Quillfeather")),
        ("Zephyrine Quillfeather, PMP | Toronto\nzquillfeather@example.test", ("Zephyrine", "Quillfeather")),
    ],
)
def test_a_name_that_an_account_confirms_is_read_by_code(header: str, name: tuple[str, ...]) -> None:
    text = f"{header}\n\nExperience\nDeveloper, Example Corp\n"
    assert _words(text) == name
    found = read_contacts(text)
    info = found.info
    assert found.name_certain and tuple(filter(None, (info.first_name, info.middle_name, info.last_name))) == name


@pytest.mark.parametrize(
    "header",
    [
        "zephyrine.quillfeather@example.test",  # no name at all
        "Toronto\nzephyrine.quillfeather@example.test",
        "Zephyrine Quillfeather\n416-555-0147",  # nothing confirms it
        "Marlow Thistlewood\nzephyrine.quillfeather@example.test",  # another person's name, or a company
        "Quill Feather\nZephyrine Quillfeather\nzephyrine.quillfeather@example.test",  # two lines fit
    ],
)
def test_an_uncertain_name_stops_with_one_code_and_is_reported(header: str) -> None:
    text = f"{header}\n\nExperience\nDeveloper, Example Corp\n"
    with pytest.raises(OwnerNameRequiredError, match="^candidate:owner_name_required$"):
        _words(text)
    assert not read_contacts(text).name_certain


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
    held = withhold_identity(text, owner_words(text, owner_name="Zephyrine Quillfeather"))
    folded = held.text.casefold()
    for private in ("zephyrine", "zéphyrine", "quillfeather", "zq.dev42", "zq-handle"):
        assert private not in folded, private
    assert "I will ship." in held.text and "Page 1 of 2" not in held.text  # page footers stay here
    assert mask(held.text, held.identifiers)[1] == {}


def test_accents_and_hyphenated_parts_are_matched() -> None:
    known = Identifiers(names=("Zoe Dupre-Lane",))
    clean, _ = mask("Zoë Dupré-Lane wrote it; see dupre.example.dev", known)
    assert "Zo" not in clean and "upr" not in clean
