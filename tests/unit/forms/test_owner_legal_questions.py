"""A legal question that code cannot answer reaches the owner with its own words and choices."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.forms.domain.fill import choices_of
from job_automation.resolve.domain.models import Parked
from tests.support.forms_rig import _authorization, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import make_pair

_LABEL = "Will you require sponsorship to work in the US?"
_OPTIONS = ("I require H-1B sponsorship", "I require another visa", "I will never require sponsorship")
_ASKED = f"{_LABEL} — choose one: {' / '.join(_OPTIONS)}"


def _us(rig: _Rig) -> None:
    rig.confirm(_authorization("US", True, True))  # which of the two visas is not in the profile


def _dropdown() -> HtmlPage:
    return HtmlPage([_form(_select("s", _LABEL, _OPTIONS, blank="Select..."), final=True)])


@_sync
async def test_an_ambiguous_sponsorship_dropdown_is_asked_and_not_skipped(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    _us(rig)
    rig.service.answers = rig.repo.answer
    first = await rig.apply(_dropdown())

    assert first.status == "parked" and first.reasons == (f"MISSING:{_ASKED}",)
    assert choices_of(_ASKED) == list(_OPTIONS) and rig.llm.recorded_requests == []

    rig.repo.save_answer(f"{rig.job.posting.company} (CA)", _ASKED, _OPTIONS[1])
    page = _dropdown()
    await rig.apply(page)
    assert page.values["s"] == _OPTIONS[1]


@pytest.mark.parametrize("label", [
    "What is your work authorization status in Canada?",
    "Are you legally authorized to work in Canada and will you require sponsorship?",
    "Does your work permit for Canada expire within 12 months?",
    _ASKED,
])  # fmt: skip
def test_the_literal_question_is_asked_when_no_confirmed_fact_answers_it(tmp_path: Path, label: str) -> None:
    rig = _Rig(tmp_path)  # Canada is confirmed, and for the dropdown the United States below
    if label == _ASKED:
        _us(rig)
    resolver = rig.resolver()

    [question] = resolver.questions([Parked(rig.job, make_pair("job-0"), (label,))])

    assert (question["label"], question["scope"]) == (label, f"{rig.job.posting.company} (CA)")
