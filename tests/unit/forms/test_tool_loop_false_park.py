"""The model's own park never overrides what the page shows (live Greenhouse false parks, F-P3-6)."""

from __future__ import annotations

from pathlib import Path

from job_automation.forms.ports import FormToolLoopOutcome, FormToolLoopRequest, FormToolToolboxPort
from tests.support.forms_rig import _KNOWN, _field, _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.sample_data import make_pair


class _ParkingLoop:
    """A scripted tool loop: optionally fills fields, then parks with a model-written reason."""

    def __init__(self, fill: dict[str, str] | None = None) -> None:
        self.runs = 0
        self.fill = fill or {}

    async def run(self, request: FormToolLoopRequest, toolbox: FormToolToolboxPort) -> FormToolLoopOutcome:
        self.runs += 1
        if self.fill:
            await toolbox.fill_form_fields(self.fill)
        await toolbox.park_application("required_field_unfillable")
        return FormToolLoopOutcome(
            status="unresolvable_field", reason_code="required_field_unfillable", llm_calls_used=1
        )


def _rig(tmp_path: Path, loop: _ParkingLoop) -> _Rig:
    rig = _Rig(tmp_path)
    rig.service.tool_loop = loop
    return rig


@_sync
async def test_the_loop_does_not_run_when_only_optional_fields_are_empty(tmp_path: Path) -> None:
    loop = _ParkingLoop()
    rig = _rig(tmp_path, loop)
    page = HtmlPage([_form(*_KNOWN, _field("co", "Current Company", req=False), final=True)])
    step = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="resume.pdf")
    assert loop.runs == 0
    assert step.status != "parked"


@_sync
async def test_a_model_park_on_a_complete_page_is_rechecked_not_trusted(tmp_path: Path) -> None:
    loop = _ParkingLoop(fill={"why": "I enjoy building reliable services."})
    rig = _rig(tmp_path, loop)
    page = HtmlPage([_form(*_KNOWN, _field("why", "Why this team?"), final=True)])
    step = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="resume.pdf")
    assert loop.runs == 1
    assert step.status != "parked"
    assert "required_field_unfillable" not in step.reasons


@_sync
async def test_a_model_park_with_a_truly_empty_required_field_still_parks_and_names_it(tmp_path: Path) -> None:
    loop = _ParkingLoop()
    rig = _rig(tmp_path, loop)
    page = HtmlPage([_form(*_KNOWN, _field("why", "Why this team?"), final=True)])
    step = await rig.service.fill(page, rig.job, make_pair("job-0"), None, resume_path="resume.pdf")
    assert loop.runs == 1
    assert step.status == "parked"
    assert "MISSING:Why this team?" in step.reasons
    assert "required_field_unfillable" not in step.reasons
