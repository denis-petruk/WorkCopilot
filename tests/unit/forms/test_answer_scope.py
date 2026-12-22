"""How far an owner's answer travels: general ones everywhere, attestations one posting, legal ones asked as put."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from job_automation.forms.domain.fill import GENERAL, answer_scope, choices_of, is_one_time, saved_answer
from job_automation.resolve.domain.models import Parked
from tests.support.forms_rig import _authorization, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage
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


def _parked(rig: _Rig, company: str, *questions: str) -> Parked:
    job = rig.job.model_copy(update={
        "job_id": company, "posting": rig.job.posting.model_copy(update={"company": company}),
    })  # fmt: skip
    return Parked(job, make_pair(company), questions)


def test_a_general_question_is_asked_once_and_reaches_every_employer(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    resolver = rig.resolver()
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

    [question] = rig.resolver().questions([_parked(rig, "Example Works", _SALARY)])

    assert question["scope"] == "Example Works"


def test_a_sponsorship_question_is_asked_even_when_the_owner_is_not_authorized(tmp_path: Path) -> None:
    """Known issue 44d-4: the answer is saved for the country instead of parking the form for good."""
    rig = _Rig(tmp_path)
    profile = rig.candidate.application_profile
    refused = profile.work_authorizations[0].model_copy(update={"authorized": False, "requires_sponsorship": None})
    rig.candidate = rig.candidate.model_copy(
        update={"application_profile": profile.model_copy(update={"work_authorizations": [refused]})}
    )
    resolver = rig.resolver()
    asks = _parked(rig, "Example Corp", "Will you require visa sponsorship to work in Canada?")

    [question] = resolver.questions([asks])
    assert question["label"] == "Will you require visa sponsorship to work in Canada?"
    resolver.save_answer(question, "yes")

    assert rig.candidate.application_profile.work_authorizations[0].requires_sponsorship is True
    assert resolver.questions([asks]) == []


_ATTEST = "I certify this is true."
_ASKED = f"{_ATTEST} — choose one: yes / no"


def _page() -> HtmlPage:
    box = f'<label for="c">{_ATTEST}</label><input id="c" type="checkbox" required>'
    return HtmlPage([_form(box, final=True)])


@pytest.mark.parametrize("label", [
    _ASKED, "I have read the privacy notice", "Do you consent to us storing your data?",
    "By submitting this application you accept our terms", "Privacy Policy — choose one: yes / no",
    "Electronic signature",
])  # fmt: skip
def test_attestations_and_consent_are_recognised(label: str) -> None:
    assert is_one_time(label) and not is_one_time("What are your salary expectations?")
    assert not is_one_time("How did you hear about us?")


@_sync
async def test_a_yes_to_an_attestation_reaches_its_own_posting_only(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.service.answers = rig.repo.answer  # wired this way by `bootstrap`
    other = rig.job.model_copy(update={"job_id": "job-1"})  # the same employer
    await rig.apply(_page())
    rig.repo.save_answer(rig.job.posting.company, _ASKED, "yes")

    first, second = _page(), _page()
    await rig.apply(first)
    result = await rig.service.apply(other, make_pair("job-1"), second, "/tmp/resume.pdf")

    assert first.values["c"] == "true" and "c" not in second.values
    assert f"MISSING:{_ASKED}" in result.reasons
    stored = "".join(p.read_text() for p in (tmp_path / "data").rglob("*.json") if "answers" in p.parts)
    assert "certify" not in stored


def test_an_attestation_saved_by_an_earlier_version_is_not_used(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    path = rig.repo._file("answers", "0" * 32)
    path.write_text('{"i certify this is true.": "yes"}')
    assert rig.repo._read(path) and rig.repo.answer("Example Corp", _ATTEST) is None


def test_the_same_attestation_is_a_new_question_on_each_posting(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    resolver = rig.resolver()
    asked: list[Any] = []
    for job_id in ("job-0", "job-1"):
        job = rig.job.model_copy(update={"job_id": job_id})
        asked += resolver.questions([Parked(job, make_pair(job_id), (_ASKED,))])

    assert len({question["id"] for question in asked}) == 2


def test_a_long_attestation_answered_under_its_cut_label_is_found_and_not_written_down(tmp_path: Path) -> None:
    """The question reaches the owner cut to 200 characters, so the answer comes back under that."""
    rig = _Rig(tmp_path)
    full = "Please tick to show the statements above are yours. " + "More terms of this application. " * 8
    full += "— choose one: yes / no"
    rig.repo.begin_posting("job-0")
    rig.repo.save_answer("Example Corp", full[:200], "yes")

    assert rig.repo.answer("Example Corp", full) == "yes"
    assert not list((tmp_path / "data").rglob("answers/*.json"))


_SPONSOR = "Will you require sponsorship to work in the US?"
_VISAS = ("I require H-1B sponsorship", "I require another visa", "I will never require sponsorship")
_VISA_ASKED = f"{_SPONSOR} — choose one: {' / '.join(_VISAS)}"


def _us(rig: _Rig) -> None:
    rig.confirm(_authorization("US", True, True))  # which of the two visas is not in the profile


def _dropdown() -> HtmlPage:
    return HtmlPage([_form(_select("s", _SPONSOR, _VISAS, blank="Select..."), final=True)])


@_sync
async def test_an_ambiguous_sponsorship_dropdown_is_asked_and_not_skipped(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    _us(rig)
    rig.service.answers = rig.repo.answer
    first = await rig.apply(_dropdown())

    assert first.status == "parked" and first.reasons == (f"MISSING:{_VISA_ASKED}",)
    assert choices_of(_VISA_ASKED) == list(_VISAS) and rig.llm.recorded_requests == []

    rig.repo.save_answer(f"{rig.job.posting.company} (CA)", _VISA_ASKED, _VISAS[1])
    page = _dropdown()
    await rig.apply(page)
    assert page.values["s"] == _VISAS[1]


@pytest.mark.parametrize("label", [
    "What is your work authorization status in Canada?",
    "Are you legally authorized to work in Canada and will you require sponsorship?",
    "Does your work permit for Canada expire within 12 months?",
    _VISA_ASKED,
])  # fmt: skip
def test_the_literal_question_is_asked_when_no_confirmed_fact_answers_it(tmp_path: Path, label: str) -> None:
    rig = _Rig(tmp_path)  # Canada is confirmed, and for the dropdown the United States below
    if label == _VISA_ASKED:
        _us(rig)
    resolver = rig.resolver()

    [question] = resolver.questions([Parked(rig.job, make_pair("job-0"), (label,))])

    assert (question["label"], question["scope"]) == (label, f"{rig.job.posting.company} (CA)")
