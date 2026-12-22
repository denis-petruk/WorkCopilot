"""Synthetic date-precision and local privacy guarantees."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from job_automation.candidate.domain.dates import (
    PartialDate,
    calculate_experience_bounds,
    format_partial_date,
    parse_education_end_date,
    parse_iso_partial_date,
    parse_partial_date,
)
from job_automation.candidate.domain.privacy import PLACEHOLDER_CONTACT as C
from job_automation.candidate.domain.privacy import PLACEHOLDER_HARD_PII as H
from job_automation.candidate.domain.privacy import (
    extract_and_scrub_local_pii,
    recognize_country_name,
    redact_hard_pii,
    sanitize_redacted_values,
)
from job_automation.entrypoints.config import AppSettings, ConfigurationError
from job_automation.shared.errors import CandidateInvariantError


@pytest.mark.parametrize(
    ("raw", "kind", "year", "month", "day"),
    [
        ("2024", "year", 2024, None, None),
        ("2024-02", "year_month", 2024, 2, None),
        ("2024-02-29", "full_date", 2024, 2, 29),
        ("Sep 2027", "year_month", 2027, 9, None),
        ("present", "ongoing", None, None, None),
        ("Current", "ongoing", None, None, None),
        ("sometime", "unknown", None, None, None),
        (None, "unknown", None, None, None),
    ],
)
def test_parse_partial_date_preserves_precision(
    raw: str | None, kind: str, year: int | None, month: int | None, day: int | None
) -> None:
    parsed = parse_partial_date(raw)
    assert (parsed.kind, parsed.year, parsed.month, parsed.day) == (kind, year, month, day)


def test_partial_date_rejects_inconsistent_precision_and_invalid_calendar_date() -> None:
    with pytest.raises(CandidateInvariantError, match="partial_date:invalid_precision"):
        PartialDate(kind="year", year=2024, month=2)
    with pytest.raises(CandidateInvariantError, match="partial_date:invalid_calendar_date"):
        PartialDate(kind="full_date", year=2024, month=2, day=31)
    with pytest.raises(CandidateInvariantError, match="invalid_calendar_date"):
        parse_partial_date("2023-02-29")
    for year in (1800, 1899):
        with pytest.raises(ValidationError):
            PartialDate(kind="year", year=year)


def test_format_and_parse_iso_partial_date_round_trip() -> None:
    assert format_partial_date(PartialDate(kind="year", year=2024)) == "2024"
    assert format_partial_date(PartialDate(kind="year_month", year=2024, month=2)) == "2024-02"
    assert format_partial_date(PartialDate(kind="ongoing")) is None
    assert format_partial_date(PartialDate()) is None
    assert parse_iso_partial_date("2024-02").normalized_key() == "2024-02"
    assert parse_iso_partial_date(None).kind == "unknown"
    with pytest.raises(CandidateInvariantError, match="partial_date:invalid_iso_date"):
        parse_iso_partial_date("not-a-date")


def test_partial_dates_compare_only_known_fields() -> None:
    assert parse_partial_date("2024").precedes_or_equals(parse_partial_date("January 2024"))
    assert parse_partial_date("February 2024").normalized_key() == "2024-02"
    assert parse_partial_date("2024-02-29").normalized_key() == "2024-02-29"
    assert parse_partial_date("2024-02-29").precedes_or_equals(parse_partial_date("2024-02"))
    assert not parse_partial_date("2024-02-29").precedes_or_equals(parse_partial_date("2024-02-28"))
    assert parse_partial_date(None).precedes_or_equals(parse_partial_date("2024"))
    with pytest.raises(CandidateInvariantError, match="ongoing_start"):
        parse_partial_date("Current").precedes_or_equals(parse_partial_date("2024"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Expected Sep 2027", ("2027-09", "expected")),
        ("expected 2027", ("2027", "expected")),
        ("Sep 2027", ("2027-09", "completed")),
        ("2027-09", ("2027-09", "completed")),
        ("Present", (None, None)),
        ("", (None, None)),
        ("graduating soon", (None, None)),
        (None, (None, None)),
    ],
)
def test_parse_education_end_date(raw: str | None, expected: tuple[str | None, str | None]) -> None:
    assert parse_education_end_date(raw) == expected


# expected: (min months, max months, has unknown, has coarse year only)
@pytest.mark.parametrize(
    ("reference", "intervals", "expected"),
    [
        (date(2026, 12, 6), [("2024-02", "2024-05"), ("2024-04", "2024-06")], (4, 4, False, False)),  # overlap
        (date(2026, 12, 6), [("2025-06", "present"), (None, None)], (18, None, True, False)),
        (date(2026, 12, 6), [("2024", "2025")], (1, 23, False, True)),
        (date(2025, 1, 15), [("2022", "2024")], (13, 35, False, True)),
        (date(2025, 1, 15), [("2023-07", "2024-03"), ("2024-01", "Present")], (18, 18, False, False)),
        (date(2025, 1, 15), [(None, "2024")], (None, None, True, True)),
        (date(2025, 1, 15), [], (0, 0, False, False)),
    ],
)
def test_experience_bounds_union_overlaps_and_keep_uncertainty(
    reference: date, intervals: list[tuple[str | None, str | None]], expected: tuple[object, ...]
) -> None:
    parsed = [(parse_partial_date(start), parse_partial_date(end)) for start, end in intervals]
    bounds = calculate_experience_bounds(parsed, reference_date=reference)
    assert (bounds.min_months, bounds.max_months, bounds.has_unknown, bounds.has_coarse_year_only) == expected


def test_experience_bounds_reject_reversed_interval() -> None:
    with pytest.raises(CandidateInvariantError, match="partial_date:reversed_interval"):
        calculate_experience_bounds(
            [(parse_partial_date("2025-01"), parse_partial_date("2024-01"))], reference_date=date(2026, 12, 6)
        )


_HARD = ("hard_pii_redacted",)
_UNSURE = ("uncertain_sensitive_content_redacted",)
_BOTH = (*_HARD, *_UNSURE)
_ENGINEER = "Experience\nEngineer"
_HEADING = "Professional Experience: Engineer from 2019-05 to 2024-01"
_NOTES = "Background notes " * 5
_Case = tuple[str, str, dict[str, object], object]


def _case(raw: str, safe: str | None = None, *, sanitized: object = ..., **read: object) -> _Case:
    """A résumé text, what is left of it (None: all of it), what code reads, and optionally its sanitized form."""
    return raw, raw if safe is None else safe, read, sanitized


def _page(line: str, left: str | None = None, **read: object) -> _Case:
    """One line between a name and a skills section."""
    left = line if left is None else left
    return _case(f"Maya Lin\n{line}\nSkills\nPython\n", f"Maya Lin\n{left}\nSkills\nPython\n", **read)


_UNCHANGED = [
    _case(line, sanitized=line)
    for line in (
        "Experience: Synthetic engineer 2020-01 to 2023-12.",
        _HEADING,
        "Summary: Built distributed APIs",
        "- Experience: Built distributed APIs",
        "Jane Example | Summary: Built APIs",
    )
] + [
    _case("Experience: Faketown, ON"),
    _case("Contact: Jane Example\n  Built distributed APIs"),
    _case("**Built distributed APIs**"),
]

_TORONTO = {"city": "Toronto", "region": "ON"}
_FAKETOWN = {"city": "Faketown", "region": "ON"}
_CANADIAN = {**_FAKETOWN, "postal_code": "A1A 1A1", "country": "Canada"}
_PHONE = "+1 (416) 555-0100"
_STREET = "123 Sample Street"
_EMAIL = "a@example.invalid"

_HEADINGS = [
    _case(f"Contact: {_EMAIL} | {_PHONE}", C, sanitized=None, email=_EMAIL, phone_number=_PHONE),
    _case(f"Contact: {_STREET}", C, sanitized=None, street=_STREET),
    _case(f"Contact: {_EMAIL} | {_STREET}", C, sanitized=None, email=_EMAIL, street=_STREET),
    _case("Contact: Faketown, ON A1A 1A1, Canada", C, sanitized=None, **_CANADIAN),
    _case(
        f"Contact: {_EMAIL} | {_STREET} | Faketown, ON A1A 1A1, Canada", C,
        sanitized=None, email=_EMAIL, street=_STREET, **_CANADIAN,
    ),
    _case(f"Contact: Email: {_EMAIL}", C, sanitized=None, email=_EMAIL),
    _case(f"Contact: {_EMAIL}", C, sanitized=None, email=_EMAIL),
    _case(f"Summary: Email {_EMAIL}", f"Summary: Email {C}", sanitized="Summary: Email", email=_EMAIL),
    _case(
        f"Summary: Built APIs. Email {_EMAIL}", f"Summary: Built APIs. Email {C}",
        sanitized="Summary: Built APIs. Email", email=_EMAIL,
    ),
    _case(
        f"Contact: Jane Example | {_STREET} | {_EMAIL}", f"Contact: Jane Example | {C} | {C}",
        sanitized="Contact: Jane Example |  |", email=_EMAIL, street=_STREET,
    ),
    _case(
        f"Contact: {_STREET}\nUnit 5\nFaketown, ON\nExperience: Built APIs",
        f"{C}\n{C}\n{C}\nExperience: Built APIs", street=_STREET, unit="5", **_FAKETOWN,
    ),
    _case(
        f"Contact: Address:\n{_STREET}\nUnit 5\nFaketown, ON\nExperience: Built APIs",
        f"{C}\n{C}\n{C}\nExperience: Built APIs", street=_STREET, unit="5", **_FAKETOWN,
    ),
    _case(f"- Contact: {_STREET}", C, sanitized=None, street=_STREET),
    _case("• Contact: Faketown, ON A1A 1A1, Canada", C, sanitized=None, **_CANADIAN),
    _case(f"Contact: - {_STREET}", C, sanitized=None, street=_STREET),
    _case(f"Jane Example | Contact: {_STREET}", f"Jane Example | {C}", sanitized="Jane Example |", street=_STREET),
    _case(f"Jane Example | Summary: Email {_EMAIL}", f"Jane Example | Summary: Email {C}",
          sanitized="Jane Example | Summary: Email", email=_EMAIL),  # fmt: skip
    _case("Contact: Faketown, ON", C, sanitized=None, **_FAKETOWN),
    _case("- Contact: Faketown, ON", C, sanitized=None, **_FAKETOWN),
    _case("Jane Example | Contact: Faketown, ON", f"Jane Example | {C}", sanitized="Jane Example |", **_FAKETOWN),
    _case(
        "Contact: Jane Example | Faketown, ON", f"Contact: Jane Example | {C}",
        sanitized="Contact: Jane Example |", **_FAKETOWN,
    ),
    _case("Contact: A1A 1A1", C, sanitized=None, postal_code="A1A 1A1"),
    _case(f"- Contact: **{_STREET}**", C, sanitized=None, street=_STREET),
    _case(f"**{_STREET}**", C, sanitized=None, street=_STREET),
    _case(
        f"__{_STREET}__\n*Unit 5*\n**Faketown, ON**\n_A1A 1A1_", f"{C}\n{C}\n{C}\n{C}",
        sanitized=None, street=_STREET, unit="5", postal_code="A1A 1A1", **_FAKETOWN,
    ),
]

_ADDRESSES = [
    *(
        _case(
            f"Summary\nDeveloper.\n\nContact\n{line}\n", f"Summary\nDeveloper.\n\nContact\n{C}\n",
            street=street, postal_code="M5V 0Z9", **_TORONTO, **unit,
        )
        for line, street, unit in (
            ("88 Placeholder Crescent, Unit 1407, Toronto, ON M5V 0Z9", "88 Placeholder Crescent", {"unit": "1407"}),
            ("88 Placeholder Crescent, Toronto, ON M5V 0Z9", "88 Placeholder Crescent", {}),
            ("88 Placeholder Street, Unit 1407, Toronto, ON M5V 0Z9", "88 Placeholder Street", {"unit": "1407"}),
            ("88 Placeholder Terrace Apt 9, Toronto, ON M5V 0Z9", "88 Placeholder Terrace", {"unit": "9"}),
            ("88 Placeholder Place, Toronto, ON M5V 0Z9", "88 Placeholder Place", {}),
        )
    ),
    _case(
        "Maya Lin\n42 Harbor Street\nToronto, ON\nmaya.lin@example.invalid\n+1 (416) 555-0199\n"
        "Experience\n- Built local tooling in Python.\n",
        f"Maya Lin\n{C}\n{C}\n{C}\n{C}\nExperience\n- Built local tooling in Python.\n",
        email="maya.lin@example.invalid", phone_number="+1 (416) 555-0199", street="42 Harbor Street", **_TORONTO,
    ),
    _case(
        "Maya Lin\n42 Harbor Street\nUnit 3B\nToronto, ON M5V 1A1\nCanada\nSkills\nPython\n",
        f"Maya Lin\n{C}\n{C}\n{C}\n{C}\nSkills\nPython\n",
        street="42 Harbor Street", unit="3B", postal_code="M5V 1A1", country="Canada", **_TORONTO,
    ),
    _case(  # a two-letter state code is not a country
        "Maya Lin\n42 Harbor Street\nToronto, ON M5V 1A1\nIL\nIN\n", f"Maya Lin\n{C}\n{C}\nIL\nIN\n",
        street="42 Harbor Street", postal_code="M5V 1A1", **_TORONTO,
    ),
    *(
        _case(
            f"Test Example\n{address}\nUnit 5\nFixture City ON A1A 1A1 Canada\n+44 20 7946 0958\n{_HEADING}",
            "Test Example\n" + f"{C}\n" * 4 + _HEADING,
            phone_number="+44 20 7946 0958", street=_STREET, unit="5", city="Fixture City", region="ON",
            postal_code="A1A 1A1", country="Canada",
        )
        for address in (f"Address: {_STREET}", f"Address:\n{_STREET}", _STREET)
    ),
    _case(f"{_EMAIL} | {_STREET}", C, sanitized=None, email=_EMAIL, street=_STREET),
    _case(f"{_EMAIL} | Address: {_STREET}", C, sanitized=None, email=_EMAIL, street=_STREET),
    _case(f"{_PHONE} | Faketown, ON A1A 1A1, Canada", C, sanitized=None, phone_number=_PHONE, **_CANADIAN),
    _case(
        f"{_STREET}\nFaketown, ON | {_PHONE}", f"{C}\n{C}",
        sanitized=None, phone_number=_PHONE, street=_STREET, **_FAKETOWN,
    ),
    _case(
        f"{_STREET}\nA1A 1A1 | {_EMAIL}", f"{C}\n{C}",
        sanitized=None, email=_EMAIL, street=_STREET, postal_code="A1A 1A1",
    ),
    # a label whose value is on the next line
    _case(f"{_EMAIL} | Address:\nFaketown, ON", C, sanitized=None, email=_EMAIL, street="Faketown, ON"),
    _case(f"{_PHONE} | City:\nFaketown", C, sanitized=None, phone_number=_PHONE, city="Faketown"),
    _case(f"Contact: {_EMAIL} | Location:\nFaketown, ON", C, sanitized=None, email=_EMAIL, **_FAKETOWN),
    _case(f"Jane Example | {_EMAIL} | City:\nFaketown", f"Jane Example | {C} | {C}", email=_EMAIL, city="Faketown"),
    _case(
        f"{_EMAIL} | Address: | {_PHONE}\nFaketown, ON", C,
        sanitized=None, email=_EMAIL, phone_number=_PHONE, street="Faketown, ON",
    ),
    _case(
        f"Jane Example | Address: | {_EMAIL}\nFaketown, ON", f"Jane Example | {C}",
        sanitized="Jane Example |", email=_EMAIL, street="Faketown, ON",
    ),
    _case(
        f"Contact: {_EMAIL} | Location: | {_PHONE}\nFaketown, ON", C,
        sanitized=None, email=_EMAIL, phone_number=_PHONE, **_FAKETOWN,
    ),
    _page("Phone: (416) 555-0199", C, phone_number="(416) 555-0199"),
    _case(
        "Contact: user@example.org\nPortfolio: example.org?view=@demo\nSkills\nPython\n",
        f"{C}\nPortfolio: example.org?view=@demo\nSkills\nPython\n", email="user@example.org",
    ),
]

_HARD_PII = [
    _case(  # an ID number beside an address or a contact line does not stop the rest being removed
        f"{_STREET}\n987-65-4321\nFaketown, ON\nA1A 1A1\n\nFaketown, ON\n", f"{C}\n{H}\n{C}\n{C}\n\nFaketown, ON\n",
        street=_STREET, postal_code="A1A 1A1", sensitivity_flags=_HARD, **_FAKETOWN,
    ),
    _case(
        f"{_STREET}\nDOB: 1990-01-01\n  Suite B\n{_ENGINEER}", f"{C}\n{H}\n{_ENGINEER}",
        street=_STREET, sensitivity_flags=_BOTH,
    ),
    _case(f"Address:\n{_STREET} | 987-65-4321", f"{H} {C}", street=_STREET, sensitivity_flags=_HARD),
    _case("Location:\nFaketown, ON | 987-65-4321", f"{H} {C}", sensitivity_flags=_HARD, **_FAKETOWN),
    _case("987-65-4321 | City:\nFaketown", f"{H} {C}", city="Faketown", sensitivity_flags=_HARD),
    _case("Address:\n987-65-4321\nFaketown, ON", f"{H} {C}", street="Faketown, ON", sensitivity_flags=_HARD),
    _case(
        f"Test Example\nEmail: {_EMAIL} | 987-65-4321\n{_ENGINEER}", f"Test Example\n{H} {C}\n{_ENGINEER}",
        email=_EMAIL, sensitivity_flags=_HARD,
    ),
    _case(
        f"Test Example\n{_STREET} 123456789\n{_ENGINEER}", f"Test Example\n{H} {C}\n{_ENGINEER}",
        street=_STREET, sensitivity_flags=_UNSURE,
    ),
    # private labels, wrapped over lines or written in the middle of one
    *(
        _case(f"Test Example\n{private}\n{_HEADING}", f"Test Example\n{H}\n{_HEADING}", sensitivity_flags=flags)
        for private, flags in (
            ("D. O. B.: 1990-\n01-02", _BOTH),
            ("Year of Birth: 1985", _HARD),
            ("Date of\nBirth: 1992-07-14", _HARD),
            ("Passport number: SYNTHETIC-\nPRIVATE-ID", _BOTH),
            ("Candidate facts | Passport: OTHER-\nPASSPORT-CONTINUATION", _HARD),
            ("Candidate facts | Date of\nBirth: 1992-07-14", _HARD),
        )
    ),
    *(
        _case(f"Candidate facts | {private}\n{rest}", f"{H}\n{rest}", sensitivity_flags=_BOTH)
        for private, rest in (
            ("Date of Birth:\nJuly 14, 1992", _ENGINEER),
            ("Date of Birth\nJuly 14, 1992", _ENGINEER),
            ("Date of\nBirth\nJuly 14, 1992", _ENGINEER),
            ("Security\nClearance\nTop Secret", "Skills\nPython"),
            ("Date\nof\nBirth\nJuly 14, 1992", _ENGINEER),
        )
    ),
    _case(f"{_NOTES}| Date of\nBirth\nJuly 14, 1992\n{_ENGINEER}", f"{H}\n{_ENGINEER}", sensitivity_flags=_BOTH),
    _case("Candidate facts | Passport:\nSYNTHETIC-PASSPORT-ID\nSkills\nPython", f"{H}\nSkills\nPython",
          sensitivity_flags=_HARD),  # fmt: skip
    *(
        _case(f"{private}\n{rest}", f"{H}\n{rest}", sanitized=rest, sensitivity_flags=_HARD)
        for private, rest in (
            ("Candidate facts | Date of\nBirth 1992-07-14", _ENGINEER),
            ("Candidate facts | Date of\nBirth - July 14, 1992", _ENGINEER),
            ("Candidate facts | Security\nClearance Top Secret", "Skills\nPython"),
            (f"{_NOTES}| Date of\nBirth 1992-07-14", _ENGINEER),
            ("Candidate facts | Date of\nBirth 1992-07-14", "Built distributed APIs"),
        )
    ),
]

_URLS = [
    *(
        _page(f"Portfolio: https://forge.example.invalid/{n}", f"Portfolio: {H}", sensitivity_flags=_BOTH)
        for n in ("123456789", "4165550199", "123456789012")
    ),
    *(
        _page(url, H, sensitivity_flags=_BOTH)
        for url in (
            "https://www.linkedin.com/in/123456789",
            "https://example.org/profile?id=123456789",
            "https://example.org/profile#id=123456789",
            "https://example.org/in/jane-123.456.789",
            "https://example.org/users/123456789.json",
            "https://example.org/resumes/123456789.pdf",
        )
    ),
    *(
        _case(f"Synthetic Candidate\n{url}\nSkills\nPython\n", f"Synthetic Candidate\n{H}\nSkills\nPython\n",
              sensitivity_flags=_BOTH)  # fmt: skip
        for url in (
            "https://account123456789.example.com/profile",
            "account123456789.example.com/profile",
            "https://profile.example.invalid%2Fslug123456789",
            "profile.example.invalid%2Fslug123456789",
            "https://profile.example.invalid%252Fslug123456789/path",
            "https://example.org/path/key%3D123456789",
            "https://example.org/path/key%3D123456789%26name",
            "https://example.org/path/key%253D123456789%2526name",
        )
    ),
    # names with digits in a profile slug are kept
    _page("https://www.linkedin.com/in/jane-doe-123456789"),
    _page("linkedin.com/in/jane-doe-9876543210"),
    _case(
        "Maya Example\nlinkedin.com/in/example-name-123\ngithub.com/example-416\nexample-portfolio.vercel.app\n"
        "Reference 123456789\nPhone: 416-555-0199\nSkills\nPython\n",
        "Maya Example\nlinkedin.com/in/example-name-123\ngithub.com/example-416\nexample-portfolio.vercel.app\n"
        f"Reference {H}\n{C}\nSkills\nPython\n",
        phone_number="416-555-0199", sensitivity_flags=_UNSURE,
    ),
    _case(
        "Reference.No/123456789\nexample.org?ref=4165550199\nlinkedin.com/in/example-name-123\n"
        "example.org?view=portfolio\nhttps://reference.invalid/987654321.\n",
        f"{H}\n{H}\nlinkedin.com/in/example-name-123\nexample.org?view=portfolio\n{H}.\n", sensitivity_flags=_BOTH,
    ),
    *(
        _case("\n".join((*private, kept)), f"{H}\n" * len(private) + kept, sensitivity_flags=_BOTH)
        for private, kept in (
            (("https://example.org/123456789", "https://example.org/profile?call=4165550199",
              "https://example.org/ref-123%2D45%2D6789"), "linkedin.com/in/example-name-987"),
            (("example.org/call-+12345678", "example.org/ref-123%E2%80%9045%E2%80%906789",
              "example.org?%64%6F%62=1990-01-01"), "linkedin.com/in/example-name-123"),
            (("example.org?date+of+birth=1990-01-01", "example.org/contact/fixture%40example.invalid",
              "example.org/call-+12345678"), "example.org?view=software+engineer"),
            (("example.org?ref=123+45+6789", "example.org?call=416+555+0199", "example.org/call-+12345678"),
             "example.org?view=software+engineer"),
        )  # fmt: skip
    ),
    *(
        _case(
            f"https://example.org/{label}\n1990-01-02\nSkills\nPython\nexample.org/profile",
            f"{H}\nSkills\nPython\nexample.org/profile", sensitivity_flags=_BOTH,
        )
        for label in (
            "date-of-birth", "date%20of%20birth", "date+of+birth",
            "?date%20of%20birth=", "?date+of+birth=", "?date%20of%20birth%3D",
        )
    ),
]


@pytest.mark.parametrize(
    ("raw", "safe", "read", "sanitized"), [*_UNCHANGED, *_HEADINGS, *_ADDRESSES, *_HARD_PII, *_URLS]
)
def test_identifiers_are_removed_and_read_locally(
    raw: str, safe: str, read: dict[str, object], sanitized: object
) -> None:
    found = extract_and_scrub_local_pii(raw)
    assert found.llm_safe_text == safe
    assert {name: value for name, value in asdict(found).items() if value and name != "llm_safe_text"} == read
    if sanitized is not ...:
        assert sanitize_redacted_values(raw) == sanitized


def test_contacts_are_collected_locally_and_never_shown_in_repr() -> None:
    private = (
        "example@example.test",
        "+1 (416) 555-0100",
        "123 Sample Street Apt 5",
        "Faketown, ON A1A 1A1, Canada",
        "1990-01-02",
        "987-65-4321",
        "123456789",
        "SYNTHETIC-PRIVATE-MARKER-000",
    )
    work = "Experience: Synthetic engineer 2020-01 to 2023-12."
    collected = extract_and_scrub_local_pii(
        f"Test Example\nEmail: {private[0]}\nPhone: {private[1]}\n{private[2]}\n{private[3]}\n"
        f"Job identifier {private[5]}\nPossible ID {private[6]}\nDOB\n{private[4]}\n"
        f"Security Clearance\n{private[7]}\n{work}\n"
    )
    assert collected.llm_safe_text == (
        f"Test Example\n{C}\n{C}\n{C}\n{C}\nJob identifier {H}\nPossible ID {H}\n{H}\n{work}\n"
    )
    assert collected.email == private[0] and collected.phone_number == private[1]
    assert (collected.street, collected.unit) == ("123 Sample Street", "5")
    assert (collected.city, collected.region, collected.postal_code, collected.country) == (
        "Faketown", "ON", "A1A 1A1", "Canada",
    )  # fmt: skip
    assert all(value not in repr(collected) for value in private)
    assert collected.sensitivity_flags == _BOTH

    mixed = extract_and_scrub_local_pii(f"Test Example\nEmail: {_EMAIL} | 987-65-4321\n{_ENGINEER}")
    assert H not in repr(mixed).replace(mixed.llm_safe_text, "")


@pytest.mark.parametrize(
    ("text", "expected", "flags"),
    [
        *(
            (f"Maya Lin\n{line}\nSkills\nPython\n", f"Maya Lin\n{H}\nSkills\nPython\n", _HARD)
            for line in (
                "SSN: 123-45-6789",
                "SIN: 123 456 789",
                "Date of birth: 1996-05-14",
                "Passport number: X1234567",
                "Criminal record: none",
            )
        ),
        (
            "Maya Lin\nReference 123456789\nSkills\nPython\n", f"Maya Lin\nReference {H}\nSkills\nPython\n", _UNSURE,
        ),
        (
            "DOB:\n1990\nPassport\nABCDEFG\nEducation: Synthetic Institute, 2020-09 to 2024-05",
            f"{H}\nEducation: Synthetic Institute, 2020-09 to 2024-05",
            _BOTH,
        ),
        ("Synthetic credentials and skills", "Synthetic credentials and skills", ()),
    ],
)
def test_hard_pii_patterns_and_labels_are_redacted(text: str, expected: str, flags: tuple[str, ...]) -> None:
    assert redact_hard_pii(text) == (expected, flags)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            {
                "highlights": ["Call 416-555-0199 for details", "Plain fact"],
                "email": "maya.lin@example.invalid",
                "empty": None,
            },
            {"highlights": ["Call  for details", "Plain fact"], "empty": None},
        ),
        (
            {
                "nested": {"absent": None, "redacted": H},
                "listed": [None, f"{C} useful", "example@example.test"],
                "empty": [],
            },
            {"nested": {"absent": None}, "listed": [None, "useful"], "empty": []},
        ),
        (f"{H} {_EMAIL}", None),
        (f"Worked with {H} {_EMAIL}", "Worked with"),
    ],
)
def test_output_scrubbing_cleans_nested_wire_data(value: object, expected: object) -> None:
    assert sanitize_redacted_values(value) == expected


def test_recognize_country_name_recognizes_full_names_and_rejects_noise() -> None:
    assert recognize_country_name("Canada") == "Canada"
    assert recognize_country_name("NotACountry") is None
    assert recognize_country_name("ON") is None


def test_settings_reject_checkout_paths_without_echoing_input(tmp_path: Path) -> None:
    assert AppSettings(app_data_root=tmp_path).app_data_root == tmp_path.resolve()
    with pytest.raises(ConfigurationError, match="app_data_root"):
        AppSettings(app_data_root=Path.cwd())
    with pytest.raises(ConfigurationError, match="max_resume_pages"):
        AppSettings(max_resume_pages=0)


def test_settings_reject_direct_and_ancestor_symlinks(tmp_path: Path) -> None:
    normal = tmp_path / "normal"
    normal.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(normal, target_is_directory=True)
    assert AppSettings(app_data_root=normal / "new-directory").app_data_root == normal / "new-directory"
    for path in (alias, alias / "new-directory", alias / ".." / "normal"):
        with pytest.raises(ConfigurationError, match="app_data_root") as error:
            AppSettings(app_data_root=path)
        assert str(alias) not in str(error.value)
