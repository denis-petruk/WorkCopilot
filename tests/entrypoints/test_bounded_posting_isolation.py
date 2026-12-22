"""Bounded runs park only the posting that hits a per-posting failure and go on; run-level failures still stop."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypedDict, cast

import pytest

from job_automation.entrypoints import app
from job_automation.entrypoints.config import ConfigurationError
from job_automation.entrypoints.run_diary import posting_label
from job_automation.forms.ports import PageError
from job_automation.orchestration.run_graph import ArtifactMismatch, ParkNode, _park_reason
from job_automation.shared.errors import PersistenceError
from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMError,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
)
from job_automation.shared.llm_trace import AttemptBoundaryError
from tests.entrypoints.test_run_diary import _ARGS, _CV, _SLUG, _WHY, _assert_private, _rig, _text
from tests.support.forms_rig import _KNOWN, _form
from tests.support.html_page import HtmlPage

_FORM_STATUSES = {"not_run", "cancelled", "parked", "failed"}  # the live-sweep gate's safety rule


class _CodePage(HtmlPage):
    """The form page of the failing posting: filling the open answer raises the given page code."""

    code = "option_not_found"

    async def fill(self, field_id: str, value: str) -> None:
        if field_id == "why":
            raise PageError(self.code, "fill", "why")  # type: ignore[arg-type]
        await super().fill(field_id, value)


def _page(code: str | None) -> HtmlPage:
    if code is None:
        return HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)])
    page = _CodePage([_form(*_KNOWN, _CV, _WHY, final=True)])
    page.code = code
    return page


class _Knobs(TypedDict, total=False):
    draft: str
    extract: str


# trigger -> (rig knobs, failing page code, reason, diary node, stopped of a cohort of 1)
_CASES: dict[str, tuple[_Knobs, str | None, str, str, str]] = {
    "extract_timeout": ({"extract": "timeout"}, None, "extract:timeout", "extract", "no_postings"),
    "tailor_schema": ({"draft": "invalid"}, None, "tailor:schema_invalid", "tailor", "after_tailoring"),
    "pdf_charset": ({"draft": "charset"}, None, "tailor:pdf_charset", "tailor", "after_tailoring"),
    "form_option": ({}, "option_not_found", "form:option_not_found", "form", "after_form"),
    "form_missing": ({}, "field_missing", "form:field_missing", "form", "after_form"),
}


def _report(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    return cast("dict[str, Any]", json.loads(Path(out["report"]).read_text()))


def _issue_blocks(text: str, key: str) -> list[str]:
    """The diary issue blocks that name this posting."""
    blocks = re.split(r"^(?=### Issue )", text, flags=re.MULTILINE)[1:]
    label = posting_label(_SLUG, key)
    return [b for b in blocks if f"- Posting: `{label}`" in b]


def _assert_only_it_parked(report: dict[str, Any], fail: str, reason: str, node: str) -> str:
    """The failing posting parked, the other went on to NO_SUBMIT, nothing applied; returns the failing key."""
    amber, birch, cedar = report["postings"]  # discovery order
    failing, other = (amber, birch) if fail == "Amber" else (birch, amber)
    assert report["stopped"] != "error" and report["error"] == ""  # no run:graph_limit either
    assert (failing["status"], failing["reason"]) == ("parked", reason)
    assert (other["status"], other["reason"]) == ("cancelled", None)  # the other posting reached NO_SUBMIT
    assert (cedar["status"], cedar["reason"]) == ("skipped", "jd_not_found")  # its normal end, not an error skip
    assert report["counts"]["applied"] == 0 and all(p["status"] != "applied" for p in report["postings"])
    assert report["counts"]["tailored"] == (1 if node == "extract" else 2)
    assert f"{failing['key']} ({reason})" in report["next_step"]
    return str(failing["key"])


def _assert_pages(opened: list[str], fail: str, node: str) -> None:
    urls = [f"https://job-boards.greenhouse.io/{_SLUG}/jobs/{n}" for n in (1, 2)]
    failing_url, other_url = urls if fail == "Amber" else urls[::-1]
    assert opened.count(other_url) == 1  # the other posting navigates to its own page
    if node != "form":
        assert failing_url not in opened  # a step park never opens a form
        return
    assert opened.count(failing_url) == 1
    if fail == "Birch":  # parked first: the page after the park is a fresh navigation, not the half-filled one
        assert opened == [failing_url, other_url]


def _assert_one_issue(text: str, key: str, case: str, node: str, code: str | None) -> None:
    [issue] = _issue_blocks(text, key)  # exactly one diary issue for the parked posting
    assert re.search(rf"^### Issue `[0-9a-f]{{8}}` · `[^`]+` at `{node}`$", issue, flags=re.MULTILINE)
    if node == "form":
        assert f"· `{code}` at `form`" in issue and 'id "why"' in issue and "- Exception: `PageError`" in issue
    if case == "pdf_charset":
        assert "· `run:pdf_failed:charset` at `tailor`" in issue


# Birch ranks first: when it parks, Amber still goes on
@pytest.mark.parametrize(("case", "fail"), [(case, "Birch") for case in _CASES] + [("form_option", "Amber")])
def test_cohort_of_three_parks_only_the_failing_posting_and_goes_on(
    case: str, fail: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S44E-01, S44E-03 (fresh navigation, no graph limit, nothing applied)
    knobs, code, reason, node, _ = _CASES[case]
    opened: list[str] = []
    wire: list[tuple[str, str]] = []
    diary = _rig(monkeypatch, tmp_path, _page(code), fail=fail, birch="pass", opened=opened, wire=wire, **knobs)
    assert app.main(_ARGS) == 0
    report = _report(capsys)
    failing = _assert_only_it_parked(report, fail, reason, node)
    other = next(p["key"] for p in report["postings"][:2] if p["key"] != failing)
    other_marker = "Birch" if fail == "Amber" else "Amber"
    drafts = 0 if node == "extract" else 2 if case == "tailor_schema" else 1  # a schema failure: one retry, then park
    assert (wire.count((fail, "_DraftDTO")), wire.count((other_marker, "_DraftDTO"))) == (drafts, 1)
    _assert_pages(opened, fail, node)
    text = _text(diary)
    _assert_one_issue(text, failing, case, node, code)
    assert not _issue_blocks(text, other)  # the posting that went on has no issue
    _assert_private(text)


@pytest.mark.parametrize("case", ["extract_timeout", "form_option"])
def test_cohort_of_one_ends_normally_inside_the_sweep_rules(
    case: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S44E-03b: the live-sweep gate runs a cohort of 1
    knobs, code, reason, _, stopped = _CASES[case]
    diary = _rig(monkeypatch, tmp_path, _page(code), **knobs)
    assert app.main([*_ARGS[:-1], "1"]) == 0
    report = _report(capsys)
    [amber] = report["postings"]
    assert (amber["status"], amber["reason"]) == ("parked", reason)
    assert report["stopped"] == stopped and report["form_status"] in _FORM_STATUSES
    if stopped == "after_form":
        assert (report["form_status"], report["form_reasons"]) == ("parked", [reason])
    assert report["next_step"].endswith(f"Parked after a step failure, the cohort went on: {amber['key']} ({reason}).")
    assert report["counts"]["applied"] == 0 and report["counts"]["parked"] == 1
    assert len(_issue_blocks(_text(diary), amber["key"])) == 1


def test_provider_outage_at_tailor_still_stops_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S44E-02: HTTP 503 is a plain LLMError, never a per-posting park
    _rig(monkeypatch, tmp_path, _page(None), draft="unavailable", fail="Birch", birch="pass")  # Birch ranks first
    assert app.main(_ARGS) == 1
    report = _report(capsys)
    amber, birch, _ = report["postings"]
    assert report["stopped"] == "error" and "parked" not in {p["status"] for p in report["postings"]}
    assert (birch["status"], birch["last_step"]) == ("failed", "tailor")  # today's bounded fail()
    assert (amber["status"], amber["reason"]) == ("skipped", "not_processed_after_error")


def _ports(max_postings: int | None) -> Any:
    return SimpleNamespace(max_postings=max_postings)


def _run(*, reserved: bool = False) -> Any:
    return SimpleNamespace(reserved=reserved)


_PARKED: list[tuple[BaseException, ParkNode, str]] = [
    (LLMTimeout("t"), "score_posting", "extract:timeout"),
    (LLMSchemaError("s"), "score_posting", "extract:schema_invalid"),
    (LLMTimeout("t"), "tailor", "tailor:timeout"),
    (LLMSchemaError("s"), "tailor", "tailor:schema_invalid"),
    (ValueError("run:pdf_failed:charset"), "tailor", "tailor:pdf_charset"),
    (ValueError("run:pdf_failed:too_long"), "tailor", "tailor:pdf_too_long"),
    (ValueError("run:pdf_failed:empty"), "tailor", "tailor:pdf_empty"),
    (PageError("option_not_found", "fill", "x"), "form_fill", "form:option_not_found"),
    (PageError("field_missing", "fill", "x"), "form_fill", "form:field_missing"),
]


def test_the_allowlist_is_closed_and_bounded_only() -> None:  # S44E-01 table, S44E-03 (reserved), S44E-07
    for exc, node, reason in _PARKED:
        assert _park_reason(exc, node, _run(), _ports(3)) == reason
        assert _park_reason(exc, node, _run(reserved=True), _ports(3)) is None  # a reserved submit never goes on
        assert _park_reason(exc, node, _run(), _ports(None)) is None  # unbounded runs keep today's path


@pytest.mark.parametrize("node", ["score_posting", "tailor", "form_fill"])
def test_run_level_errors_never_park(node: ParkNode) -> None:  # S44E-02
    run_level: list[BaseException] = [
        LLMError("provider 401/429/503"), LLMCancelled("c"), LLMUnsupportedCapability("u"), LLMContextOverflow("o"),
        PersistenceError("p"), OSError("disk"), AttemptBoundaryError("run:posting_attempt_limit"),
        ArtifactMismatch("m"), ValueError("run:unverified_documents"), ValueError("run:pdf_failed:other"),
        ConfigurationError("run:pdf_failed:charset"), RuntimeError("bug"), KeyboardInterrupt(),
        PageError("option_not_selected", "fill", "x"), PageError("browser_error", "fill"),
    ]
    for exc in run_level:
        assert _park_reason(exc, node, _run(), _ports(3)) is None, exc
    if node != "form_fill":
        assert _park_reason(PageError("option_not_found", "fill", "x"), node, _run(), _ports(3)) is None
    if node == "form_fill":
        assert _park_reason(LLMTimeout("t"), node, _run(), _ports(3)) is None
        assert _park_reason(ValueError("run:pdf_failed:charset"), node, _run(), _ports(3)) is None
