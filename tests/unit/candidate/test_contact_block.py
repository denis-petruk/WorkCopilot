"""Only work lines may be sent; code decides before any model call (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.candidate.domain.identity import WithheldIdentity, withhold_identity
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.shared.egress import Identifiers, mask

_ROLE = "Developer, Example Corp (2021 - 2024)\n- Served 2,000 users with Python 3 under ISO 27001\n"
_WORK = ("Example Corp", "Served 2,000 users with Python 3 under ISO 27001")


def _held(text: str, name: tuple[str, ...] = ("Zephyrine", "Quillfeather"), *marked: str) -> WithheldIdentity:
    return withhold_identity(text, extract_and_scrub_local_pii(text), name, private_lines=marked)


@pytest.mark.parametrize(
    "line",
    [
        "12B Rosewood Gardens, London NW1 6XE",
        "Flat 4, 12 Larkspur Gardens",
        "ул. Абая, 150, кв. 12",
        "050000, г. Алматы",
        "Hauptstraße 5",
        "10115 Berlin",
        "75011 Paris",
        "020 7946 0958",
        "06 12 34 56 78",
        "0151 23456789",
        "8 701 123 45 67",
        "87011234567",
        "612 345 678",
        "Telegram: @astone_dev",
        "@astone_dev",
        "WhatsApp +7 701 123 4567",
        "Skype: zq.synthetic.77",
        "Discord: zq#1234",
        "t.me/zq_synthetic",
        "linkedin.com/in/zq-synthetic",
        "Geburtsdatum: 01.02.1990",
    ],
)
@pytest.mark.parametrize("where", ["top", "section", "footer", "bullet"])
def test_a_personal_line_is_withheld_wherever_it_is(line: str, where: str) -> None:
    text = {
        "top": f"Zephyrine Quillfeather\n{line}\n\nExperience\n{_ROLE}",
        "section": f"Zephyrine Quillfeather\n\nExperience\n{_ROLE}{line}\nEducation\nUniversity of Testland, 2019\n",
        "footer": f"Zephyrine Quillfeather\n\nExperience\n{_ROLE}\n\n{line}\n",
        "bullet": f"Zephyrine Quillfeather\n\nExperience\n{_ROLE}- {line}\n",
    }[where]
    held = _held(text)
    assert line not in held.text, held.text
    assert any(line in kept for kept in held.withheld)
    assert all(fact in held.text for fact in _WORK)


@pytest.mark.parametrize(
    "line",
    [
        "- Processed 1 000 000 records and cut latency from 1200 ms to 300 ms",
        "- Raised coverage from 40% to 95% across 12,000 lines in 2023",
        "ISO 27001 Lead Auditor, 2022",
        "ISO 9001, ISO 27001",
        "- Built a Telegram bot and signal processing for 10000+ users",
        "- Ran 4 block storage volumes on PostgreSQL 15.4.2",
        "Python, Django, PostgreSQL",
        "Example Corp",
    ],
)
def test_work_facts_survive(line: str) -> None:
    held = _held(f"Zephyrine Quillfeather\n\nExperience\n{_ROLE}{line}\n")
    assert line in held.text
    assert mask(held.text, Identifiers())[1] == {}


def test_nothing_unclassified_is_sent_without_a_work_heading() -> None:
    held = _held(f"Zephyrine Quillfeather\nLesser Wapping\nBlue door by the chapel\n\n{_ROLE}")
    assert "Wapping" not in held.text and "chapel" not in held.text
    assert {"Lesser Wapping", "Blue door by the chapel"} <= set(held.withheld)
    assert all(fact in held.text for fact in _WORK)


def test_a_line_the_owner_marks_is_removed() -> None:
    text = f"Zephyrine Quillfeather\n\nExperience\n{_ROLE}The old mill cottage\n"
    assert "The old mill cottage" in _held(text).text
    held = _held(text, ("Zephyrine", "Quillfeather"), "The old mill cottage")
    assert "mill" not in held.text and "The old mill cottage" in held.withheld


@pytest.mark.parametrize(
    ("block", "street", "code", "phone"),
    [
        ("12B Rosewood Gardens\nLondon NW1 6XE\n020 7946 0958", "12B Rosewood Gardens", "NW1 6XE", "020 7946 0958"),
        ("Hauptstraße 5\n10115 Berlin\n030 1234567", "Hauptstraße 5", "10115", "030 1234567"),
        ("12 rue des Lilas\n75011 Paris\n06 12 34 56 78", "12 rue des Lilas", "75011", "06 12 34 56 78"),
        ("ул. Абая, 150\n050000, г. Алматы\n8 701 123 45 67", "ул. Абая, 150", "050000", "8 701 123 45 67"),
    ],
)
def test_the_profile_keeps_what_was_withheld(block: str, street: str, code: str, phone: str) -> None:
    held = _held(f"Zephyrine Quillfeather\n{block}\nzq@example.test\n\nExperience\n{_ROLE}")
    local = held.local
    assert (local.street, local.postal_code, local.phone_number, local.email) == (
        street, code, phone, "zq@example.test"
    )
    assert phone in held.identifiers.phones
    assert phone not in mask(f"Call {phone} today", held.identifiers)[0]


@pytest.mark.parametrize("phone", ["020 7946 0958", "06 12 34 56 78", "030 1234567", "8 701 123 45 67"])
def test_the_guard_masks_national_phone_formats(phone: str) -> None:
    assert phone not in mask(f"Reach me on {phone}.", Identifiers())[0]
