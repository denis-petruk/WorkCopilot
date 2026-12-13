"""Form fill rules: country code extraction."""

from __future__ import annotations

from job_automation.forms.domain.fill import country_codes


def test_country_codes_ignore_ambiguous_two_letter_tokens() -> None:
    """S09-04"""
    assert country_codes("Authorized to work IN the US? (YES/NO)") == ["US"]
    assert "CA" not in country_codes("Are you authorized to work in California (CA)?")
    assert country_codes("Are you legally authorized to work in Canada?") == ["CA"]
    assert country_codes("Will you require visa sponsorship in Germany?") == ["DE"]
    assert country_codes("Are you legally authorized to work in the United States?") == ["US"]
    assert country_codes("Right to work in the U.K.?") == ["GB"]
