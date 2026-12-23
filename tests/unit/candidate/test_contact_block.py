"""Only work lines may be sent; code decides before any model call (synthetic)."""

from __future__ import annotations

from datetime import date

import pytest

from job_automation.candidate.domain.identity import WithheldIdentity, withhold_identity
from job_automation.shared.egress import Identifiers, mask
from job_automation.tailoring.domain.evidence import context_block

_ROLE = "Developer, Example Corp (2021 - 2024)\n- Served 2,000 users with Python 3 under ISO 27001\n"
_WORK = ("Example Corp", "Served 2,000 users with Python 3 under ISO 27001")


def _held(text: str, name: tuple[str, ...] = ("Zephyrine", "Quillfeather"), *marked: str) -> WithheldIdentity:
    return withhold_identity(text, name, private_lines=marked)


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
    text = f"Zephyrine Quillfeather\n\nExperience\n{_ROLE}Lesser Wapping\n"
    assert "Lesser Wapping" in _held(text).text
    held = _held(text, ("Zephyrine", "Quillfeather"), "Lesser Wapping")
    assert "Wapping" not in held.text and "Lesser Wapping" in held.withheld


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


def test_a_country_after_a_comma_is_read_from_the_withheld_address() -> None:
    held = _held(f"Zephyrine Quillfeather\nHauptstraße 5, 10115 Berlin, Germany\n\nExperience\n{_ROLE}")
    assert held.local.country == "Germany" and "Berlin" not in held.text


@pytest.mark.parametrize("phone", ["020 7946 0958", "06 12 34 56 78", "030 1234567", "8 701 123 45 67"])
def test_the_guard_masks_national_phone_formats(phone: str) -> None:
    assert phone not in mask(f"Reach me on {phone}.", Identifiers())[0]


def _section(line: str, heading: str = "Experience") -> str:
    return f"Zephyrine Quillfeather\n\nExperience\n{_ROLE}\n{heading}\n{line}\n"


@pytest.mark.parametrize(
    "line",
    [
        "Married, two children",
        "Marital status: single",
        "Born 4 May 1990 in Testville",
        "Religion: Buddhist",
        "Registered disabled",
        "Member of the Teachers Union",
        "Expected salary: 90000 EUR",
        "Nationalité : française",
        "Verheiratet, zwei Kinder",
        "Estado civil: casado, dos hijos",
        "Estado de saúde: bom",
        "Семейное положение: замужем",
        "Referee: Jordan Vale, Example Corp",
        "Dr. Jordan Vale, Head of Engineering",
        "zq dot synthetic at example dot test",
        "zq.synthetic [at] example.test",
        "Rose Cottage, Little Snoring",
        "Vivekananda Layout",
        "Instagram: zq.synthetic",
        "Twitter - zq_synthetic",
        "Telegram: zqsynthetic",
        "GitHub: zq-synthetic",
    ],
)
def test_private_attributes_referees_and_handles_are_withheld(line: str) -> None:
    held = _held(_section(line))
    assert line not in held.text, held.text
    assert all(fact in held.text for fact in _WORK)


@pytest.mark.parametrize(
    "line",
    [
        "3 Django services",
        "12 Factor App",
        "GitHub: Actions, Copilot",
        "Mobile: Kotlin, Swift",
        "@dataclass and @angular/core",
        "- Rebuilt 12 Wall Street trading feeds",
        "AWS Certified Developer, ID 1234567890",
        "US Patent No. 9876543",
        "- Built 2 health check endpoints and a salary calculator for payroll",
    ],
)
def test_work_that_looks_personal_is_kept(line: str) -> None:
    assert line in _held(_section(line)).text


@pytest.mark.parametrize(
    "heading",
    ["References", "Personal details", "Declaration", "Interests", "Additional information", "Family",
     "Referências", "Личные данные", "THINGS ABOUT ME", "Outside of the office:"],
)
def test_a_closing_or_unknown_heading_ends_the_work_section(heading: str) -> None:
    held = _held(_section("Jordan Vale keeps bees", heading))
    assert "bees" not in held.text and "Example Corp" in held.text


def test_a_two_column_line_keeps_the_job_beside_the_contact() -> None:
    text = (
        "Zephyrine Quillfeather\nContact                      Experience\n"
        "zq@example.test              Developer, Example Corp (2021 - 2024)\n"
        "07700 900123                 - Served 2,000 users with Python 3 under ISO 27001\n"
    )
    held = _held(text)
    assert all(fact in held.text for fact in _WORK)
    assert "zq@" not in held.text and "900123" not in held.text


