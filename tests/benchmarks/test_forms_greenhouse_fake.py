"""Offline fake page: html ids, aria-labelledby and role=combobox emulation (stage-33 S3, S33-01..04)."""

from __future__ import annotations

import asyncio
import re

import pytest

from job_automation.benchmarks.forms import CaseResult, HtmlPage, _Dom, summarize
from job_automation.forms.ports import PageError


def _label(dom: _Dom, key: str) -> str:
    return str(dom.fields[key]["label"])


def test_dom_aria_labelledby_single_and_multi_resolve() -> None:
    """S33-02: single and multi id references resolve in id order, forward references included."""
    dom = _Dom(
        '<input id="q1" aria-labelledby="q1-label">'
        '<input id="q2" aria-labelledby="q2-label q2-hint">'
        '<span id="q1-label">  Country\n of   residence </span>'
        '<span id="q2-label">Visa</span><span id="q2-hint">status?</span>'
    )
    assert _label(dom, "q1") == "Country of residence"
    assert _label(dom, "q2") == "Visa status?"


def test_dom_aria_labelledby_dangling_falls_back() -> None:
    """S33-02 failure: dangling or empty references fall through to label[for]."""
    dom = _Dom(
        '<label for="em">Email addr</label><input id="em" aria-labelledby="nope gone">'
        '<span id="blank"> </span><label for="ph">Phone</label><input id="ph" aria-labelledby="blank">'
    )
    assert _label(dom, "em") == "Email addr"
    assert _label(dom, "ph") == "Phone"


_FORM = '<label for="fn">First</label><input id="fn"><input name="who"><label for="ph">Phone</label><input id="ph">'
_INSERTED = (
    '<label for="fn">First</label><input id="fn"><input name="who"><input name="country_search">'
    '<label for="ph">Phone</label><input id="ph">'
)


def _ids(page: HtmlPage) -> list[str]:
    return [f.id for f in asyncio.run(page.snapshot()).fields]


def test_htmlpage_keeps_html_ids_and_gives_fresh_seq_ids() -> None:
    """S33-01: HTML ids are kept; id-less elements get stable f<seq> ids that never repeat."""
    page = HtmlPage([_FORM])
    first = _ids(page)
    assert "fn" in first and "ph" in first
    seq = [i for i in first if i not in ("fn", "ph")]
    assert len(seq) == 1 and re.fullmatch(r"f\d+", seq[0])
    assert _ids(page) == first


def test_htmlpage_resnapshot_keeps_phone_id_and_ids_unique() -> None:
    """S33-01: a widget inserted before the phone input never steals or shifts the phone id."""
    page = HtmlPage([_FORM], resnapshots={0: _INSERTED})
    first = _ids(page)
    second = _ids(page)
    assert "ph" in first and "ph" in second
    assert len(set(second)) == len(second)
    inserted = set(second) - set(first)
    assert len(inserted) == 1 and re.fullmatch(r"f\d+", next(iter(inserted)))
    assert [i for i in second if i in first] == first


_COMBO = (
    '<label for="country">Country</label>'
    '<input id="country" role="combobox" aria-controls="lb1">'
    '<div id="lb1" role="listbox"><div role="option">United States</div><div role="option"> Canada </div></div>'
    '<div id="other" role="listbox"><div role="option">Mars</div></div>'
)


def test_dom_combobox_reads_role_options_under_aria_controls() -> None:
    """S33-03: options come only from the element named by aria-controls; 1+ options mean kind select."""
    dom = _Dom(_COMBO)
    assert dom.fields["country"]["kind"] == "select"
    assert dom.fields["country"]["options"] == ["United States", "Canada"]


def test_htmlpage_combobox_fill_records_selection() -> None:
    """S33-03: fill on a combobox records the selection and the shown value."""
    page = HtmlPage([_COMBO])
    asyncio.run(page.fill("country", "Canada"))
    assert page.selected == {"country": "Canada"}
    assert asyncio.run(page.snapshot()).fields[0].value == "Canada"


def test_htmlpage_combobox_unknown_option_raises_option_not_found() -> None:
    """S33-03 failure: an unknown option raises a typed, value-free error and records nothing."""
    page = HtmlPage([_COMBO])
    with pytest.raises(PageError) as caught:
        asyncio.run(page.fill("country", "Atlantis"))
    assert (caught.value.code, caught.value.step, caught.value.field_id) == ("option_not_found", "fill", "country")
    assert "Atlantis" not in str(caught.value)
    assert page.selected == {}


def test_dom_combobox_without_options_is_text() -> None:
    """S33-03 failure: a combobox whose listbox has no options degrades to text and accepts any fill."""
    html = '<input id="c" role="combobox" aria-controls="none"><div id="lb" role="listbox"></div>'
    dom = _Dom(html)
    assert (dom.fields["c"]["kind"], dom.fields["c"]["options"]) == ("text", [])
    page = HtmlPage([html])
    asyncio.run(page.fill("c", "anything"))
    assert page.selected == {"c": "anything"}


def test_summarize_new_metrics_vacuous_without_comboboxes() -> None:
    """S33-04: no comboboxes or id checks means a vacuous 1.0 and zero empty labels."""
    row = CaseResult("c", 0, 1, 1, True, False, False, None, 1.0, ())
    out = summarize([row])
    assert (out["dropdown_option_accuracy"], out["empty_label_count"], out["unique_id_rate"]) == (1.0, 0.0, 1.0)
    mixed = CaseResult("d", 0, 0, 0, True, False, False, None, 1.0, (), combobox_total=2, combobox_correct=1,
                       empty_labels=3, ids_unique=False)  # fmt: skip
    out = summarize([row, mixed])
    assert (out["dropdown_option_accuracy"], out["empty_label_count"], out["unique_id_rate"]) == (0.5, 3.0, 0.5)
