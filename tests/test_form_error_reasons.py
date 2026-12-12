"""Offline fix-form-error-reasons tests: every required ERROR reaches the report with its label and a reason."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_forms import _KNOWN, _field, _form, _Rig, _sync
from test_job_search_cli import _case, _posting
from test_resolve import _Rig as _ResolveRig

from job_automation.benchmarks.forms import HtmlPage, make_pair
from job_automation.forms.fill import route_page
from job_automation.forms.page import FormField, PageSnapshot
from job_automation.infrastructure.browser.chrome_page import ChromePage

_PHONE = (
    '<label for="ph">Phone</label><input id="ph" type="text" required aria-invalid="true" aria-errormessage="ph-e">'
    '<span id="ph-e">Enter a valid phone number</span>'
)


@_sync
async def test_page_flagged_field_skips_with_bare_code_and_page_message(tmp_path: Path) -> None:
    """FER-01"""
    rig = _Rig(tmp_path)
    page = HtmlPage([_form(_field("fn", "First name"), _field("em", "Email"), _PHONE)])
    result = await rig.service.apply(rig.job, make_pair("job-0"), page, "r.docx")
    assert result.status == "skipped" and result.reasons == ("ERROR:Phone",)
    assert result.details == ("Phone: Enter a valid phone number",)


def test_readback_mismatch_and_textless_flag_get_fixed_explanations() -> None:
    """FER-02"""
    snapshot = PageSnapshot(fields=(
        FormField(id="a", label="City", required=True, value=""),
        FormField(id="b", label="Phone", required=True, value="1", error=True),
        FormField(id="c", label="Email", required=True, value="x", error=True, message="Bad\n  email " + "z" * 300),
    ))  # fmt: skip
    route = route_page(snapshot, {"a": "Berlin"}, {})
    assert route.route == "skip" and route.reasons == ("ERROR:City", "ERROR:Phone", "ERROR:Email")
    assert route.details[:2] == ("City: value did not stay after filling", "Phone: marked invalid by the page")
    assert route.details[2].startswith("Email: Bad email z") and "\n" not in route.details[2]
    assert len(route.details[2]) <= len("Email: ") + 120


def test_model_refusal_keeps_its_reason_in_details() -> None:
    """FER-02"""
    snapshot = PageSnapshot(fields=(FormField(id="w", label="Why us?", required=True),))
    route = route_page(snapshot, {}, {"w": "No fact says why."})
    assert route.reasons == ("ERROR:Why us?:No fact says why.",) and route.details == ("Why us?: No fact says why.",)


def test_run_report_lists_page_error_label_and_reason(tmp_path: Path) -> None:
    """FER-03: direct run."""
    from job_automation.benchmarks.run import drive  # noqa: PLC0415

    posting = {**_posting("e1"), "pages": [_form(_field("fn", "First name"), _PHONE, final=True)]}
    case = _case(posting)
    case["inputs"] = ["a"]
    report, _ = drive(case, tmp_path)
    [row] = report["postings"]
    assert (row["outcome"], row["reasons"]) == ("skipped", ["ERROR:Phone"])
    assert row["details"] == ["Phone: Enter a valid phone number"]


@_sync
async def test_resolution_report_lists_page_error_label_and_reason(tmp_path: Path) -> None:
    """FER-03: issue-resolution run; pinned skip codes stay bare."""
    bad = HtmlPage([_form(*_KNOWN, _field("x", "Portfolio", bad=True), final=True)])
    rig = _ResolveRig(tmp_path, {"bad": bad})
    report = await rig.run([rig.parked("bad", "Acme")], ["bad"])
    assert report.skipped == {"bad": ("ERROR:Portfolio",)}
    assert report.details == {"bad": ("Portfolio: marked invalid by the page",)}


def test_snapshot_reads_validation_text_from_the_page() -> None:
    """FER-01: a real headless Chrome on inline HTML; skipped when no browser is installed."""
    from patchright.async_api import Error  # noqa: PLC0415
    from patchright.async_api import async_playwright as start_runtime  # noqa: PLC0415

    async def scenario() -> list[str]:
        async with start_runtime() as runtime:
            try:
                browser = await runtime.chromium.launch(channel="chrome")
            except Error:
                pytest.skip("Chrome is not installed")
            tab = await browser.new_page()
            await tab.set_content(
                _PHONE + '<label for="em">Email</label><input id="em" aria-describedby="em-h">'
                '<p id="em-h">Work email</p>'
                '<label for="fn">Name</label><input id="fn">'
            )
            fields = (await ChromePage(tab).snapshot()).fields
            await browser.close()
            return [f.message for f in fields]

    message = asyncio.run(scenario())
    assert message[1:] == ["Work email", ""] and message[0]  # required+empty: the browser's own text wins
