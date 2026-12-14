"""S34-02 / S34-03: option matching and the answer validator (pure domain)."""

from __future__ import annotations

from dataclasses import dataclass

from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.validate import match_option, validate_answers


@dataclass(frozen=True)
class _Owned:
    value: str | None


def _select(field_id: str, options: tuple[str, ...]) -> FormField:
    return FormField(id=field_id, label=field_id, kind="select", options=options)


def test_match_option_exact_then_unique_prefix() -> None:
    assert match_option(" yes ", ["Yes", "No"]) == "Yes"
    assert match_option("Yes, I", ["Yes, I agree", "No"]) == "Yes, I agree"


def test_match_option_ambiguous_prefix_returns_none() -> None:
    assert match_option("Yes", ["Yes, I agree", "Yes, I do not agree"]) is None


def test_validate_drops_non_option_values() -> None:
    fields = [_select("q1", ("Yes", "No"))]
    result = validate_answers(fields, {"q1": "Maybe"}, {})
    assert result.accepted == {}
    assert result.dropped == ("q1",)


def test_validate_owned_value_wins_and_is_counted_corrected() -> None:
    fields = [_select("q1", ("Yes", "No"))]
    result = validate_answers(fields, {"q1": "No"}, {"q1": _Owned("Yes")})
    assert result.accepted == {"q1": "Yes"}
    assert result.corrected == ("q1",)


def test_validate_owned_none_is_dropped() -> None:
    fields = [_select("q1", ("Yes", "No"))]
    result = validate_answers(fields, {"q1": "Yes"}, {"q1": _Owned(None)})
    assert result.accepted == {}
    assert "q1" in result.dropped