def test_a_job_after_a_contact_sidebar_is_kept() -> None:
    held = _held(f"Contact\nzq@example.test\nZephyrine Quillfeather\n{_ROLE}")
    assert all(fact in held.text for fact in _WORK)


def test_portuguese_and_spanish_sections_are_work() -> None:
    held = _held(
        "Zephyrine Quillfeather\n\nExperiência profissional\nExample Lda\nFormação\nUniversidade de Testes\n"
        "Competências\nPython, Django\nHabilidades\nDocker\n"
    )
    for kept in ("Example Lda", "Universidade de Testes", "Python, Django", "Docker"):
        assert kept in held.text


def test_a_brazilian_postcode_is_not_the_phone_and_a_street_is_not_the_city() -> None:
    held = _held("Zephyrine Quillfeather\nRua das Acácias 10, 01310-000\n+55 11 91234-5678\n\nExperience\n" + _ROLE)
    assert held.local.postal_code == "01310-000"
    assert held.local.phone_number and "91234" in held.local.phone_number
    assert held.local.city is None


def test_a_released_line_is_sent_with_identifiers_still_masked() -> None:
    lines = (
        "Jordan Vale keeps bees",
        "Call 07700 900123 or zq@example.test, SW1A 1AA",
        "Zephyrine Quillfeather, passport number AB1234567",
    )
    text = _section("\n\n".join(lines), "Interests")
    held = withhold_identity(
        text, ("Zephyrine", "Quillfeather"), released_lines=lines
    )
    assert "Jordan Vale keeps bees" in held.text
    for secret in ("900123", "zq@example", "SW1A", "Zephyrine", "Quillfeather", "AB1234567"):
        assert secret not in held.text, held.text
    unreleased = _held(text)
    assert "bees" not in unreleased.text and unreleased.releasable == ("Interests", lines[0])
    assert set(lines[1:]) <= set(held.withheld)  # asked for, and still not sent


@pytest.mark.parametrize(
    ("line", "heading", "releasable"),
    [
        ("Robotics club", "Interests", True), ("Children’s hospital web page", "Interests", True),
        ("zq_builds on Telegram: @zq_builds", "Interests", False), ("Quillfeather family band", "Interests", False),
        ("Z e p h y r i n e paints", "Interests", False), ("Born 12 March 1990", "Interests", False),
        ("Dr Jordan Vale, Example Corp", "Interests", False), ("Jordan Vale", "References", False),
        ("14 Lesser Wapping Street", "Interests", False),
        ("Lesser Wapping\nzq@example.test", "Interests", False),  # beside a contact: part of an address
    ],
)
def test_only_a_line_without_contact_identifier_or_name_can_be_released(
    line: str, heading: str, releasable: bool
) -> None:
    text = _section(line, heading)
    assert (line.split("\n")[0] in _held(text).releasable) is releasable
    held = withhold_identity(text, ("Zephyrine", "Quillfeather"), released_lines=(line,))
    assert (line.split("\n")[0] in held.text) is releasable


def test_a_writing_request_carries_no_candidate_location() -> None:
    assert context_block(date(2026, 12, 22), ()) == "Date: 2026-12-22"


@pytest.mark.parametrize(
    "line", ["CPR certified, call no. 415-555-0133", "Licence 07700900417", "Registration no. +44 7700 900417"]
)
def test_a_phone_is_never_taken_for_a_certificate_number(line: str) -> None:
    for value in ("555-0133", "07700900417", "900417"):
        assert value not in mask(line, Identifiers())[0] or value not in line


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("DNI 12345678Z", "12345678Z"), ("NIE X1234567L", "X1234567L"), ("NI number QQ 12 34 56 C", "12 34 56"),
        ("PPS 1234567TA", "1234567TA"), ("PAN ABCDE1234F", "ABCDE1234F"), 
        ("DBS certificate: 001234567890", "001234567890"),
        ("Driving licence 99123456", "99123456"), ("Lives in Galway H91 X2Y3", "X2Y3"), ("Warszawa 00-123", "00-123"),
        ("Built by Tar-rowby Imo gen", "rowby"), ("I m o g e n  T a r r o w b y", "r o w b y"),
    ],
)
def test_a_released_identifier_stays_masked(line: str, value: str) -> None:
    text = _section(line, "Interests")
    held = withhold_identity(
        text, ("Imogen", "Tarrowby"), released_lines=(line,)
    )
    assert value not in held.text, held.text
