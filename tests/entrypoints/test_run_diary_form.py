"""Run diary, form part: an ``option_not_found`` names its field (44d-10 left no field) without any typed value."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from job_automation.entrypoints import app
from job_automation.forms.application.toolbox import FormToolbox, SecretVault
from job_automation.forms.ports import PageError
from tests.entrypoints.test_run_diary import _ARGS, _COMPANY, _CV, _WHY, _assert_private, _issues, _rig, _text
from tests.support.forms_rig import _KNOWN, _form, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, sample_forms_candidate

_CITY = sample_forms_candidate()["personal_info"]["location"]["city"]


def _combo(field_id: str, label: str, options: str, *, static: bool) -> str:
    """A combobox whose options appear only once it opens, as on the live board (the snapshot sees a text field)."""
    readonly = " readonly" if static else ""
    return (f'<label for="{field_id}">{label}</label>'
            f'<input id="{field_id}" role="combobox" required{readonly} data-fill-options="{options}">')


def _field_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.startswith("- Field: ")]
    assert len(lines) == 1, lines
    return lines[0]


def _run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, combo: str) -> str:
    diary = _rig(monkeypatch, tmp_path, HtmlPage([_form(*_KNOWN, combo, _CV, _WHY, final=True)]))
    assert app.main(_ARGS) == 0  # the page failure parks the posting; the run ends normally
    text = _text(diary)
    _assert_private(text)
    return text


def test_static_combobox_option_not_found_names_the_field(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-02 (form PageError): the 44d-10 regression
    text = _run(monkeypatch, tmp_path, _combo("ct", "City", "Springfield|Shelbyville", static=True))
    page = [issue for issue in _issues(text) if issue[1] == "option_not_found"]
    assert len(page) == 1 and page[0][2] == "form"
    assert _field_line(text) == (
        '- Field: step "fill"; id "ct"; label "City"; type "text"; options "2"; list "static";'
        ' option texts "Springfield; Shelbyville"'
    )
    assert re.search(r"`src/job_automation/forms/application/service\.py:\d+` \(_fill\)", text)
    assert _CITY not in text  # the typed value is never kept


def test_numeric_greenhouse_question_id_is_named_verbatim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-02/07: live Greenhouse custom questions have numeric ids; the number mask hid them
    text = _run(monkeypatch, tmp_path, _combo("question_31234567002", "City", "Springfield|Shelbyville", static=True))
    assert 'id "question_31234567002"' in _field_line(text)


def test_typeahead_combobox_records_the_count_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    text = _run(monkeypatch, tmp_path, _combo("ct", "City", "Springfield|Shelbyville", static=False))
    assert _field_line(text) == (
        '- Field: step "fill"; id "ct"; label "City"; type "text"; options "2"; list "type-ahead"'
    )
    assert "Springfield" not in text and "Shelbyville" not in text


def test_label_and_options_mask_the_company(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:  # S44D-03
    combo = _combo("op", f"Phone for {_COMPANY} recruiters", f"{_COMPANY} desk|Front desk", static=True)
    line = _field_line(_run(monkeypatch, tmp_path, combo))
    assert 'label "Phone for <company> recruiters"' in line and 'option texts "<company> desk; Front desk"' in line


def test_same_field_failure_keeps_its_fingerprint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    combo = _combo("ct", "City", "Springfield|Shelbyville", static=True)
    prints = [
        [fp for fp, code, _ in _issues(_run(monkeypatch, tmp_path / run, combo)) if code == "option_not_found"]
        for run in ("first", "second")
    ]
    assert len(prints[0]) == 1 and prints[0] == prints[1]


@_sync
async def test_toolbox_rebuild_keeps_context_redacts_and_carries_no_value() -> None:
    vault = SecretVault()
    vault.store_credential("Shelbyville")
    label = "Why do you want to work in this office?"  # a model writes only open questions
    page = HtmlPage([_form(_combo("pref", label, "Springfield|Shelbyville", static=True))])
    candidate = build_candidate(sample_forms_candidate())
    toolbox = FormToolbox(site="greenhouse", page=page, candidate=candidate, vault=vault)
    with pytest.raises(PageError) as caught:
        await toolbox.fill_form_fields({"pref": "Atlantis"})
    err = caught.value
    assert PageError.__bases__ == (Exception,)
    assert str(err) == "option_not_found:fill" and err.args == ("option_not_found", "fill", "pref")
    assert (err.label, err.kind, err.option_count, err.typeahead) == (label, "text", 2, False)
    assert err.options[0] == "Springfield" and "Shelbyville" not in err.options  # through the vault
    assert err.frames and all(path.startswith("src/job_automation/") for path, _, _ in err.frames)
    assert "Atlantis" not in repr((err.args, vars(err)))
