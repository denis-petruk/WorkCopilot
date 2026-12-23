"""A résumé loaded before lines were checked must be reviewed again before the next model call (synthetic)."""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import CandidateNotReadyError, SendReviewRequiredError
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMMessage, LLMPriority, LLMRequest, LLMResult
from tests.support.web_rig import SyntheticExtract, read_resume, resume_pdf


def _request() -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("r"), schema_name="x", model_role="MODEL_WRITER", priority=LLMPriority.APPLICATION,
        max_tokens=10, timeout_s=1, messages=(LLMMessage(role="user", content="hello"),),
    )  # fmt: skip


class _Never:
    async def invoke(self, request: Any, schema: Any) -> Any:
        raise AssertionError("sent")


def test_an_earlier_profile_blocks_model_calls_until_the_resume_is_reviewed_again(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    read_resume(settings, resume_pdf(), private=[])
    with SQLiteDatabase(settings.app_data_root / "application.db").transaction() as con:
        con.execute(  # as an earlier version left it, with a line it should not hold
            "UPDATE candidates SET payload_json = json_remove(json_set(payload_json, '$.interests',"
            " json('[\"zzwithheld\"]')), '$.send_review_version')"
        )
    guard = bootstrap._guarded(settings, _Never())
    with pytest.raises(CandidateNotReadyError, match="^candidate:resume_review_required$"):
        asyncio.run(guard.invoke(_request(), LLMRequest))
    with pytest.raises(SendReviewRequiredError) as preview:  # told before anything is replaced
        read_resume(settings, resume_pdf())
    assert "Interests: zzwithheld" in preview.value.replaced
    reloaded = read_resume(settings, resume_pdf(), private=[])  # same file
    assert "zzwithheld" not in reloaded.model_dump_json() and reloaded.send_review_version


class _Faithful(SyntheticExtract):
    """Returns a highlight only when it was sent."""

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        result = await super().invoke(request, schema)
        if any("internal tools" in str(message.content) for message in request.messages):
            return result
        values = result.parsed.model_dump()
        for row in values.get("experience") or []:
            row["highlights"] = []
        return result.model_copy(update={"parsed": schema.model_validate(values)})


def test_a_line_marked_at_a_later_upload_leaves_the_profile_and_stays_marked(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    read = partial(read_resume, settings, resume_pdf(), port=_Faithful(), name="Alex Example")
    first = read(private=[])
    assert first.employment[0].positions[0].highlights
    with pytest.raises(SendReviewRequiredError) as preview:
        read()
    line = next(sent for sent in preview.value.sent if "internal tools" in sent)
    second = read(private=[line])
    assert not any("internal tools" in h for e in second.employment for p in e.positions for h in p.highlights)
    with pytest.raises(SendReviewRequiredError) as again:  # the mark is remembered
        read()
    assert line.strip() in again.value.withheld and line not in again.value.sent
    logs = [path for path in (settings.app_data_root / "traces").glob("*") if path.is_file()]
    assert logs and not [path for path in logs if b"internal tools" in path.read_bytes()]
