"""A résumé loaded before lines were checked must be reviewed again before the next model call (synthetic)."""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from job_automation.entrypoints import _intake, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import CandidateNotReadyError, SendReviewRequiredError
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMMessage, LLMPriority, LLMRequest, LLMResult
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


def test_a_line_marked_at_a_later_load_leaves_the_profile_and_stays_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JOB_AGENT_RUN_DIARY_DIR", str(tmp_path / "diary"))
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(resume_pdf())
    load = partial(app.load_resume, settings, resume, llm_port=_Faithful(), owner_name="Ada Example")
    first = load(private_lines=())
    assert first.employment[0].positions[0].highlights
    with pytest.raises(SendReviewRequiredError) as preview:
        load()
    line = next(sent for sent in preview.value.sent if "internal tools" in sent)
    second = load(private_lines=(line,))
    assert not any("internal tools" in h for e in second.employment for p in e.positions for h in p.highlights)
    with pytest.raises(SendReviewRequiredError) as again:  # the mark is remembered
        load()
    assert line.strip() in again.value.withheld and line not in again.value.sent
    logs = [*(tmp_path / "diary").rglob("*"), *settings.app_data_root.rglob("*trace*")]
    assert any(path.is_file() for path in logs)  # the diary and traces never hold a résumé line
    assert not [path for path in logs if path.is_file() and b"internal tools" in path.read_bytes()]
