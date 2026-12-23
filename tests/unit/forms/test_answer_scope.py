"""An answer saved by the owner is used again only for a general question, never for a legal or personal one."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.forms.domain.fill import GENERAL, is_reusable
from tests.support.forms_rig import _field, _form, _Rig, _select, _sync
from tests.support.html_page import HtmlPage

_SALARY = "What are your salary expectations (CAD)? *"


@pytest.mark.parametrize("label", [
    _SALARY, "Desired salary", "Expected compensation", "What is your notice period?",
    "How did you hear about us?", "How did you hear about this job?", "Are you willing to relocate?",
])  # fmt: skip
def test_general_questions_reuse_a_saved_answer(label: str) -> None:
    assert is_reusable(label)


@pytest.mark.parametrize("label", [
    "Is the salary range for this role acceptable to you?", "I certify my salary expectations are accurate.",
    "Why do you want to work here?", "Who referred you to us?", "I agree to relocate.",
    "Are you legally able to relocate?", "Do you have a notice period under a non-compete?",
    "Do you consent to us keeping your salary expectations?", "Will you require sponsorship if you relocate?",
    "Have you read our privacy notice? We need 2 weeks.", "Are you legally authorized to work in Canada?",
    "I have read the privacy notice", "By submitting this application you accept our terms", "Electronic signature",
    "Expected salary. " + "Terms of this application. " * 8,
])  # fmt: skip
def test_legal_personal_and_other_questions_do_not(label: str) -> None:
    assert not is_reusable(label)


@_sync
async def test_a_saved_answer_fills_the_form_and_the_employers_own_comes_first(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    rig.repo.save_answer(GENERAL, _SALARY, "90,000 CAD")
    page = HtmlPage([_form(_field("pay", _SALARY), final=True)])
    assert await rig.fill(page) == () and page.values["pay"] == "90,000 CAD"

    rig.repo.save_answer("Example Corp", _SALARY, "95,000 CAD")
    page = HtmlPage([_form(_field("pay", _SALARY), final=True)])
    assert await rig.fill(page) == () and page.values["pay"] == "95,000 CAD"


@_sync
async def test_a_legal_answer_saved_by_an_earlier_version_is_never_used(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    label = "Will you require sponsorship to work in the US?"
    for scope in ("Example Corp", "Example Corp (CA)", "Example Corp (US)", GENERAL):
        rig.repo.save_answer(scope, label, "No")
    page = HtmlPage([_form(_select("s", label, ("Yes", "No"), blank="Select..."), final=True)])
    assert await rig.fill(page) == (label,) and page.values == {}
