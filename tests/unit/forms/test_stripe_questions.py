"""The questions of a real form that went wrong: a made-up degree, countries as separate boxes, consents."""

from __future__ import annotations

from typing import Any

import pytest

from job_automation.candidate.domain.models import Education
from job_automation.candidate.domain.privacy import resume_heading
from job_automation.forms.domain.fill import is_consent_choice, may_ask, still_empty
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext, confirmed_answer, page_answers
from tests.support.forms_rig import _KNOWN, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, sample_forms_candidate

_DEGREES = ("Associate's Degree", "Bachelor's Degree", "High School", "Master's Degree", "Other")
_IN_CANADA = PostingContext("Stripe", "CA", "Greenhouse")
_AUTHORIZED = "Are you authorized to work in the location(s) you selected in your previous response?"
_SPONSOR = ("Will you require Stripe to sponsor you for a work permit now or in the future for the location(s) you "
            "selected in in your previous response?")  # fmt: skip


def _candidate(*, program: str = "Computer Programming", credential: str | None = "Advanced Diploma") -> Any:
    school = Education(education_id="e1", institution="Niagara College", program=program, credential=credential)
    return build_candidate(sample_forms_candidate()).model_copy(update={"education": [school]})


def _ask(label: str, options: tuple[str, ...] = (), candidate: Any = None) -> str | None:
    field = FormField(id="q", label=label, kind="select" if options else "text", options=options, required=True)
    return confirmed_answer(field, candidate or _candidate(), _IN_CANADA)


@pytest.mark.parametrize(("credential", "expected"), [
    ("Advanced Diploma", "Other"), ("Bachelor of Science", "Bachelor's Degree"), ("BSc", "Bachelor's Degree"),
    ("Master of Engineering", "Master's Degree"), ("Secondary Education", "High School"),
])  # fmt: skip
def test_the_degree_is_the_one_held_and_never_a_higher_one(credential: str, expected: str) -> None:
    assert _ask("Degree *", _DEGREES, _candidate(credential=credential)) == expected


def test_a_school_is_named_even_when_the_part_of_the_list_shown_lacks_it() -> None:
    assert _ask("School *", ("Aalto University", "Abilene Christian University")) == "Niagara College"


@_sync
async def test_without_education_in_the_profile_no_school_or_degree_is_made_up(tmp_path: Any) -> None:
    rig = _Rig(tmp_path, answers={"s": "Aalto University", "d": "Bachelor's Degree"})
    rig.candidate = rig.candidate.model_copy(update={"education": []})
    page = HtmlPage([_form(
        *_KNOWN, _select("s", "School", ("Aalto University",), blank=""), _select("d", "Degree", _DEGREES, blank=""),
        final=True,
    )])  # fmt: skip
    assert await rig.fill(page) == ("School", "Degree") and rig.writer.requests == []


def test_a_list_that_may_be_cut_is_never_the_models_to_pick_from() -> None:
    cut = tuple(f"Team {n}" for n in range(100))
    assert not may_ask(FormField(id="q", label="Which team?", kind="select", options=cut, required=True))


def test_the_countries_to_work_in_and_the_rights_there_come_from_the_profile() -> None:
    label = "Please select the country or countries you anticipate working in for the role in which you are applying."
    boxes = tuple(
        FormField(id=name, label=f"{label} * — {name}", kind="checkbox", group="c[]", value="false", required=True)
        for name in ("Australia", "Canada", "US")
    )
    picked = page_answers(boxes, _candidate(), _IN_CANADA)
    assert picked == {"Australia": None, "Canada": "true", "US": None}
    assert (_ask(_AUTHORIZED, ("Yes", "No")), _ask(_SPONSOR, ("Yes", "No"))) == ("Yes", "No")


@pytest.mark.parametrize(("label", "expected"), [
    ("Current Company", "company"), ("Who is your current or previous employer?", "company"),
    ("What is your current or previous job title?", "title"), ("Does your current employer know?", None),
])  # fmt: skip
def test_the_current_job_is_read_from_the_profile(label: str, expected: str | None) -> None:
    candidate = _candidate()
    first = candidate.employment[0]
    job = first.positions[0].model_copy(update={"is_current": True, "end_date": None})
    candidate = candidate.model_copy(update={"employment": [first.model_copy(update={"positions": [job]})]})
    assert _ask(label, (), candidate) == {"company": first.company, "title": job.title, None: None}[expected]


@pytest.mark.parametrize(("label", "options", "asked"), [
    ("Do you opt-in to receive WhatsApp messages from Stripe Recruiting?", ("Yes", "No"), True),
    ("Please confirm if you consent to BrightHire being enabled for this interview", ("Yes", "No"), True),
    ("I certify that everything here is true and agree to the terms", ("Yes", "No"), False),
    ("Do you consent to a background check?", ("Yes", "No"), False),
    ("Do you consent to us keeping your data?", (), False),
])  # fmt: skip
def test_the_model_picks_optional_consents_but_signs_nothing(label: str, options: tuple[str, ...], asked: bool) -> None:
    field = FormField(id="q", label=label, kind="select" if options else "text", options=options, required=True)
    assert is_consent_choice(field) is asked and may_ask(field) is asked


@pytest.mark.parametrize(("line", "label"), [
    ("Education & certifications", "Education"), ("Education and Training", "Education"),
    ("Education was good and useful to me", None), ("Research & development", None),
])  # fmt: skip
def test_a_joined_heading_opens_its_first_section(line: str, label: str | None) -> None:
    found = resume_heading(line)
    assert (found["label"] if found else None) == label


def test_the_nameless_input_behind_a_list_is_nobodys_question() -> None:
    shim = FormField(id="x", label="", required=True)
    assert not may_ask(shim) and still_empty((shim,), {}) == ()
