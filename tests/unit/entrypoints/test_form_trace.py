"""S41-07: form traces contain only structural details."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from job_automation.benchmarks.forms import HtmlPage
from job_automation.forms.application.service import form_trace
from tests.support.forms_rig import _field, _form, _Rig, _sync


@_sync
async def test_form_trace_fields_nonpii(tmp_path: Path) -> None:
    records: list[dict[str, Any]] = []
    rig = _Rig(tmp_path)
    rig.service.trace = form_trace(records.append)
    await rig.service.fill_page(rig.job, HtmlPage([_form(_field("x", "Secret label", req=False))]))
    assert records
    for record in records:
        assert record["event"] == "form_page_answers"
        assert datetime.fromisoformat(record["ts"]).utcoffset() == timedelta(0)
        assert record["workflow"] == "form"
        assert set(record["detail"]) == {"page", "fields_count", "action", "reason"}
        assert type(record["detail"]["page"]) is int
        assert type(record["detail"]["fields_count"]) is int
        assert "Secret label" not in str(record)


def test_form_trace_fallbacks() -> None:
    records: list[dict[str, Any]] = []
    form_trace(records.append)("form_page_answers", {"url": "https://secret.invalid", "value": "secret"})
    assert records[0]["detail"] == {"page": 0, "fields_count": 0, "action": "none", "reason": ""}
    assert "secret" not in str(records)
