"""Profile-derived fills with zero false MISSING; pronouns asked once and persisted (S34-04, S34-05)."""

from __future__ import annotations

from pathlib import Path

import pycountry

from job_automation.benchmarks.forms import HtmlPage
from job_automation.forms.domain.profile_answers import PostingContext
from tests.support.forms_rig import _field, _form, _Rig, _sync
from tests.unit.forms.test_whole_page_answers import _select, _values

_YN = ("Yes", "No")
_PRONOUNS = ("he/him", "she/her", "they/them", "Prefer not to say")
_POSTING = PostingContext(employer="Affirm", title="Engineer", country="CA", source="Indeed", summary="")
_PREV = ("I have been previously employed", "I haven't been previously employed")


def _pronoun_page(*, req: bool = True) -> HtmlPage:
    return HtmlPage([_form(_select("pr", "What are your pronouns?", _PRONOUNS, req=req))])


@_sync
async def test_profile_derived_fields_zero_false_missing(tmp_path: Path) -> None:
    """S34-04"""
    rig = _Rig(tmp_path, posting=_POSTING)
    countries = tuple(sorted(c.name for c in pycountry.countries))
    assert len(countries) >= 249
    page = HtmlPage(
        [
            _form(
                _select("cty", "Country", countries),
                _select("reg", "State or province", ("Alberta", "Ontario", "Quebec")),
                _field("loc", "Current location"),
                _select("pe", "Have you previously been employed at Affirm?", _PREV),
                _field("pn", "Preferred name"),
                _select("ls", "How did you first learn about this job?", ("LinkedIn", "Indeed", "Other")),
            )
        ]
    )
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    values = await _values(page)
    assert values["cty"] == "Canada" and values["reg"] == "Ontario"
    assert values["loc"] == "Toronto, Ontario, CA"
    assert values["pe"] == _PREV[1] and values["pn"] == "Mina" and values["ls"] == "Indeed"
    assert route.route == "continue" and not [r for r in route.reasons if r.startswith("MISSING")]
    assert rig.llm.dispatched_calls == 0


@_sync
async def test_previous_employer_selects_affirmative(tmp_path: Path) -> None:
    """S34-04"""
    rig = _Rig(tmp_path, posting=_POSTING)
    company = rig.candidate.employment[0].model_copy(update={"company": "Affirm, Inc."})
    rig.candidate = rig.candidate.model_copy(update={"employment": [company]})
    page = HtmlPage([_form(_select("pe", "Have you previously been employed at Affirm?", _PREV))])
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    assert (await _values(page)) == {"pe": _PREV[0]} and route.route == "continue"


@_sync
async def test_pronouns_asked_once_and_persisted(tmp_path: Path) -> None:
    """S34-04"""
    rig = _Rig(tmp_path, posting=_POSTING, pronoun_answer="she/her")
    assert rig.candidate.application_profile.pronouns is None
    first = _pronoun_page()
    route = await rig.service.fill_page(rig.job, first, rig.posting)
    assert (await _values(first)) == {"pr": "she/her"} and route.route == "continue"
    assert rig.candidate.application_profile.pronouns == "she/her"
    second = _pronoun_page()
    await rig.service.fill_page(rig.job, second, rig.posting)
    assert (await _values(second)) == {"pr": "she/her"}
    assert rig.prompt is not None and len(rig.prompt.calls) == 1
    assert rig.prompt.calls[0] == _PRONOUNS
    asked = [d for n, d in rig.trace if n == "form_page_answers"]
    assert [d["pronoun_asked"] for d in asked] == ["1", "0"]


@_sync
async def test_pronouns_without_prompt_not_asked(tmp_path: Path) -> None:
    """S34-04"""
    rig = _Rig(tmp_path, posting=_POSTING, pronoun_answer="she/her", with_prompt=False)
    optional = _pronoun_page(req=False)
    assert (await rig.service.fill_page(rig.job, optional, rig.posting)).route == "continue"
    assert (await _values(optional)) != {"pr": _PRONOUNS[3]}  # the EEO decline default no longer fills pronouns
    required = _pronoun_page()
    route = await rig.service.fill_page(rig.job, required, rig.posting)
    assert route.route == "park" and route.reasons == ("MISSING:What are your pronouns?",)
    assert rig.candidate.application_profile.pronouns is None and rig.llm.dispatched_calls == 0


@_sync
async def test_pronoun_writer_failure_uses_value_once(tmp_path: Path) -> None:
    """S34-04"""
    rig = _Rig(tmp_path, posting=_POSTING, pronoun_answer="they/them", writer_fails=True)
    page = _pronoun_page()
    route = await rig.service.fill_page(rig.job, page, rig.posting)
    assert (await _values(page)) == {"pr": "they/them"} and route.route == "continue"
    assert rig.candidate.application_profile.pronouns is None
    assert rig.prompt is not None and len(rig.prompt.calls) == 1
    trace = [d for n, d in rig.trace if n == "form_page_answers"][0]
    assert "pronoun_persist_failed" in trace["reasons"] and trace["pronoun_asked"] == "1"
    again = _pronoun_page()
    await rig.service.fill_page(rig.job, again, rig.posting)
    assert len(rig.prompt.calls) == 1  # at most once per form: the same posting is not asked twice


@_sync
async def test_pronoun_label_not_sent_as_answerable(tmp_path: Path) -> None:
    """S34-05 / D17"""
    rig = _Rig(
        tmp_path, posting=_POSTING, with_prompt=False, answers={"q1": "Because I like it", "pr": "he/him"}
    )
    page = HtmlPage(
        [_form(_field("q1", "Why do you want this job?"), _select("pr", "Your pronouns", _PRONOUNS))]
    )
    await rig.service.fill_page(rig.job, page, rig.posting)
    values = await _values(page)
    assert values["pr"] != "he/him" and values["q1"] == "Because I like it"
    text = rig.prompts()
    assert "; ".join(_PRONOUNS) not in text
