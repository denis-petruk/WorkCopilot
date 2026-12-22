"""Run diary for ``load``: one entry per résumé load (saved, review stop or error), anonymized (S44D-01..03)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.entrypoints import app, bootstrap
from job_automation.infrastructure.llm.resume_parser import RESUME_EXTRACTION_VERSION
from job_automation.infrastructure.llm.skill_relation_proposer import SKILL_RELATION_VERSION
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, SchemaFailure, UsageSnapshot

_NAME, _EMAIL, _PHONE = "Zorvath Quellan", "zorvath.marker@example.org", "+1 416 555 0199"
_CITY, _STREET, _FILE = "Kestrelford", "42 Thimblewick Lane", "Plumbrook"
_RESPONSE = "Xyloquent raw model answer"
_RESUME = f"""{_NAME}
{_STREET}, {_CITY}, Canada | {_EMAIL} | {_PHONE}
Experience
Systems Developer — Pine Studio
Toronto, Canada | 2022-05 to Present
- Wrote validation tests.
Projects
Rain Gauge
Education
North Lake College
"""


class _Extract:
    """A scripted extraction model: ``fail`` names the section whose answer never validates."""

    def __init__(self, fail: str | None = None) -> None:
        self.fail = fail
        self.calls: list[str] = []

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        fields = schema.model_json_schema()["properties"]
        section = "experience" if "experience" in fields else "projects" if "projects" in fields else "profile"
        self.calls.append(section)
        if section == self.fail:
            error = LLMSchemaError(_RESPONSE, reason=SchemaFailure.SCHEMA_MISMATCH)
            error.completion_tokens = 321
            raise error
        payload: dict[str, object] = {"complete": True}
        if section == "experience":
            payload["experience"] = [{"company": "Pine Studio", "title": "Systems Developer",
                                      "start_date": "2022-05", "end_date": "Present"}]
        elif section == "projects":
            payload["projects"] = [{"name": "Rain Gauge"}]
        else:
            payload.update(first_name="Zorvath", last_name="Quellan", location_country="Canada",
                           education=[{"institution": "North Lake College"}])
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(payload), model_name="synthetic",
            usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=40),
        )


def _load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, port: _Extract, capsys: pytest.CaptureFixture[str],
    *, trace: bool = True,
) -> tuple[int, str, str]:
    """``main(["load", …])`` on the scripted model; returns exit status, stderr and the diary text."""
    diary = tmp_path / ("diary" if trace else "diary-off")
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / ("data" if trace else "data-off")))
    monkeypatch.setenv("JOB_AGENT_RUN_DIARY_DIR", str(diary))
    monkeypatch.setenv("JOB_AGENT_TRACE", "1" if trace else "0")
    monkeypatch.setenv("JOB_AGENT_MAX_EXTRACT_RETRIES", "0")
    monkeypatch.setenv("JOB_AGENT_LLM_PROVIDER", "ollama")  # the local-model load path (the default is nvidia)
    monkeypatch.setattr(bootstrap, "_llm_adapter", lambda settings, role: port)
    source = tmp_path / f"{_FILE}-resume.txt"
    source.write_text(_RESUME, encoding="utf-8")
    monkeypatch.setattr(app, "_terminal_ask", lambda: lambda prompt: "")  # the owner sends what is shown
    status = app.main(["load", str(source)])
    err = capsys.readouterr().err
    files = sorted(diary.glob("*.md"))
    assert len(files) == (1 if trace else 0)
    return status, err, files[0].read_text(encoding="utf-8") if files else ""


def _assert_private(text: str) -> None:  # S44D-03 (load)
    for marker in (_NAME, "Zorvath", "Quellan", _EMAIL, _PHONE, "555 0199", _CITY, _STREET, "Thimblewick",
                   _FILE, _RESPONSE, "Xyloquent", str(Path.home())):
        assert marker.casefold() not in text.casefold(), marker


def _issues(text: str) -> list[tuple[str, str, str]]:
    return re.findall(r"^### Issue `([0-9a-f]{8})` · `([^`]+)` at `([^`]+)`$", text, flags=re.MULTILINE)


def test_schema_failure_writes_load_and_issue_entry_and_keeps_exit_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:  # S44D-02 (load schema_validation), S44D-01 (load error)
    status_off, err_off, _ = _load(monkeypatch, tmp_path, _Extract(fail="projects"), capsys, trace=False)
    port = _Extract(fail="projects")
    status, err, text = _load(monkeypatch, tmp_path, port, capsys)

    assert (status, err) == (status_off, err_off) == (1, "resume:schema_validation\n")
    assert len(re.findall(r"^## .*$", text, flags=re.MULTILINE)) == 1
    assert re.search(r"^## .* · `load` · load `load-\d{8}T\d{6}Z`$", text, flags=re.MULTILINE)
    assert "- **Did:** `load --provider ollama`" in text
    assert "- **Expected:** the profile is saved with no review stop." in text
    assert "- **Actual:** error `resume:schema_validation`." in text
    assert f"  - Model calls {len(port.calls)}." in text and len(port.calls) == 3
    assert RESUME_EXTRACTION_VERSION in text and SKILL_RELATION_VERSION in text
    [(fp, code, node)] = _issues(text)
    assert (code, node) == ("resume:schema_validation", "load:extract")
    assert "- Exception: `LLMSchemaError`" in text
    assert "- Model output: section `Projects`, schema reason `schema_mismatch`, completion tokens 321" in text
    assert re.search(r"- Source: `src/job_automation/infrastructure/llm/resume_parser\.py:\d+`", text)
    _assert_private(text)

    (tmp_path / "again").mkdir()
    _, _, again = _load(monkeypatch, tmp_path / "again", _Extract(fail="projects"), capsys)
    assert _issues(again)[0][0] == fp  # the same failure keeps its fingerprint


def test_review_stop_writes_role_review_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:  # S44D-01 (load review stop)
    port = _Extract(fail="experience")
    status, err, text = _load(monkeypatch, tmp_path, port, capsys)
    assert (status, err) == (1, "candidate:role_review_required\n")
    assert "- **Actual:** review stop `candidate:role_review_required`." in text
    assert [(c, n) for _, c, n in _issues(text)] == [("candidate:role_review_required", "load:review")]
    assert f"  - Model calls {len(port.calls)}." in text
    _assert_private(text)


def test_saved_load_counts_model_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:  # S44D-01 (load saved)
    port = _Extract()
    status, _, text = _load(monkeypatch, tmp_path, port, capsys)
    assert status == 0
    assert "- **Actual:** the profile was saved." in text
    assert f"  - Model calls {len(port.calls)}." in text and port.calls
    assert not _issues(text)
    _assert_private(text)
