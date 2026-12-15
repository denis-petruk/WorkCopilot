"""FIX-R2-06: hard_pii label classifier and the PageError base contract (S1)."""

from __future__ import annotations

import pytest

_CASES = [
    ("SSN", "hard_pii"),
    ("SIN", "hard_pii"),
    ("Social Insurance Number", "hard_pii"),
    ("Government ID", "hard_pii"),
    ("Gov ID", "hard_pii"),
    ("Passport number", "hard_pii"),
    ("Security clearance", "hard_pii"),
    ("Date of birth", "hard_pii"),
    ("DOB", "hard_pii"),
    ("First name", None),
    ("Why us?", None),
    ("Since when are you available?", None),
]


@pytest.mark.parametrize(("label", "expected"), _CASES)
def test_hard_pii_labels(label: str, expected: str | None) -> None:
    from job_automation.forms.domain.fill import hard_pii_category

    assert hard_pii_category(label) == expected


def test_page_error_is_plain_exception() -> None:
    from job_automation.forms.ports import PageError

    assert PageError.__bases__ == (Exception,)


def _dob_page(*, with_open: bool = True) -> object:
    from job_automation.benchmarks.forms import HtmlPage
    from tests.support.forms_rig import _KNOWN, _field, _form

    open_q = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
    parts = (*_KNOWN[1:], _field("f_dob", "Date of birth"), *((open_q,) if with_open else ()))
    return HtmlPage([_form(*parts)])


def _hard_trace(rig: object) -> list[object]:
    return [t for t in rig.trace if t[0] == "form_field_bypass"]  # type: ignore[attr-defined]


def test_dob_form_sends_only_open_question(tmp_path: object) -> None:
    from tests.support.forms_rig import _Rig, _sync

    @_sync
    async def run() -> None:
        rig = _Rig(tmp_path, [{"answers": [{"id": "why", "value": "Backend."}]}])  # type: ignore[arg-type]
        info = rig.candidate.personal_info.model_copy(update={"date_of_birth": None})
        rig.candidate = rig.candidate.model_copy(update={"personal_info": info})
        route = await rig.service.fill_page(rig.job, _dob_page())  # type: ignore[arg-type]
        assert rig.llm.dispatched_calls == 1
        prompt = rig.prompts()
        assert "why | text" in prompt and "f_dob" not in prompt and "Date of birth" not in prompt
        assert route.route == "park" and route.reasons == ("MISSING:Date of birth",)
        assert ("form_field_bypass", {"field_id": "f_dob", "category": "hard_pii"}) in rig.trace

    run()


def test_evidence_redacts_hard_pii(tmp_path: object) -> None:
    from tests.support.forms_rig import _Rig, _sync

    @_sync
    async def run() -> None:
        rig = _Rig(tmp_path, [{"answers": [{"id": "why", "value": "Backend."}]}])  # type: ignore[arg-type]
        rig.candidate = rig.candidate.model_copy(
            update={"summary": "Backend engineer.\nDate of birth: 1990-01-01\nLoves Python."}
        )
        await rig.service.fill_page(rig.job, _dob_page())  # type: ignore[arg-type]
        assert rig.llm.dispatched_calls == 1
        assert "1990-01-01" not in rig.prompts()

    run()


def test_hard_pii_only_form_zero_calls(tmp_path: object) -> None:
    from job_automation.benchmarks.forms import HtmlPage
    from tests.support.forms_rig import _field, _form, _Rig, _sync

    @_sync
    async def run() -> None:
        rig = _Rig(tmp_path)  # type: ignore[arg-type]
        page = HtmlPage([_form(_field("f_dob", "Date of birth"), _field("f_ssn", "SSN"))])
        await rig.service.fill_page(rig.job, page)
        assert rig.llm.dispatched_calls == 0
        assert {t[1]["field_id"] for t in rig.trace if t[0] == "form_field_bypass"} == {"f_dob", "f_ssn"}

    run()


def test_answerer_refuses_hard_pii_field() -> None:
    import asyncio

    from job_automation.benchmarks.forms import Recorded
    from job_automation.forms.ports import AskField, FormRequest
    from job_automation.infrastructure.llm.form_answers import HardPiiBlocked, LLMFormAnswerer
    from job_automation.shared.llm_counting import CountingLLMPort

    llm = CountingLLMPort(Recorded([]), record_requests=True)
    request = FormRequest(
        job_id="j", title="t", company="c", evidence="e",
        fields=(AskField(id="f_dob", label="Date of birth", kind="text", options=()),),
    )  # fmt: skip
    with pytest.raises(HardPiiBlocked) as err:
        asyncio.run(LLMFormAnswerer(llm).answer(request))
    assert err.value.field_ids == ("f_dob",) and llm.dispatched_calls == 0
