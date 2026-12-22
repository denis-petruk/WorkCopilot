"""Name fields come from the confirmed profile; a model never invents a name (live Greenhouse "Preferred Name")."""

from __future__ import annotations

import pytest

from job_automation.forms.domain.fill import askable, expected
from job_automation.forms.domain.page import FormField
from tests.support.sample_data import build_candidate, sample_forms_candidate


def _field(label: str) -> FormField:
    return FormField(id="f", label=label, kind="text", required=True)


@pytest.mark.parametrize("label", ["Preferred Name", "Preferred name*", "Preferred First Name"])
def test_preferred_name_is_the_confirmed_first_name(label: str) -> None:
    candidate = build_candidate(sample_forms_candidate())
    assert candidate.personal_info.first_name
    assert expected(candidate, _field(label)) == candidate.personal_info.first_name


@pytest.mark.parametrize("label", ["Preferred Name", "Name Pronunciation", "Nickname", "Your name"])
def test_a_name_field_is_never_sent_to_the_model(label: str) -> None:
    assert not askable(_field(label))


def test_other_text_fields_stay_askable() -> None:
    assert askable(_field("Why do you want to join?"))


@pytest.mark.parametrize("label", ["Preferred Name", "Name Pronunciation", "Nickname"])
def test_the_tool_loop_never_offers_a_name_field_as_editable(label: str) -> None:
    from job_automation.forms.domain.fill import is_non_legal_model_target

    candidate = build_candidate(sample_forms_candidate())
    assert not is_non_legal_model_target(FormField(id="f", label=label, kind="text"), candidate)


@pytest.mark.parametrize("label", ["Current Company", "Company name", "Name of your school"])
def test_a_company_or_school_name_is_a_fact_for_the_owner_not_a_person_name(label: str) -> None:
    from job_automation.forms.domain.fill import is_non_legal_model_target, is_person_name

    candidate = build_candidate(sample_forms_candidate())
    assert not is_person_name(label)
    assert not is_non_legal_model_target(FormField(id="f", label=label, kind="text"), candidate)


def test_a_pronunciation_field_is_not_filled_with_the_name() -> None:
    candidate = build_candidate(sample_forms_candidate())
    assert expected(candidate, _field("Preferred Name Pronunciation")) is None
    assert not askable(_field("Preferred Name Pronunciation"))


@pytest.mark.parametrize("label", ["Candidate name", "Applicant's name"])
def test_candidate_and_applicant_names_are_person_names(label: str) -> None:
    assert not askable(_field(label))
