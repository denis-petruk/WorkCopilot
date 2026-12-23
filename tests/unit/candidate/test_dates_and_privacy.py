"""Synthetic date-precision and local privacy guarantees."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.candidate.domain.contacts import read_contacts
from job_automation.candidate.domain.dates import in_order, iso_date
from job_automation.candidate.domain.privacy import PLACEHOLDER_HARD_PII as H
from job_automation.candidate.domain.privacy import (
    match_text,
    redact_hard_pii,
    sanitize_redacted_values,
    scrub_pii,
)
from job_automation.entrypoints.config import AppSettings, ConfigurationError


@pytest.mark.parametrize(
    ("raw", "iso"),
    [
        ("2024", "2024"), ("2024-02", "2024-02"), ("2024-02-29", "2024-02-29"), ("February 2024", "2024-02"),
        ("Sept. 2024", "2024-09"), ("6/2024", "2024-06"), ("2023-02-29", None), ("2024-13", None),
        ("1899", None), ("present", None), ("sometime", None), ("not-a-date", None), (None, None),
    ],
)  # fmt: skip
def test_a_date_keeps_its_precision_and_an_impossible_one_is_none(raw: str | None, iso: str | None) -> None:
    assert iso_date(raw) == iso


def test_only_the_part_both_dates_state_is_compared() -> None:
    assert in_order("2024", "2024-01") and in_order("2024-02-29", "2024-02") and in_order(None, "2024")
    assert not in_order("2024-02-29", "2024-02-28") and not in_order("2025-01", "2024")


_HARD = ("hard_pii_redacted",)
_UNSURE = ("uncertain_sensitive_content_redacted",)
_BOTH = (*_HARD, *_UNSURE)
_ENGINEER = "Experience\nEngineer"
_EMAIL = "pat@example.test"


@pytest.mark.parametrize(
    "raw",
    [
        "123 Sample Street\n987-65-4321\nFaketown, ON",
        "Test Example\nEmail: pat@example.test | 987-65-4321\n",
        *(
            f"Candidate facts | {private}\n{_ENGINEER}"
            for private in (
                "D. O. B.: 1990-\n01-02", "Year of Birth: 1990", "Date of\nBirth: 1990-01-02",
                "Date of\nBirth 1990-01-02", "Passport number: SYNTHETIC-\nPRIVATE-ID",
                "Passport: SYNTHETIC-PRIVATE-ID", "Security\nClearance Top Secret",
            )
        ),
        *(
            f"Portfolio: {url}\n"
            for url in (
                "https://forge.example.invalid/123456789", "https://www.linkedin.com/in/123456789",
                "https://example.org/profile?id=123456789", "https://example.org/resumes/123456789.pdf",
                "account123456789.example.com/profile", "https://profile.example.invalid%252Fslug123456789/path",
                "https://example.org/path/key%253D123456789%2526name", "example.org?%64%6F%62=1990-01-02",
                "example.org?date+of+birth=1990-01-02", "example.org/ref-123%E2%80%9045%E2%80%906789",
            )
        ),
    ],
)  # fmt: skip
def test_no_hard_identifier_survives_the_scrub(raw: str) -> None:
    clean = scrub_pii(raw)
    for private in ("987-65-4321", "123456789", "1990", "SYNTHETIC-PRIVATE-ID", "Top Secret", "45%E2%80%906789"):
        assert private not in clean, clean


@pytest.mark.parametrize("url", ["linkedin.com/in/jane-doe-9876543210", "https://www.linkedin.com/in/jane-doe-123456789"])
def test_digits_in_a_profile_name_are_not_a_hard_identifier(url: str) -> None:
    assert redact_hard_pii(url) == (url, ())


@pytest.mark.parametrize(
    "header",
    [
        "Address: 123 Sample Street\nUnit 5\nFixture City ON A1A 1A1 Canada\n+44 20 7946 0958",
        "123 Sample Street, Unit 5, Fixture City, ON A1A 1A1\nPhone: +44 20 7946 0958",
        "__123 Sample Street__\n*Unit 5*\n**Fixture City, ON**\n_A1A 1A1_\n+44 20 7946 0958",
    ],
)
def test_the_header_address_is_read_and_never_shown_in_repr(header: str) -> None:
    found = read_contacts(f"Pat Doe\n{header}\n\nExperience\nDeveloper, Acme Corp\nToronto, ON\n")
    place = found.info.location
    assert place is not None
    assert (place.street, place.unit, place.city, place.region) == ("123 Sample Street", "5", "Fixture City", "ON")
    assert (place.postal_code, place.country, found.info.phone_number) == ("A1A 1A1", "Canada", "+44 20 7946 0958")
    assert "Sample" not in repr(found)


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
                "listed": [None, "[EMAIL] useful", "example@example.test"],
                "empty": [],
            },
            {"nested": {"absent": None}, "listed": [None, "useful"], "empty": []},
        ),
        (f"{H} {_EMAIL}", None),
        *(
            ({"location": place}, {"location": place})
            for place in ("Toronto, ON, Canada", "Acme Corp · Toronto, ON, Canada", "Toronto, ON, Canada | Hybrid")
        ),
        (f"Worked with {H} {_EMAIL}", "Worked with"),
    ],
)
def test_output_scrubbing_cleans_nested_wire_data(value: object, expected: object) -> None:
    assert sanitize_redacted_values(value) == expected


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


def test_an_invisible_null_character_neither_crashes_the_scrub_nor_hides_a_number() -> None:
    safe = scrub_pii("Built\x00 services\nPhone 416\x00-555-0147\nSIN 046\x00 454 286\n")
    assert safe.startswith("Built services\n") and "\x00" not in safe
    assert not any(digits in safe for digits in ("555", "0147", "454", "286"))
    assert redact_hard_pii("046\x00-454-286")[0] == redact_hard_pii("046-454-286")[0] == H
    assert match_text("\x7f\ue001Entity Framework Core\x00") == "entity framework core"
