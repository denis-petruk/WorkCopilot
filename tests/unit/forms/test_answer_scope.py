"""A general question is asked once and reused for every employer; one that names an employer stays with it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.forms.domain.fill import GENERAL, answer_scope, saved_answer
from job_automation.resolve.application.service import ResolveService
from job_automation.resolve.domain.models import Parked
from tests.support.forms_rig import _Rig
from tests.support.sample_data import make_pair

_SALARY = "What are your salary expectations (CAD)? *"
_EMPLOYER = "Maple Circuit Labs Inc."


@pytest.mark.parametrize("label", [
    _SALARY, "Desired salary", "Expected compensation", "What is your notice period?",
    "How did you hear about us?", "How did you hear about this job?", "Are you willing to relocate?",
])  # fmt: skip
def test_general_questions_share_one_answer(label: str) -> None:
    assert answer_scope(_EMPLOYER, label) == GENERAL


@pytest.mark.parametrize("label", [
    "How did you hear about Maple Circuit Labs?", "What salary do you expect at Maple?",
    "Is the salary range for this role acceptable to you?", "Are you willing to relocate to our office?",
    "I certify my salary expectations are accurate.", "Why do you want to work here?",
    "Who referred you to us?", "I agree to relocate.", "Are you legally able to relocate?",
    "Do you have a notice period under a non-compete?", "Do you consent to us keeping your salary expectations?",
    "Will you require sponsorship if you relocate?", "Have you read our privacy notice? We need 2 weeks.",
])  # fmt: skip
def test_other_questions_stay_with_the_employer(label: str) -> None:
    assert answer_scope(_EMPLOYER, label) == _EMPLOYER


def _resolver(rig: _Rig) -> ResolveService:
    def save_profile(profile: Any) -> None:
        rig.candidate = rig.candidate.model_copy(update={"application_profile": profile})

    return ResolveService(
        forms=rig.service, repository=rig.repo, candidate=lambda: rig.candidate, save_profile=save_profile,
        port=None, outcomes=None,  # type: ignore[arg-type]  # neither is used to ask or save
    )  # fmt: skip


def _parked(rig: _Rig, company: str, *questions: str) -> Parked:
    job = rig.job.model_copy(update={
        "job_id": company, "posting": rig.job.posting.model_copy(update={"company": company}),
    })  # fmt: skip
    return Parked(job, make_pair(company), questions)


def test_a_general_question_is_asked_once_and_reaches_every_employer(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    resolver = _resolver(rig)
    both = [_parked(rig, "Example Corp", _SALARY), _parked(rig, "Example Works", _SALARY)]

    [question] = resolver.questions(both)
    assert question["scope"] == GENERAL
    resolver.save_answer(question, "90,000 CAD")

    assert saved_answer(rig.repo.answer, "Example Studio", _SALARY) == "90,000 CAD"
    assert rig.repo.saved_answers() == [(GENERAL, _SALARY.lower(), "90,000 CAD")]
    rig.repo.save_answer(GENERAL, _SALARY, "95,000 CAD")
    assert saved_answer(rig.repo.answer, "Example Corp", _SALARY) == "95,000 CAD"
    rig.repo.forget_answer(GENERAL, _SALARY)
    assert rig.repo.saved_answers() == [] and saved_answer(rig.repo.answer, "Example Corp", _SALARY) is None


def test_a_general_answer_that_did_not_fit_is_asked_for_that_employer_only(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.repo.save_answer(GENERAL, _SALARY, "90,000 CAD")

    [question] = _resolver(rig).questions([_parked(rig, "Example Works", _SALARY)])

    assert question["scope"] == "Example Works"


def test_a_sponsorship_question_is_asked_even_when_the_owner_is_not_authorized(tmp_path: Path) -> None:
    """Known issue 44d-4: the answer is saved for the country instead of parking the form for good."""
    rig = _Rig(tmp_path)
    profile = rig.candidate.application_profile
    refused = profile.work_authorizations[0].model_copy(update={"authorized": False, "requires_sponsorship": None})
    rig.candidate = rig.candidate.model_copy(
        update={"application_profile": profile.model_copy(update={"work_authorizations": [refused]})}
    )
    resolver = _resolver(rig)
    asks = _parked(rig, "Example Corp", "Will you require visa sponsorship to work in Canada?")

    [question] = resolver.questions([asks])
    assert question["label"] == "Will you require visa sponsorship to work in Canada?"
    resolver.save_answer(question, "yes")

    assert rig.candidate.application_profile.work_authorizations[0].requires_sponsorship is True
    assert resolver.questions([asks]) == []
