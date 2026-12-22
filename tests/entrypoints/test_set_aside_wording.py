"""A set-aside job says which question is open in the form's own words (synthetic)."""

from __future__ import annotations

import pytest

from job_automation.entrypoints import _job_search, _set_aside

_QUESTION = "I certify that, to my knowledge, this is true."


@pytest.mark.parametrize(
    "reason",
    [f"MISSING:{_QUESTION} * — choose one: yes / no", f"MISSING:{_QUESTION} *,MISSING:Why us?"],
)
def test_the_question_is_shown_whole_without_internal_marks(reason: str) -> None:
    assert _set_aside._why(reason) == f"The form needs an answer only you can give: {_QUESTION}"


def test_a_waiting_question_has_no_internal_marks() -> None:
    shown = _job_search.plain_reason(f"MISSING:{_QUESTION} * — choose one: yes / no")
    assert shown == f"waiting for your answer: {_QUESTION}"
