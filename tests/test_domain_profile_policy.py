"""Phase 4-5: profile policy fields, persistence rules, retry policy, and deterministic answers."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from domain.application import (
    FormField,
    FormFillOutcome,
    FormFillPlan,
    ProfileFieldPrompt,
    RetryPolicy,
    resolve_deterministic_field,
)
from domain.candidate import Candidate, CandidateDemographics, LearnedFieldAnswer, WorkAuthorization
from domain.job import Job


def _candidate(**updates: object) -> Candidate:
    values: dict[str, object] = {"first_name": "Alex", "last_name": "Example"}
    values.update(updates)
    return Candidate.model_validate(values)


def _prompt(key: str, label: str, *, field_type: str = "radio", country: str | None = None) -> ProfileFieldPrompt:
    return ProfileFieldPrompt.model_validate(
        {"key": key, "selector": "#field", "label": label, "field_type": field_type, "country_code": country}
    )


def test_profile_policy_defaults() -> None:
    candidate = _candidate()
    assert candidate.referrals == {}
    assert candidate.current_obligations == []
    assert candidate.background_check_willingness == "yes"
    assert candidate.demographics == CandidateDemographics()


def test_explicit_work_authorization_and_eeo_persist() -> None:
    candidate = _candidate()
    authorized = candidate.apply_single_answer(
        _prompt("work_authorization_ca", "Are you legally authorized to work in Canada?"), "yes"
    )
    assert authorized.work_auth_for("CA") == WorkAuthorization(country_code="CA", authorized=True)
    with_gender = authorized.apply_single_answer(_prompt("gender", "Gender"), "Woman")
    assert with_gender.demographics.gender == "Woman"


def test_auto_eeo_decline_is_learned_not_a_fact() -> None:
    candidate = _candidate()
    updated = candidate.apply_single_answer(_prompt("race_ethnicity", "Race / Ethnicity"), "Prefer not to say")
    assert updated.demographics.race_ethnicity is None
    assert updated.learned_answers["race_ethnicity"].value == "Prefer not to say"


@pytest.mark.parametrize(
    "prompt",
    [
        _prompt("ssn", "Social Security Number"),
        _prompt("criminal_history", "Have you ever been convicted of a felony?"),
        _prompt("dob", "Date of birth"),
    ],
)
def test_hard_pii_answers_are_never_persisted(prompt: ProfileFieldPrompt) -> None:
    candidate = _candidate()
    with pytest.raises(ValueError):
        candidate.apply_single_answer(prompt, "No")


def test_candidate_json_round_trip_keeps_policy_fields() -> None:
    candidate = _candidate(
        referrals={"cedar labs": "Sam Rivera"},
        current_obligations=["30-day non-compete"],
        background_check_willingness="refuse",
    )
    restored = Candidate.model_validate_json(candidate.model_dump_json())
    assert restored.referrals == {"cedar labs": "Sam Rivera"}
    assert restored.current_obligations == ["30-day non-compete"]
    assert restored.background_check_willingness == "refuse"


def test_retry_policy_defaults_and_frozen() -> None:
    policy = RetryPolicy()
    assert policy.max_attempts == 3
    assert policy.backoff_ms == (0, 400, 900)
    assert policy.expand_repeaters_from == 2
    assert policy.advance_step_from == 3
    with pytest.raises(ValidationError):
        policy.max_attempts = 4  # type: ignore[misc]


@pytest.mark.parametrize("attempts", [0, 4])
def test_form_fill_outcome_attempt_bounds(attempts: int) -> None:
    from domain.application import ApplicationRecord

    with pytest.raises(ValidationError):
        FormFillOutcome(
            record=ApplicationRecord(job_url="https://example.test/job", company="Example", title="Analyst"),
            attempts=attempts,
        )


def test_learned_answer_beats_policy() -> None:
    candidate = _candidate(
        learned_answers={
            "employee_referral": LearnedFieldAnswer(
                question_key="employee_referral",
                label="Employee referral?",
                value="No",
                updated_at="2026-01-01T00:00:00Z",
            )
        }
    )
    field = FormField(selector="#ref", label="Employee referral?", field_type="radio", options=["Yes", "No"])
    answer = resolve_deterministic_field(field, candidate)
    assert answer.value == "No"
    assert answer.reason == "learned_answer"


def test_referral_defaults_to_no_and_labels_the_default() -> None:
    candidate = _candidate()
    job = Job(title="Analyst", company="Cedar Labs")
    field = FormField(
        selector="#ref", label="Were you referred by an employee?", field_type="radio", options=["Yes", "No"]
    )
    answer = resolve_deterministic_field(field, candidate, job)
    assert answer.value == "No"
    assert answer.reason == "profile_default:referral"

    listed = _candidate(referrals={"cedar labs": "Sam Rivera"})
    assert resolve_deterministic_field(field, listed, job).value == "Yes"


def test_obligation_defaults_to_no_and_respects_profile() -> None:
    candidate = _candidate()
    field = FormField(
        selector="#ob", label="Are you subject to a non-compete?", field_type="radio", options=["Yes", "No"]
    )
    answer = resolve_deterministic_field(field, candidate)
    assert answer.value == "No"
    assert answer.reason == "profile_default:obligation"
    assert resolve_deterministic_field(field, _candidate(current_obligations=["non-compete"])).value == "Yes"


@pytest.mark.parametrize(("willingness", "expected"), [("yes", "Yes"), ("refuse", "Decline")])
def test_background_willingness(willingness: str, expected: str) -> None:
    candidate = _candidate(background_check_willingness=willingness)
    field = FormField(
        selector="#bg",
        label="Are you willing to complete a background check?",
        field_type="radio",
        options=["Yes", "No", "Decline"],
    )
    assert resolve_deterministic_field(field, candidate).value == expected


def test_background_refusal_without_decline_is_human() -> None:
    candidate = _candidate(background_check_willingness="refuse")
    field = FormField(
        selector="#bg", label="Willingness to undergo a background check", field_type="radio", options=["Yes", "No"]
    )
    assert resolve_deterministic_field(field, candidate).needs_human is True


@pytest.mark.parametrize(
    "label",
    ["Have you ever been convicted of a crime?", "Social Security Number", "Date of birth", "Credit check consent"],
)
def test_hard_pii_always_needs_human(label: str) -> None:
    field = FormField(selector="#pii", label=label, field_type="text")
    assert resolve_deterministic_field(field, _candidate()).needs_human is True


def test_eeo_missing_returns_none_for_caller_policy() -> None:
    field = FormField(selector="#gender", label="Gender", field_type="select", options=["Woman", "Man", "Decline"])
    assert resolve_deterministic_field(field, _candidate()) is None


def test_plan_defaults_remain_compatible() -> None:
    plan = FormFillPlan()
    assert plan.answers == []
