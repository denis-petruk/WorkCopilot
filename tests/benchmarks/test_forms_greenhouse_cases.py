"""Greenhouse 04-forms benchmark cases (S33-01/02/03) and the gate thresholds that read them (S33-04 regression)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from job_automation.benchmarks import forms
from job_automation.benchmarks.runner import _DATASETS, _case_rows, _prompt_version, meets

_ROOT = Path(__file__).resolve().parents[2]
_SPLIT_FILES = {
    "tuning": _ROOT / "benchmarks" / "04-forms" / "tuning" / "cases-v1.json",
    "held-out": _ROOT / "benchmarks" / "04-forms" / "held-out" / "cases-v1.json",
}
_GH_CASES = ("gh-dynamic-intl-tel", "gh-aria-labelledby", "gh-react-select", "gh-full-form")  # S35-04
_GH20_TUNING = (
    "gh20-us-requires-sponsorship", "gh20-previous-employer-affirmative", "gh20-pronouns-two-forms",
    "gh-deterministic-only-zero-calls",
)  # S34 cases 1, 3, 5, 7
_GH20_HELD_OUT = (
    "gh20-ca-authorized-no-sponsorship", "gh20-injected-no-and-non-option", "gh20-hard-pii-heavy",
    "gh20-descriptive-options",
)  # S34 cases 2, 4, 6, 8


def _case_ids(split: str) -> set[str]:
    doc = json.loads(_SPLIT_FILES[split].read_text(encoding="utf-8"))
    return {case["case_id"] for case in doc["cases"]}


def test_greenhouse_cases_present_in_both_splits() -> None:
    for split in _SPLIT_FILES:
        ids = _case_ids(split)
        for case_id in _GH_CASES:
            assert case_id in ids, f"{case_id} missing from {split} split"


def test_greenhouse_20_cases_split_four_and_four() -> None:
    assert set(_GH20_TUNING) <= _case_ids("tuning")
    assert not set(_GH20_HELD_OUT) & _case_ids("tuning")
    assert set(_GH20_HELD_OUT) <= _case_ids("held-out")
    assert not set(_GH20_TUNING) & _case_ids("held-out")


def test_forms_dataset_id_is_v4() -> None:
    # S34-D15: a changed suite gets a new dataset id
    assert _DATASETS["04-forms"] == "04-forms-v4"


def test_forms_metrics_thresholds_met_offline() -> None:
    from job_automation.infrastructure.llm.form_answers import FORM_VERSION

    for split in ("tuning", "held-out"):
        summary = forms.summarize(forms.run_benchmark(split, None))
        assert summary["field_accuracy"] >= 0.95, split  # S34-01..05
        assert summary["option_validity"] == 1.0, split
        assert summary["calls_per_page"] <= 1.0, split
        assert summary["false_sponsorship_no"] == 0, split
        assert summary["hard_pii_llm_exposure"] == 0, split
        assert summary["false_missing_profile"] == 0, split
        assert summary["pronoun_asks"] <= 1, split
    assert _prompt_version("04-forms") == FORM_VERSION  # the payload's prompt_version reads FORM_VERSION


def test_false_sponsorship_no_counts_negative_on_unauthorized() -> None:
    # S34-03 self-check: a deliberately wrong scripted fill ("No" on sponsorship) must be counted
    assert forms.false_sponsorship_no({"sp": "No"}, ("sp",)) == 1
    assert forms.false_sponsorship_no({"sp": "I will not require sponsorship"}, ("sp",)) == 1
    assert forms.false_sponsorship_no({"sp": "Yes"}, ("sp",)) == 0


def test_forms_gate_requires_dropdown_accuracy_and_zero_empty_labels() -> None:
    passing = {
        "route_accuracy": 1.0, "field_accuracy": 1.0, "captcha_recall": 1.0, "captcha_precision": 1.0,
        "resume_correct": 1.0, "dropdown_option_accuracy": 1.0, "unique_id_rate": 1.0, "empty_label_count": 0.0,
    }  # fmt: skip
    assert meets("04-forms", passing) is True
    assert meets("04-forms", {**passing, "dropdown_option_accuracy": 0.9}) is False
    assert meets("04-forms", {**passing, "empty_label_count": 1.0}) is False


def test_greenhouse_cases_pass_offline() -> None:
    raw = forms.run_benchmark("held-out", None)
    summary = forms.summarize(raw)
    rows = [row for row in _case_rows("04-forms", raw) if row["case_id"].startswith("gh-")]
    assert {row["case_id"] for row in rows} >= set(_GH_CASES)
    failed = [row for row in rows if not row["passed"]]
    assert failed == [], f"greenhouse cases failing: {failed}"
    assert summary["unique_id_rate"] == 1.0
    assert summary["empty_label_count"] == 0.0
    assert summary["dropdown_option_accuracy"] >= 0.95


def _held_out_case(case_id: str) -> dict[str, object]:
    doc = json.loads(_SPLIT_FILES["held-out"].read_text(encoding="utf-8"))
    return next(case for case in doc["cases"] if case["case_id"] == case_id)


def test_react_select_row_measures_six_comboboxes() -> None:
    rows = {r.case_id: r for r in forms.run_benchmark("held-out", None)}
    assert rows["gh-react-select"].combobox_total == 6
    assert rows["gh-react-select"].combobox_correct == 6


def test_dynamic_intl_tel_final_snapshot_contains_inserted_widget() -> None:
    entries = forms._pages(_held_out_case("gh-dynamic-intl-tel"))
    assert "resnapshot_html" in entries[0]
    page = forms.HtmlPage([e["html"] for e in entries], resnapshots={0: entries[0]["resnapshot_html"]})
    first = {f.id for f in asyncio.run(page.snapshot()).fields}
    final = {f.id for f in asyncio.run(page.snapshot()).fields}
    assert "cs" not in first
    assert "cs" in final


def test_aria_labelledby_case_requests_label_check(tmp_path: Path) -> None:
    doc = json.loads(_SPLIT_FILES["held-out"].read_text(encoding="utf-8"))
    for case in doc["cases"]:
        if case["case_id"] == "gh-aria-labelledby":
            page = case["pages"][0]
            page["html"] = page["html"].replace(' aria-labelledby="l-ln"', "")
    target = tmp_path / "held-out"
    target.mkdir()
    (target / "cases-v1.json").write_text(json.dumps(doc), encoding="utf-8")
    rows = {r.case_id: r for r in forms.run_benchmark("held-out", tmp_path)}
    assert rows["gh-aria-labelledby"].empty_labels > 0


def test_existing_forms_cases_unchanged_metrics() -> None:
    summary = forms.summarize(forms.run_benchmark("held-out", None))
    assert summary["route_accuracy"] == 1.0
    assert summary["field_accuracy"] == 1.0


def test_gh_full_form_fills_every_field_with_no_missing() -> None:  # S35-03/S35-04 (D11): fill accuracy 1.0, 0 missing
    for split in _SPLIT_FILES:
        rows = {r.case_id: r for r in forms.run_benchmark(split, None)}
        row = rows["gh-full-form"]
        assert row.field_hits == row.field_total, split
        assert row.empty_labels == 0, split
        assert row.combobox_correct == row.combobox_total, split
