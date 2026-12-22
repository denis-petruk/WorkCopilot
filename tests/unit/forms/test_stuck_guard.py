"""S41-06: repeated form snapshots fail closed without leaking page content."""

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from job_automation.forms.application import service
from job_automation.forms.domain.page import FormField, PageSnapshot
from job_automation.tailoring.domain.documents import DocumentPair
from tests.support.forms_rig import _field, _form, _Rig, _sync
from tests.support.html_page import HtmlPage


class _Stuck(HtmlPage):
    def __init__(self, banner: bool = False) -> None:
        super().__init__([_form(_field("x", "Optional", req=False))])
        self.banner = banner
        self.advances = 0

    async def snapshot(self) -> PageSnapshot:
        return (await super().snapshot()).model_copy(update={"cookie_banner_survived": self.banner})

    async def advance(self) -> None:
        self.advances += 1


@pytest.mark.parametrize(("banner", "reason"), [(False, "stuck_no_progress"), (True, "cookie_blocked")])
@_sync
async def test_stuck_form_parks_within_two_pages(tmp_path: Path, banner: bool, reason: str) -> None:
    rig, page = _Rig(tmp_path), _Stuck(banner)
    doc = SimpleNamespace(basis=None, text="", revision=1)
    pair = cast(DocumentPair, SimpleNamespace(resume=doc, letter=doc))
    result = await rig.service.fill(page, rig.job, pair, None, resume_path="synthetic")
    assert result.status == "parked" and result.reasons == (reason,)
    assert result.details and page.advances == 2


@pytest.mark.parametrize("changed", ["url", "fields", "step_signature"])
@_sync
async def test_progress_resets_stuck_counter(tmp_path: Path, changed: str) -> None:
    class Changing(_Stuck):
        async def snapshot(self) -> PageSnapshot:
            snap = await super().snapshot()
            if self.advances >= 2:
                value = {"url": "https://private.invalid", "step_signature": "secret heading",
                         "fields": (FormField(id="new", label="Private", required=False),)}[changed]
                return snap.model_copy(update={changed: value})
            return snap

    rig, page = _Rig(tmp_path), Changing()
    doc = SimpleNamespace(basis=None, text="", revision=1)
    pair = cast(DocumentPair, SimpleNamespace(resume=doc, letter=doc))
    result = await rig.service.fill(page, rig.job, pair, None, resume_path="synthetic")
    assert result.status == "parked" and result.reasons == ("stuck_no_progress",)
    assert page.advances == 4
    assert "private.invalid" not in str(rig.trace) and "secret heading" not in str(rig.trace)


def test_progress_signature_detects_structural_changes() -> None:
    snap = PageSnapshot(url="https://private.invalid/one", step_signature="Secret heading")
    sig = service._progress_sig(snap)
    assert sig != service._progress_sig(snap.model_copy(update={"url": "other"}))
    assert sig != service._progress_sig(snap.model_copy(update={"step_signature": "other"}))
    assert sig != service._progress_sig(snap.model_copy(update={"fields": (FormField(id="x", label="X"),)}))
    assert service._progress_sig(PageSnapshot())[2] == "none:False:False"


@_sync
async def test_page_trace_structural_values(tmp_path: Path) -> None:
    rig = _Rig(tmp_path)
    await rig.service.fill_page(rig.job, HtmlPage([_form(_field("x", "Secret label", req=False))]))
    records = [data for name, data in rig.trace if name == "form_page_answers"]
    assert records and {"page", "fields_count", "action", "reason"} <= records[0].keys()
    assert "Secret label" not in str(records)
