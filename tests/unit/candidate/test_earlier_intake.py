"""A résumé loaded before lines were checked must be reviewed again before the next model call (synthetic)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from job_automation.entrypoints import _intake, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import CandidateNotReadyError, SendReviewRequiredError
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMMessage, LLMPriority, LLMRequest
from tests.support.web_rig import SyntheticExtract, resume_pdf


def _request() -> LLMRequest:
    return LLMRequest(
        request_id=RequestId("r"), schema_name="x", model_role="MODEL_FORM", priority=LLMPriority.APPLICATION,
        max_tokens=10, timeout_s=1, messages=(LLMMessage(role="user", content="hello"),),
    )  # fmt: skip


class _Never:
    async def invoke(self, request: Any, schema: Any) -> Any:
        raise AssertionError("sent")


def test_an_earlier_profile_blocks_model_calls_until_the_resume_is_reviewed_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(resume_pdf())
    app.load_resume(settings, resume, llm_port=SyntheticExtract(), private_lines=())
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    with database.transaction() as con:  # as an earlier version left it, with a line it should not hold
        con.execute(
            "UPDATE candidates SET payload_json = json_remove(json_set(payload_json, '$.interests',"
            " json('[\"zzwithheld\"]')), '$.send_review_version')"
        )
    ready = bootstrap._ready(SQLiteCandidateRepository(database), SQLiteSkillRepository(database))
    assert ready() == "candidate:resume_review_required"  # a run stops before its first posting
    guard = bootstrap._guarded(settings, _Never())
    with pytest.raises(CandidateNotReadyError, match="^candidate:resume_review_required$"):
        asyncio.run(guard.invoke(_request(), LLMRequest))
    with pytest.raises(SendReviewRequiredError) as preview:  # told before anything is replaced
        app.load_resume(settings, resume, llm_port=SyntheticExtract())
    assert any(line.startswith(("Work:", "Skills:", "Interests:")) for line in preview.value.replaced)
    assert "Interests: zzwithheld" in preview.value.replaced
    _intake.review_send(preview.value, lambda _prompt: "q")
    shown = capsys.readouterr().out
    assert "including any change you made" in shown and "zzwithheld" in shown
    reloaded = app.load_resume(settings, resume, llm_port=SyntheticExtract(), private_lines=())  # same file
    assert "zzwithheld" not in reloaded.model_dump_json() and reloaded.send_review_version
