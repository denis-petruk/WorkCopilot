"""Synthetic date-precision and local privacy guarantees."""

from __future__ import annotations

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
from job_automation.candidate.domain.privacy import (
    PLACEHOLDER_CONTACT,
    PLACEHOLDER_HARD_PII,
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
    with pytest.raises(ValidationError):
        PartialDate(kind="year", year=1800)


def test_format_and_parse_iso_partial_date_round_trip() -> None:
    assert format_partial_date(PartialDate(kind="year", year=2024)) == "2024"
    assert format_partial_date(PartialDate(kind="year_month", year=2024, month=2)) == "2024-02"
    assert format_partial_date(PartialDate(kind="ongoing")) is None
    assert format_partial_date(PartialDate()) is None
    assert parse_iso_partial_date("2024-02").normalized_key() == "2024-02"
    assert parse_iso_partial_date(None).kind == "unknown"
    with pytest.raises(CandidateInvariantError, match="partial_date:invalid_iso_date"):
        parse_iso_partial_date("not-a-date")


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


def test_experience_bounds_union_overlaps_without_double_counting() -> None:
    bounds = calculate_experience_bounds(
        [
            (parse_partial_date("2024-02"), parse_partial_date("2024-05")),
            (parse_partial_date("2024-04"), parse_partial_date("2024-06")),
        ],
        reference_date=date(2026, 12, 6),
    )
    assert (bounds.min_months, bounds.max_months, bounds.has_unknown) == (4, 4, False)


def test_experience_bounds_keep_conservative_lower_bound_when_unknown() -> None:
    bounds = calculate_experience_bounds(
        [
            (parse_partial_date("2025-06"), PartialDate(kind="ongoing")),
            (PartialDate(), PartialDate()),
        ],
        reference_date=date(2026, 12, 6),
    )
    assert bounds.min_months == 18
    assert bounds.max_months is None
    assert bounds.has_unknown is True


def test_experience_bounds_mark_coarse_years() -> None:
    bounds = calculate_experience_bounds(
        [(parse_partial_date("2024"), parse_partial_date("2025"))], reference_date=date(2026, 12, 6)
    )
    assert bounds.has_coarse_year_only is True


def test_experience_bounds_reject_reversed_interval() -> None:
    with pytest.raises(CandidateInvariantError, match="partial_date:reversed_interval"):
        calculate_experience_bounds(
            [(parse_partial_date("2025-01"), parse_partial_date("2024-01"))], reference_date=date(2026, 12, 6)
        )


def _contact_block() -> str:
    return (
        "Maya Lin\n"
        "42 Harbor Street\n"
        "Toronto, ON\n"
        "maya.lin@example.invalid\n"
        "+1 (416) 555-0199\n"
        "Experience\n"
        "- Built local tooling in Python.\n"
    )


def test_local_contact_extraction_uses_six_field_location() -> None:
    local = extract_and_scrub_local_pii(_contact_block())
    assert local.email == "maya.lin@example.invalid"
    assert local.phone_number is not None and "555-0199" in local.phone_number
    assert local.street == "42 Harbor Street"
    assert local.unit is None
    assert local.city == "Toronto"
    assert local.region == "ON"
    assert local.country is None
    assert local.postal_code is None
    assert "maya.lin@example.invalid" not in local.llm_safe_text
    assert "416" not in local.llm_safe_text.replace(PLACEHOLDER_CONTACT, "")
    assert local.sensitivity_flags == ()


def test_six_field_location_reads_a_full_address_block() -> None:
    local = extract_and_scrub_local_pii(
        "Maya Lin\n42 Harbor Street\nUnit 3B\nToronto, ON M5V 1A1\nCanada\nSkills\nPython\n"
    )
    assert local.street == "42 Harbor Street"
    assert local.unit == "3B"
    assert local.city == "Toronto"
    assert local.region == "ON"
    assert local.postal_code == "M5V 1A1"
    assert local.country == "Canada"


@pytest.mark.parametrize("suffix", ["123456789", "4165550199", "123456789012"])
def test_numeric_only_url_path_segment_is_redacted(suffix: str) -> None:
    url = f"https://forge.example.invalid/{suffix}"
    local = extract_and_scrub_local_pii(f"Maya Lin\nPortfolio: {url}\nSkills\nPython\n")
    assert suffix not in local.llm_safe_text
    assert PLACEHOLDER_HARD_PII in local.llm_safe_text


def test_non_url_nine_digit_identifier_stays_redacted() -> None:
    text, flags = redact_hard_pii("Maya Lin\nReference 123456789\nSkills\nPython\n")
    assert PLACEHOLDER_HARD_PII in text
    assert "123456789" not in text
    assert "uncertain_sensitive_content_redacted" in flags


def test_phone_outside_url_stays_redacted_and_recorded() -> None:
    local = extract_and_scrub_local_pii("Maya Lin\nPhone: (416) 555-0199\nSkills\nPython\n")
    assert local.phone_number == "(416) 555-0199"
    assert PLACEHOLDER_CONTACT in local.llm_safe_text


def test_hard_pii_patterns_and_labels_are_redacted() -> None:
    for text in (
        "Maya Lin\nSSN: 123-45-6789\nSkills\nPython\n",
        "Maya Lin\nSIN: 123 456 789\nSkills\nPython\n",
        "Maya Lin\nDate of birth: 1996-05-14\nSkills\nPython\n",
        "Maya Lin\nPassport number: X1234567\nSkills\nPython\n",
        "Maya Lin\nCriminal record: none\nSkills\nPython\n",
    ):
        scrubbed, flags = redact_hard_pii(text)
        assert "hard_pii_redacted" in flags
        assert PLACEHOLDER_HARD_PII in scrubbed
        assert "Maya Lin" in scrubbed


def test_sanitize_redacted_values_cleans_nested_wire_data() -> None:
    cleaned = sanitize_redacted_values(
        {
            "highlights": ["Call 416-555-0199 for details", "Plain fact"],
            "email": "maya.lin@example.invalid",
            "empty": None,
        }
    )
    assert isinstance(cleaned, dict)
    assert cleaned["empty"] is None
    highlights = cleaned["highlights"]
    assert isinstance(highlights, list)
    assert "Plain fact" in highlights
    assert all("416" not in str(item) for item in highlights)


def test_two_letter_state_code_is_not_recorded_as_a_country() -> None:
    local = extract_and_scrub_local_pii("Maya Lin\n42 Harbor Street\nToronto, ON M5V 1A1\nIL\nIN\n")
    assert local.country is None
    assert (local.city, local.region, local.postal_code) == ("Toronto", "ON", "M5V 1A1")


def test_partial_dates_preserve_precision_and_compare_only_known_fields() -> None:
    assert parse_partial_date("2024").precedes_or_equals(parse_partial_date("January 2024"))
    assert parse_partial_date("February 2024").normalized_key() == "2024-02"
    assert parse_partial_date("2024-02-29").normalized_key() == "2024-02-29"
    assert parse_partial_date("2024-02-29").precedes_or_equals(parse_partial_date("2024-02"))
    assert not parse_partial_date("2024-02-29").precedes_or_equals(parse_partial_date("2024-02-28"))
    assert parse_partial_date(None).precedes_or_equals(parse_partial_date("2024"))
    with pytest.raises(CandidateInvariantError, match="ongoing_start"):
        parse_partial_date("Current").precedes_or_equals(parse_partial_date("2024"))
    with pytest.raises(CandidateInvariantError, match="invalid_calendar_date"):
        parse_partial_date("2023-02-29")
    with pytest.raises(ValidationError):
        PartialDate(kind="year", year=1899)


def test_typed_experience_bounds_preserve_uncertainty_and_union_overlap() -> None:
    reference = date(2025, 1, 15)
    coarse = calculate_experience_bounds(
        [(parse_partial_date("2022"), parse_partial_date("2024"))], reference_date=reference,
    )
    assert (coarse.min_months, coarse.max_months) == (13, 35)
    assert coarse.has_coarse_year_only
    exact = calculate_experience_bounds(
        [
            (parse_partial_date("2023-07"), parse_partial_date("2024-03")),
            (parse_partial_date("2024-01"), parse_partial_date("Present")),
        ],
        reference_date=reference,
    )
    assert (exact.min_months, exact.max_months) == (18, 18) and not exact.has_unknown
    unknown = calculate_experience_bounds([(PartialDate(), parse_partial_date("2024"))], reference_date=reference)
    assert (unknown.min_months, unknown.max_months) == (None, None)
    assert unknown.has_unknown
    empty = calculate_experience_bounds([], reference_date=reference)
    assert (empty.min_months, empty.max_months) == (0, 0)


def test_contacts_are_collected_locally_and_sensitive_blocks_are_scrubbed() -> None:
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
    text = (
        f"Test Example\nEmail: {private[0]}\nPhone: {private[1]}\n{private[2]}\n{private[3]}\n"
        f"Job identifier {private[5]}\nPossible ID {private[6]}\nDOB\n{private[4]}\n"
        f"Security Clearance\n{private[7]}\nExperience: Synthetic engineer 2020-01 to 2023-12.\n"
    )
    collected = extract_and_scrub_local_pii(text)
    assert collected.email == private[0]
    assert collected.phone_number == private[1]
    assert (collected.street, collected.unit) == ("123 Sample Street", "5")
    assert (collected.city, collected.region, collected.postal_code, collected.country) == (
        "Faketown", "ON", "A1A 1A1", "Canada",
    )
    assert all(value not in collected.llm_safe_text for value in private)
    assert all(value not in repr(collected) for value in private)
    assert "Experience: Synthetic engineer 2020-01 to 2023-12." in collected.llm_safe_text
    assert PLACEHOLDER_HARD_PII in collected.llm_safe_text
    assert PLACEHOLDER_CONTACT in collected.llm_safe_text
    assert collected.sensitivity_flags == ("hard_pii_redacted", "uncertain_sensitive_content_redacted")
    assert redact_hard_pii("Synthetic credentials and skills") == ("Synthetic credentials and skills", ())


def test_output_scrubbing_preserves_nulls_and_erases_placeholder_only_fields() -> None:
    assert sanitize_redacted_values({
        "nested": {"absent": None, "redacted": PLACEHOLDER_HARD_PII},
        "listed": [None, f"{PLACEHOLDER_CONTACT} useful", "example@example.test"],
        "empty": [],
    }) == {
        "nested": {"absent": None},
        "listed": [None, "useful"],
        "empty": [],
    }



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


def test_incomplete_sensitive_heading_values_are_never_sent_onward() -> None:
    text = "DOB:\n1990\nPassport\nABCDEFG\nEducation: Synthetic Institute, 2020-09 to 2024-05"
    scrubbed, flags = redact_hard_pii(text)
    assert "1990" not in scrubbed
    assert "ABCDEFG" not in scrubbed
    assert "Education: Synthetic Institute, 2020-09 to 2024-05" in scrubbed
    assert "uncertain_sensitive_content_redacted" in flags


def test_wrapped_sensitive_and_contact_values_stay_local() -> None:
    texts = (
        "D. O. B.: 1990-\n01-02",
        "Year of Birth: 1985",
        "Date of\nBirth: 1992-07-14",
        "Passport number: SYNTHETIC-\nPRIVATE-ID",
        "Candidate facts | Passport: OTHER-\nPASSPORT-CONTINUATION",
        "Candidate facts | Date of\nBirth: 1992-07-14",
    )
    heading = "Professional Experience: Engineer from 2019-05 to 2024-01"
    for private in texts:
        scrubbed = extract_and_scrub_local_pii(f"Test Example\n{private}\n{heading}")
        assert scrubbed.llm_safe_text == f"Test Example\n{PLACEHOLDER_HARD_PII}\n{heading}"
        assert "hard_pii_redacted" in scrubbed.sensitivity_flags

    phone = "+44 20 7946 0958"
    for address in ("Address: 123 Sample Street", "Address:\n123 Sample Street", "123 Sample Street"):
        contact = f"{address}\nUnit 5\nFixture City ON A1A 1A1 Canada\n{phone}\n"
        scrubbed = extract_and_scrub_local_pii(f"Test Example\n{contact}{heading}")
        assert (scrubbed.street, scrubbed.unit) == ("123 Sample Street", "5")
        assert (scrubbed.city, scrubbed.region, scrubbed.postal_code, scrubbed.country) == (
            "Fixture City", "ON", "A1A 1A1", "Canada",
        )
        assert scrubbed.phone_number == phone
        assert scrubbed.llm_safe_text == "Test Example\n" + (PLACEHOLDER_CONTACT + "\n") * 4 + heading


def test_inline_hard_pii_lines_still_scrub_contact_and_address_pii() -> None:
    email_text = "Test Example\nEmail: a@example.invalid | 987-65-4321\nExperience\nEngineer"
    email_result = extract_and_scrub_local_pii(email_text)
    assert "a@example.invalid" not in email_result.llm_safe_text
    assert "987-65-4321" not in email_result.llm_safe_text
    assert PLACEHOLDER_HARD_PII in email_result.llm_safe_text
    assert PLACEHOLDER_CONTACT in email_result.llm_safe_text
    assert email_result.email == "a@example.invalid"
    assert PLACEHOLDER_HARD_PII not in repr(email_result).replace(email_result.llm_safe_text, "")
    assert "Experience\nEngineer" in email_result.llm_safe_text

    street_text = "Test Example\n123 Sample Street 123456789\nExperience\nEngineer"
    street_result = extract_and_scrub_local_pii(street_text)
    assert "123 Sample Street" not in street_result.llm_safe_text
    assert "123456789" not in street_result.llm_safe_text
    assert PLACEHOLDER_HARD_PII in street_result.llm_safe_text
    assert PLACEHOLDER_CONTACT in street_result.llm_safe_text
    assert street_result.street == "123 Sample Street"
    assert "Experience\nEngineer" in street_result.llm_safe_text

    assert sanitize_redacted_values(f"{PLACEHOLDER_HARD_PII} a@example.invalid") is None
    cleaned = sanitize_redacted_values(f"Worked with {PLACEHOLDER_HARD_PII} a@example.invalid")
    assert isinstance(cleaned, str) and "a@example.invalid" not in cleaned


def test_midline_colon_sensitive_labels_redact_wrapped_next_line_values() -> None:
    dob_text = "Candidate facts | Date of Birth:\nJuly 14, 1992\nExperience\nEngineer"
    dob_scrubbed = extract_and_scrub_local_pii(dob_text)
    assert "July 14, 1992" not in dob_scrubbed.llm_safe_text
    assert "Experience\nEngineer" in dob_scrubbed.llm_safe_text
    assert PLACEHOLDER_HARD_PII in dob_scrubbed.llm_safe_text
    assert "hard_pii_redacted" in dob_scrubbed.sensitivity_flags

    passport_text = "Candidate facts | Passport:\nSYNTHETIC-PASSPORT-ID\nSkills\nPython"
    passport_scrubbed = extract_and_scrub_local_pii(passport_text)
    assert "SYNTHETIC-PASSPORT-ID" not in passport_scrubbed.llm_safe_text
    assert "Skills\nPython" in passport_scrubbed.llm_safe_text
    assert PLACEHOLDER_HARD_PII in passport_scrubbed.llm_safe_text
    assert "hard_pii_redacted" in passport_scrubbed.sensitivity_flags


def test_inline_resume_headings_scrub_pii_while_preserving_legitimate_text() -> None:
    legitimate = (
        "Experience: Synthetic engineer 2020-01 to 2023-12.",
        "Professional Experience: Engineer from 2019-05 to 2024-01",
        "Summary: Built distributed APIs",
    )
    for line in legitimate:
        extracted = extract_and_scrub_local_pii(line)
        assert extracted.llm_safe_text == line
        assert sanitize_redacted_values(line) == line

    inline_cases = (
        ("Contact: a@example.invalid | +1 (416) 555-0100", {"a@example.invalid", "+1 (416) 555-0100"}, None),
        ("Contact: 123 Sample Street", {"123 Sample Street"}, None),
        ("Contact: a@example.invalid | 123 Sample Street", {"a@example.invalid", "123 Sample Street"}, None),
        ("Contact: Faketown, ON A1A 1A1, Canada", {"Faketown, ON A1A 1A1, Canada"}, None),
        (
            "Contact: a@example.invalid | 123 Sample Street | Faketown, ON A1A 1A1, Canada",
            {"a@example.invalid", "123 Sample Street", "Faketown, ON A1A 1A1, Canada"},
            None,
        ),
        ("Contact: Email: a@example.invalid", {"a@example.invalid"}, None),
        ("Contact: a@example.invalid", {"a@example.invalid"}, None),
        ("Summary: Email a@example.invalid", {"a@example.invalid"}, "Summary: Email"),
        ("Summary: Built APIs. Email a@example.invalid", {"a@example.invalid"}, "Summary: Built APIs. Email"),
    )
    for raw, secrets, expected_sanitized in inline_cases:
        extracted = extract_and_scrub_local_pii(raw)
        for secret in secrets:
            assert secret not in extracted.llm_safe_text
        assert sanitize_redacted_values(raw) == expected_sanitized

    mixed = extract_and_scrub_local_pii("Contact: Jane Example | 123 Sample Street | a@example.invalid")
    assert "123 Sample Street" not in mixed.llm_safe_text
    assert "a@example.invalid" not in mixed.llm_safe_text
    assert "Jane Example" in mixed.llm_safe_text
    assert mixed.street == "123 Sample Street"
    assert mixed.email == "a@example.invalid"
    sanitized_mixed = sanitize_redacted_values("Contact: Jane Example | 123 Sample Street | a@example.invalid")
    assert isinstance(sanitized_mixed, str)
    assert "Jane Example" in sanitized_mixed
    assert "123 Sample Street" not in sanitized_mixed
    assert "a@example.invalid" not in sanitized_mixed

    wrapped_heading = extract_and_scrub_local_pii(
        "Contact: 123 Sample Street\nUnit 5\nFaketown, ON\nExperience: Built APIs"
    )
    assert wrapped_heading.street == "123 Sample Street"
    assert wrapped_heading.unit == "5"
    assert (wrapped_heading.city, wrapped_heading.region) == ("Faketown", "ON")
    assert "Unit 5" not in wrapped_heading.llm_safe_text
    assert "Faketown, ON" not in wrapped_heading.llm_safe_text
    assert "Experience: Built APIs" in wrapped_heading.llm_safe_text

    labeled_wrapped = extract_and_scrub_local_pii(
        "Contact: Address:\n123 Sample Street\nUnit 5\nFaketown, ON\nExperience: Built APIs"
    )
    assert labeled_wrapped.street == "123 Sample Street"
    assert labeled_wrapped.unit == "5"
    assert (labeled_wrapped.city, labeled_wrapped.region) == ("Faketown", "ON")
    assert "123 Sample Street" not in labeled_wrapped.llm_safe_text
    assert "Faketown, ON" not in labeled_wrapped.llm_safe_text
    assert "Experience: Built APIs" in labeled_wrapped.llm_safe_text


def test_hard_pii_placeholders_and_midline_labels_do_not_bypass_address_or_contact_scrubbing() -> None:
    block_with_hard = extract_and_scrub_local_pii(
        "123 Sample Street\n987-65-4321\nFaketown, ON\nA1A 1A1\n\nFaketown, ON\n"
    )
    assert "123 Sample Street" not in block_with_hard.llm_safe_text
    assert "987-65-4321" not in block_with_hard.llm_safe_text
    assert "A1A 1A1" not in block_with_hard.llm_safe_text
    assert block_with_hard.llm_safe_text.count("Faketown, ON") == 1
    assert block_with_hard.llm_safe_text.endswith("\n\nFaketown, ON\n")

    indented_block = extract_and_scrub_local_pii("123 Sample Street\nDOB: 1990-01-01\n  Suite B\nExperience\nEngineer")
    assert "1990-01-01" not in indented_block.llm_safe_text
    assert "Suite B" not in indented_block.llm_safe_text
    assert "Experience\nEngineer" in indented_block.llm_safe_text

    two_line_cases = (
        (
            "Address:\n123 Sample Street | 987-65-4321",
            {"123 Sample Street", "987-65-4321"},
            "street",
            "123 Sample Street",
        ),
        ("Location:\nFaketown, ON | 987-65-4321", {"Faketown, ON", "987-65-4321"}, "city", "Faketown"),
        ("987-65-4321 | City:\nFaketown", {"987-65-4321", "Faketown"}, "city", "Faketown"),
        ("Address:\n987-65-4321\nFaketown, ON", {"987-65-4321", "Faketown, ON"}, "street", "Faketown, ON"),
    )
    for raw, secrets, field, expected in two_line_cases:
        extracted = extract_and_scrub_local_pii(raw)
        for secret in secrets:
            assert secret not in extracted.llm_safe_text
        assert PLACEHOLDER_HARD_PII in extracted.llm_safe_text
        assert PLACEHOLDER_CONTACT in extracted.llm_safe_text
        assert getattr(extracted, field) == expected

    combined_cases = (
        ("a@example.invalid | 123 Sample Street", {"a@example.invalid", "123 Sample Street"}),
        ("a@example.invalid | Address: 123 Sample Street", {"a@example.invalid", "123 Sample Street"}),
        ("+1 (416) 555-0100 | Faketown, ON A1A 1A1, Canada", {"416", "Faketown", "A1A 1A1"}),
        ("123 Sample Street\nFaketown, ON | +1 (416) 555-0100", {"123 Sample Street", "Faketown, ON", "416"}),
        ("123 Sample Street\nA1A 1A1 | a@example.invalid", {"123 Sample Street", "A1A 1A1", "a@example.invalid"}),
    )
    for raw, secrets in combined_cases:
        extracted = extract_and_scrub_local_pii(raw)
        for secret in secrets:
            assert secret not in extracted.llm_safe_text
        assert sanitize_redacted_values(raw) is None

    midline_eol = extract_and_scrub_local_pii("Candidate facts | Date of Birth\nJuly 14, 1992\nExperience\nEngineer")
    assert "July 14, 1992" not in midline_eol.llm_safe_text
    assert PLACEHOLDER_HARD_PII in midline_eol.llm_safe_text
    assert "Experience\nEngineer" in midline_eol.llm_safe_text


def test_wrapped_midline_hard_pii_lookahead_redacts_following_value_lines() -> None:
    dob = extract_and_scrub_local_pii("Candidate facts | Date of\nBirth\nJuly 14, 1992\nExperience\nEngineer")
    assert "Birth" not in dob.llm_safe_text
    assert "July 14, 1992" not in dob.llm_safe_text
    assert PLACEHOLDER_HARD_PII in dob.llm_safe_text
    assert "Experience\nEngineer" in dob.llm_safe_text
    assert "hard_pii_redacted" in dob.sensitivity_flags

    clearance = extract_and_scrub_local_pii("Candidate facts | Security\nClearance\nTop Secret\nSkills\nPython")
    assert "Clearance" not in clearance.llm_safe_text
    assert "Top Secret" not in clearance.llm_safe_text
    assert PLACEHOLDER_HARD_PII in clearance.llm_safe_text
    assert "Skills\nPython" in clearance.llm_safe_text
    assert "hard_pii_redacted" in clearance.sensitivity_flags

    three_line = extract_and_scrub_local_pii("Candidate facts | Date\nof\nBirth\nJuly 14, 1992\nExperience\nEngineer")
    assert "Birth" not in three_line.llm_safe_text
    assert "July 14, 1992" not in three_line.llm_safe_text
    assert PLACEHOLDER_HARD_PII in three_line.llm_safe_text
    assert "Experience\nEngineer" in three_line.llm_safe_text


def test_bulleted_separated_and_embedded_contact_headings_scrub_pii() -> None:
    bullet_street = extract_and_scrub_local_pii("- Contact: 123 Sample Street")
    assert "123 Sample Street" not in bullet_street.llm_safe_text
    assert bullet_street.street == "123 Sample Street"
    assert sanitize_redacted_values("- Contact: 123 Sample Street") is None

    bullet_locality = extract_and_scrub_local_pii("• Contact: Faketown, ON A1A 1A1, Canada")
    assert "Faketown" not in bullet_locality.llm_safe_text
    assert "A1A 1A1" not in bullet_locality.llm_safe_text
    assert (bullet_locality.city, bullet_locality.region, bullet_locality.postal_code, bullet_locality.country) == (
        "Faketown", "ON", "A1A 1A1", "Canada",
    )
    assert sanitize_redacted_values("• Contact: Faketown, ON A1A 1A1, Canada") is None

    dash_street = extract_and_scrub_local_pii("Contact: - 123 Sample Street")
    assert "123 Sample Street" not in dash_street.llm_safe_text
    assert dash_street.street == "123 Sample Street"
    assert sanitize_redacted_values("Contact: - 123 Sample Street") is None

    embedded = extract_and_scrub_local_pii("Jane Example | Contact: 123 Sample Street")
    assert "123 Sample Street" not in embedded.llm_safe_text
    assert "Jane Example" in embedded.llm_safe_text
    assert embedded.street == "123 Sample Street"
    sanitized_embedded = sanitize_redacted_values("Jane Example | Contact: 123 Sample Street")
    assert isinstance(sanitized_embedded, str)
    assert "Jane Example" in sanitized_embedded
    assert "123 Sample Street" not in sanitized_embedded

    for safe_line in ("- Experience: Built distributed APIs", "Jane Example | Summary: Built APIs"):
        assert extract_and_scrub_local_pii(safe_line).llm_safe_text == safe_line
        assert sanitize_redacted_values(safe_line) == safe_line

    assert sanitize_redacted_values("Jane Example | Summary: Email a@example.invalid") == (
        "Jane Example | Summary: Email"
    )


def test_two_line_contact_continuations_with_inline_email_or_phone_scrub_next_line() -> None:
    addr = extract_and_scrub_local_pii("a@example.invalid | Address:\nFaketown, ON")
    assert "a@example.invalid" not in addr.llm_safe_text
    assert "Faketown, ON" not in addr.llm_safe_text
    assert addr.email == "a@example.invalid"
    assert addr.street == "Faketown, ON"
    assert sanitize_redacted_values("a@example.invalid | Address:\nFaketown, ON") is None

    city = extract_and_scrub_local_pii("+1 (416) 555-0100 | City:\nFaketown")
    assert "416" not in city.llm_safe_text
    assert "Faketown" not in city.llm_safe_text
    assert city.phone_number == "+1 (416) 555-0100"
    assert city.city == "Faketown"
    assert sanitize_redacted_values("+1 (416) 555-0100 | City:\nFaketown") is None

    heading_loc = extract_and_scrub_local_pii("Contact: a@example.invalid | Location:\nFaketown, ON")
    assert "a@example.invalid" not in heading_loc.llm_safe_text
    assert "Faketown, ON" not in heading_loc.llm_safe_text
    assert heading_loc.email == "a@example.invalid"
    assert (heading_loc.city, heading_loc.region) == ("Faketown", "ON")
    assert sanitize_redacted_values("Contact: a@example.invalid | Location:\nFaketown, ON") is None

    with_prefix = extract_and_scrub_local_pii("Jane Example | a@example.invalid | City:\nFaketown")
    assert "a@example.invalid" not in with_prefix.llm_safe_text
    assert "Faketown" not in with_prefix.llm_safe_text
    assert "Jane Example" in with_prefix.llm_safe_text
    assert PLACEHOLDER_CONTACT in with_prefix.llm_safe_text
    assert with_prefix.email == "a@example.invalid"
    assert with_prefix.city == "Faketown"


def test_wrapped_midline_hard_pii_inline_value_and_long_prefix_redact_cleanly() -> None:
    inline_cases = (
        (
            "Candidate facts | Date of\nBirth 1992-07-14\nExperience\nEngineer",
            {"Birth", "1992-07-14"},
            "Experience\nEngineer",
        ),
        (
            "Candidate facts | Date of\nBirth - July 14, 1992\nExperience\nEngineer",
            {"Birth", "July 14, 1992"},
            "Experience\nEngineer",
        ),
        (
            "Candidate facts | Security\nClearance Top Secret\nSkills\nPython",
            {"Clearance", "Top Secret"},
            "Skills\nPython",
        ),
        (
            f"{'Background notes ' * 5}| Date of\nBirth 1992-07-14\nExperience\nEngineer",
            {"Birth", "1992-07-14"},
            "Experience\nEngineer",
        ),
        (
            "Candidate facts | Date of\nBirth 1992-07-14\nBuilt distributed APIs",
            {"Birth", "1992-07-14"},
            "Built distributed APIs",
        ),
    )
    for raw, secrets, expected_kept in inline_cases:
        extracted = extract_and_scrub_local_pii(raw)
        for secret in secrets:
            assert secret not in extracted.llm_safe_text
        assert PLACEHOLDER_HARD_PII in extracted.llm_safe_text
        assert expected_kept in extracted.llm_safe_text
        assert "hard_pii_redacted" in extracted.sensitivity_flags
        assert sanitize_redacted_values(raw) == expected_kept

    long_wrapped_multiline = f"{'Background notes ' * 5}| Date of\nBirth\nJuly 14, 1992\nExperience\nEngineer"
    multiline_extracted = extract_and_scrub_local_pii(long_wrapped_multiline)
    assert "Birth" not in multiline_extracted.llm_safe_text
    assert "July 14, 1992" not in multiline_extracted.llm_safe_text
    assert PLACEHOLDER_HARD_PII in multiline_extracted.llm_safe_text
    assert "Experience\nEngineer" in multiline_extracted.llm_safe_text


def test_two_line_contact_continuations_with_trailing_inline_contact_scrub_next_line() -> None:
    addr = extract_and_scrub_local_pii("a@example.invalid | Address: | +1 (416) 555-0100\nFaketown, ON")
    assert "a@example.invalid" not in addr.llm_safe_text
    assert "416" not in addr.llm_safe_text
    assert "Faketown, ON" not in addr.llm_safe_text
    assert PLACEHOLDER_CONTACT in addr.llm_safe_text
    assert addr.email == "a@example.invalid"
    assert addr.phone_number == "+1 (416) 555-0100"
    assert addr.street == "Faketown, ON"
    assert sanitize_redacted_values("a@example.invalid | Address: | +1 (416) 555-0100\nFaketown, ON") is None

    prefixed = extract_and_scrub_local_pii("Jane Example | Address: | a@example.invalid\nFaketown, ON")
    assert "a@example.invalid" not in prefixed.llm_safe_text
    assert "Faketown, ON" not in prefixed.llm_safe_text
    assert "Jane Example" in prefixed.llm_safe_text
    assert PLACEHOLDER_CONTACT in prefixed.llm_safe_text
    assert prefixed.email == "a@example.invalid"
    assert prefixed.street == "Faketown, ON"
    sanitized_prefixed = sanitize_redacted_values("Jane Example | Address: | a@example.invalid\nFaketown, ON")
    assert isinstance(sanitized_prefixed, str)
    assert "Jane Example" in sanitized_prefixed
    assert "a@example.invalid" not in sanitized_prefixed
    assert "Faketown, ON" not in sanitized_prefixed

    loc = extract_and_scrub_local_pii("Contact: a@example.invalid | Location: | +1 (416) 555-0100\nFaketown, ON")
    assert "a@example.invalid" not in loc.llm_safe_text
    assert "416" not in loc.llm_safe_text
    assert "Faketown, ON" not in loc.llm_safe_text
    assert PLACEHOLDER_CONTACT in loc.llm_safe_text
    assert loc.email == "a@example.invalid"
    assert loc.phone_number == "+1 (416) 555-0100"
    assert (loc.city, loc.region) == ("Faketown", "ON")
    assert sanitize_redacted_values("Contact: a@example.invalid | Location: | +1 (416) 555-0100\nFaketown, ON") is None


def test_contact_heading_scopes_scrub_city_region_and_postal_without_leaking_prose() -> None:
    for raw in ("Contact: Faketown, ON", "- Contact: Faketown, ON"):
        extracted = extract_and_scrub_local_pii(raw)
        assert "Faketown, ON" not in extracted.llm_safe_text
        assert (extracted.city, extracted.region) == ("Faketown", "ON")
        assert sanitize_redacted_values(raw) is None

    for raw in ("Jane Example | Contact: Faketown, ON", "Contact: Jane Example | Faketown, ON"):
        extracted = extract_and_scrub_local_pii(raw)
        assert "Faketown, ON" not in extracted.llm_safe_text
        assert "Jane Example" in extracted.llm_safe_text
        assert (extracted.city, extracted.region) == ("Faketown", "ON")
        sanitized = sanitize_redacted_values(raw)
        assert isinstance(sanitized, str)
        assert "Jane Example" in sanitized
        assert "Faketown, ON" not in sanitized

    postal = extract_and_scrub_local_pii("Contact: A1A 1A1")
    assert "A1A 1A1" not in postal.llm_safe_text
    assert postal.postal_code == "A1A 1A1"
    assert sanitize_redacted_values("Contact: A1A 1A1") is None

    assert extract_and_scrub_local_pii("Experience: Faketown, ON").llm_safe_text == "Experience: Faketown, ON"
    prose = extract_and_scrub_local_pii("Contact: Jane Example\n  Built distributed APIs")
    assert prose.llm_safe_text == "Contact: Jane Example\n  Built distributed APIs"


def test_markdown_emphasis_contact_and_address_values_are_scrubbed() -> None:
    for raw in ("- Contact: **123 Sample Street**", "**123 Sample Street**"):
        extracted = extract_and_scrub_local_pii(raw)
        assert "123 Sample Street" not in extracted.llm_safe_text
        assert extracted.street == "123 Sample Street"
        assert sanitize_redacted_values(raw) is None

    block = "__123 Sample Street__\n*Unit 5*\n**Faketown, ON**\n_A1A 1A1_"
    block_extracted = extract_and_scrub_local_pii(block)
    for secret in ("123 Sample Street", "Unit 5", "Faketown, ON", "A1A 1A1"):
        assert secret not in block_extracted.llm_safe_text
    assert (block_extracted.street, block_extracted.unit) == ("123 Sample Street", "5")
    assert (block_extracted.city, block_extracted.region, block_extracted.postal_code) == (
        "Faketown", "ON", "A1A 1A1",
    )
    assert sanitize_redacted_values(block) is None
    assert extract_and_scrub_local_pii("**Built distributed APIs**").llm_safe_text == "**Built distributed APIs**"


def test_schemeless_urls_preserved_while_standalone_identifiers_redacted() -> None:
    urls = ["linkedin.com/in/example-name-123", "github.com/example-416", "example-portfolio.vercel.app"]
    text = "Maya Example\n" + "\n".join(urls) + "\nReference 123456789\nPhone: 416-555-0199\nSkills\nPython\n"
    safe = extract_and_scrub_local_pii(text).llm_safe_text
    assert all(url in safe for url in urls)
    assert "Reference 123456789" not in safe
    assert "Phone: 416-555-0199" not in safe
    assert PLACEHOLDER_HARD_PII in safe and PLACEHOLDER_CONTACT in safe


def test_url_numeric_components_are_scrubbed_but_profile_slugs_survive() -> None:
    text = ("Reference.No/123456789\nexample.org?ref=4165550199\n"
            "linkedin.com/in/example-name-123\nexample.org?view=portfolio\n"
            "https://reference.invalid/987654321.\n")
    safe = extract_and_scrub_local_pii(text).llm_safe_text
    assert "123456789" not in safe
    assert "4165550199" not in safe
    assert "987654321" not in safe
    assert "linkedin.com/in/example-name-123" in safe
    assert "example.org?view=portfolio" in safe


def test_url_embedded_and_encoded_numeric_identifiers_are_scrubbed() -> None:
    source = ("https://example.org/123456789\nhttps://example.org/profile?call=4165550199\n"
              "https://example.org/ref-123%2D45%2D6789\nlinkedin.com/in/example-name-987")
    safe = extract_and_scrub_local_pii(source).llm_safe_text
    assert "123456789" not in safe
    assert "4165550199" not in safe
    assert "123%2D45%2D6789" not in safe
    assert "linkedin.com/in/example-name-987" in safe


def test_url_decoded_hard_pii_and_international_phone_are_scrubbed() -> None:
    source = ("example.org/call-+12345678\nexample.org/ref-123%E2%80%9045%E2%80%906789\n"
              "example.org?%64%6F%62=1990-01-01\nlinkedin.com/in/example-name-123")
    safe = extract_and_scrub_local_pii(source).llm_safe_text
    assert "call-+12345678" not in safe
    assert "123%E2%80%9045%E2%80%906789" not in safe
    assert "%64%6F%62=1990-01-01" not in safe
    assert "linkedin.com/in/example-name-123" in safe


def test_form_encoded_labels_and_encoded_emails_are_scrubbed_from_urls() -> None:
    source = ("example.org?date+of+birth=1990-01-01\n"
              "example.org/contact/fixture%40example.invalid\n"
              "example.org/call-+12345678\nexample.org?view=software+engineer")
    safe = extract_and_scrub_local_pii(source).llm_safe_text
    assert "date+of+birth" not in safe
    assert "fixture%40example.invalid" not in safe
    assert "+12345678" not in safe
    assert "example.org?view=software+engineer" in safe


def test_form_encoded_url_numbers_are_scrubbed() -> None:
    source = ("example.org?ref=123+45+6789\nexample.org?call=416+555+0199\n"
              "example.org/call-+12345678\nexample.org?view=software+engineer")
    safe = extract_and_scrub_local_pii(source).llm_safe_text
    assert "123+45+6789" not in safe
    assert "416+555+0199" not in safe
    assert "+12345678" not in safe
    assert "example.org?view=software+engineer" in safe


@pytest.mark.parametrize("label", ["date-of-birth", "date%20of%20birth", "date+of+birth"])
def test_sensitive_url_label_does_not_expose_wrapped_value(label: str) -> None:
    source = f"https://example.org/{label}\n1990-01-02\nSkills\nPython\nexample.org/profile"
    safe = extract_and_scrub_local_pii(source).llm_safe_text
    assert "date-of-birth" not in safe
    assert "1990-01-02" not in safe
    assert PLACEHOLDER_HARD_PII in safe
    assert "Skills\nPython" in safe
    assert "example.org/profile" in safe


@pytest.mark.parametrize("label", ["date%20of%20birth=", "date+of+birth=", "date%20of%20birth%3D"])
def test_url_query_assignment_label_does_not_expose_wrapped_value(label: str) -> None:
    source = f"https://example.org/?{label}\n1990-01-02\nSkills\nPython\nexample.org/profile"
    safe = extract_and_scrub_local_pii(source).llm_safe_text
    assert label not in safe
    assert "1990-01-02" not in safe
    assert PLACEHOLDER_HARD_PII in safe
    assert "Skills\nPython" in safe
    assert "example.org/profile" in safe


def test_local_pii_retains_benign_at_query_url_while_redacting_email() -> None:
    source = "Contact: user@example.org\nPortfolio: example.org?view=@demo\nSkills\nPython\n"
    local = extract_and_scrub_local_pii(source)
    assert local.email == "user@example.org"
    assert "user@example.org" not in local.llm_safe_text
    assert PLACEHOLDER_CONTACT in local.llm_safe_text
    assert "example.org?view=@demo" in local.llm_safe_text


def test_linkedin_alphabetic_slug_with_long_digits_survives_without_flags() -> None:
    profile_url = "https://www.linkedin.com/in/jane-doe-123456789"
    local = extract_and_scrub_local_pii(f"Maya Lin\n{profile_url}\nSkills\nPython\n")
    assert profile_url in local.llm_safe_text
    assert local.sensitivity_flags == ()

    bare = extract_and_scrub_local_pii("Maya Lin\nlinkedin.com/in/jane-doe-9876543210\nSkills\nPython\n")
    assert "linkedin.com/in/jane-doe-9876543210" in bare.llm_safe_text
    assert bare.sensitivity_flags == ()


def test_numeric_only_linkedin_and_query_fragment_identifiers_stay_redacted() -> None:
    for url in (
        "https://www.linkedin.com/in/123456789",
        "https://example.org/profile?id=123456789",
        "https://example.org/profile#id=123456789",
    ):
        local = extract_and_scrub_local_pii(f"Maya Lin\n{url}\nSkills\nPython\n")
        assert "123456789" not in local.llm_safe_text
        assert PLACEHOLDER_HARD_PII in local.llm_safe_text
        assert "hard_pii_redacted" in local.sensitivity_flags
        assert "uncertain_sensitive_content_redacted" in local.sensitivity_flags


def test_recognize_country_name_recognizes_full_names_and_rejects_noise() -> None:
    assert recognize_country_name("Canada") == "Canada"
    assert recognize_country_name("NotACountry") is None
    assert recognize_country_name("ON") is None


def test_formatted_numeric_id_and_numeric_filename_extension_stay_redacted() -> None:
    for url in (
        "https://example.org/in/jane-123.456.789",
        "https://example.org/users/123456789.json",
        "https://example.org/resumes/123456789.pdf",
    ):
        local = extract_and_scrub_local_pii(f"Maya Lin\n{url}\nSkills\nPython\n")
        assert PLACEHOLDER_HARD_PII in local.llm_safe_text
        assert "hard_pii_redacted" in local.sensitivity_flags


def test_url_numeric_authorities_are_redacted() -> None:
    for url in ("https://account123456789.example.com/profile", "account123456789.example.com/profile"):
        result = extract_and_scrub_local_pii(f"Synthetic Candidate\n{url}\nSkills\nPython\n")
        assert url not in result.llm_safe_text
        assert "123456789" not in result.llm_safe_text


def test_encoded_slash_in_url_authority_does_not_exempt_numeric_identifier() -> None:
    for url in (
        "https://profile.example.invalid%2Fslug123456789",
        "profile.example.invalid%2Fslug123456789",
        "https://profile.example.invalid%252Fslug123456789/path",
    ):
        result = extract_and_scrub_local_pii(f"Synthetic Candidate\n{url}\nSkills\nPython\n")
        assert "123456789" not in result.llm_safe_text
        assert PLACEHOLDER_HARD_PII in result.llm_safe_text


def test_encoded_path_parameter_identifiers_are_redacted() -> None:
    for url in (
        "https://example.org/path/key%3D123456789",
        "https://example.org/path/key%3D123456789%26name",
        "https://example.org/path/key%253D123456789%2526name",
    ):
        local = extract_and_scrub_local_pii(f"Synthetic Candidate\n{url}\nSkills\nPython\n")
        assert "123456789" not in local.llm_safe_text
        assert PLACEHOLDER_HARD_PII in local.llm_safe_text


@pytest.mark.parametrize(
    "line",
    [
        "88 Placeholder Crescent, Unit 1407, Toronto, ON M5V 0Z9",
        "88 Placeholder Crescent, Toronto, ON M5V 0Z9",
        "88 Placeholder Street, Unit 1407, Toronto, ON M5V 0Z9",
        "88 Placeholder Terrace Apt 9, Toronto, ON M5V 0Z9",
        "88 Placeholder Place, Toronto, ON M5V 0Z9",
    ],
)
def test_a_canadian_address_is_redacted_and_read_into_city_and_region(line: str) -> None:
    found = extract_and_scrub_local_pii(f"Summary\nDeveloper.\n\nContact\n{line}\n")
    assert "Placeholder" not in found.llm_safe_text and "M5V" not in found.llm_safe_text
    assert (found.city, found.region, found.postal_code) == ("Toronto", "ON", "M5V 0Z9")
