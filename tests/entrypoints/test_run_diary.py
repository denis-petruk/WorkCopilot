"""Run diary: one anonymized entry per run, one issue per failure, safe private writes, never a changed outcome."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import _job_search, app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import RunDiary, build_run_diary, did_from_run_args
from job_automation.forms.ports import PageError
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import RunReport
from job_automation.jobs.domain.models import Job
from job_automation.jobs.ports import CATALOG_BOARDS, SearchStats
from job_automation.skills.application.service import SkillCatalogService
from job_automation.tailoring.application.service import Decision
from tests.support.forms_rig import _KNOWN, _form
from tests.support.html_page import HtmlPage
from tests.support.offline import seed_candidate
from tests.support.sample_data import sample_forms_candidate, sample_tailor_case

_SLUG = "zeroboard"
_COMPANY, _TITLE_MARK, _RESPONSE, _LABEL = "Quillon Dynamics", "Vantorix", "Xyloquent", "Brindlemoor"
_SECRET = "fiction-secret-Tokvane"
_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
_CV = '<label for="cv">Resume</label><input id="cv" type="file" required>'
_MISSING = f'<label for="q">{_LABEL}</label><input id="q" type="text" required>'
_ARGS = ["run", "--provider", "nvidia", "--greenhouse-board", _SLUG, "--form-site", "greenhouse",
         "--no-submit", "--max-postings", "3"]
_CHECKOUT_DIARY = Path(__file__).resolve().parents[2] / "docs" / "run-diary"


def _markers() -> list[str]:
    person = sample_forms_candidate()["personal_info"]
    resume = sample_tailor_case()["responses"][0]
    return [
        person["first_name"], person["email"], person["phone_number"], person["location"]["city"], "Harbor Tools",
        _COMPANY, _TITLE_MARK, _RESPONSE, _SECRET, "job-boards.greenhouse.io", "https://",
        json.dumps(resume)[40:80],
    ]


def _postings() -> list[dict[str, Any]]:
    return [
        {"id": i, "title": f"Software Engineer {_TITLE_MARK} {marker}", "company_name": _COMPANY,
         "location": {"name": "Remote - Canada"},
         "absolute_url": f"https://job-boards.greenhouse.io/{_SLUG}/jobs/{i}",
         "content": f"Required: {skills}. Team: {marker}." if marker != "Cedar" else None}
        for i, marker, skills in [(1, "Amber", "Python"), (2, "Birch", "Python and SQL"), (3, "Cedar", "Python")]
    ]


def _rig(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page: HtmlPage, *, draft: str = "valid", extract: str = "ok",
    fail: str = "Amber", birch: str = "short", opened: list[str] | None = None,
    wire: list[tuple[str, str]] | None = None,
) -> Path:
    """A bounded offline run: public board, scripted model wire, a fake page. Returns the diary directory.

    The ``draft``/``extract`` knobs and ``page`` apply to the posting named by ``fail`` only; every other posting
    gets a fresh, clean page. ``birch="pass"`` gives Birch a letter that passes the document gate. ``opened``
    collects the apply URL of every form page the run opens; ``wire`` collects (posting marker, schema) per model call.
    """
    root, diary = tmp_path / "data", tmp_path / "diary"
    for name, value in (("APP_DATA_ROOT", str(root)), ("TRACE", "1"), ("NVIDIA_API_KEY", _SECRET),
                        ("RUN_TITLE", "Software Engineer"), ("RUN_LOCATION", "CA"), ("RUN_DIARY_DIR", str(diary))):
        monkeypatch.setenv(f"JOB_AGENT_{name}", value)
    db = SQLiteDatabase(root / "application.db")
    db.apply_migrations()
    seed_candidate(db)
    SkillCatalogService(SQLiteSkillRepository(db)).ensure_seeded()

    def dispatch(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        usage = {"prompt_tokens": 8, "completion_tokens": 5}
        if "tools" in body:  # the form tool loop: draft the open answer once, then finish
            first = not any(m.get("role") == "tool" for m in body["messages"])
            call = {"id": "c1", "type": "function",
                    "function": {"name": "draft_open_response", "arguments": json.dumps({"field_ids": ["why"]})}}
            message = {"content": "", "tool_calls": [call]} if first else {"content": f"Done {_RESPONSE}."}
            return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage})
        text = json.dumps(body["messages"])
        marker = next((w for w in ("Amber", "Birch") if w in text), "")
        fmt = body.get("response_format") or {}
        if fmt.get("type") == "json_schema":
            schema = fmt["json_schema"]["name"]
        else:
            shape = json.loads(body["messages"][0]["content"].split("matching this schema: ", 1)[1])
            props = set(shape["properties"])
            schema = ("JobModelExtraction" if "required_skills" in props else "_DraftDTO" if "resume" in props
                      else "_LetterDTO" if props == {"letter"} else "form")
        failing = marker == fail
        if wire is not None:
            wire.append((marker, schema))
        if schema == "JobModelExtraction" and extract == "timeout" and failing:
            raise httpx.ReadTimeout("scripted timeout", request=req)
        if schema == "JobModelExtraction":
            skills = ["Python", "SQL"] if marker == "Birch" else ["Python"]
            content = json.dumps({"required_skills": [{"name": s} for s in skills]})
        elif schema == "_DraftDTO" and draft == "invalid" and failing:
            content = f"not json {_RESPONSE}"
        elif schema == "_DraftDTO" and draft == "unavailable" and failing:
            return httpx.Response(503, json={"error": "scripted outage"})
        elif schema == "_DraftDTO":
            response = sample_tailor_case()["responses"][0]
            if marker == "Birch" and birch == "short":
                response["letter"] = f"Too short {_RESPONSE}."
            if draft == "charset" and failing:
                response["letter"] += " \u6f22"  # a CJK glyph: outside WinAnsi, the PDF writer refuses it
            content = json.dumps(response)
        elif schema == "_LetterDTO":
            content = json.dumps({"letter": f"Still short {_RESPONSE}."})
        else:
            content = json.dumps({"answers": [{"id": "why", "value": f"I enjoy building {_RESPONSE} services."}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "usage": usage})

    async def board(self: object, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"https://boards-api.greenhouse.io/v1/boards/{_SLUG}/jobs"
        return httpx.Response(200, json={"jobs": _postings()})

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("application, checkpoint or resolve capability constructed")

    for name in ("ChromeJDPage", "build_resolve_service", "SQLiteOutcomeStore", "SQLiteSubmitLedger", "open_run_state"):
        monkeypatch.setattr(bootstrap, name, forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", board)
    wired = httpx.MockTransport(dispatch)
    monkeypatch.setattr(
        bootstrap, "NvidiaLLMAdapter", partial(NvidiaLLMAdapter, async_transport=wired, sync_transport=wired)
    )

    @asynccontextmanager
    async def browser(settings: object, job: Job, text: str, *, resume_pdf: Path | None = None
                      ) -> AsyncIterator[tuple[HtmlPage, str]]:
        if opened is not None:
            opened.append(job.apply_page)
        given = page if fail in job.posting.title else HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)])
        yield given, str(resume_pdf)

    async def review(pair: object) -> Decision:
        return Decision("approve")

    monkeypatch.setattr(_job_search, "_browser", browser)
    monkeypatch.setattr(_job_search, "_terminal_review", review)
    monkeypatch.setattr(_job_search, "_manual_handoff", lambda: None)
    return diary


def _text(diary: Path) -> str:
    files = list(diary.glob("*.md"))
    assert len(files) == 1 and re.fullmatch(r"\d{4}-\d{2}\.md", files[0].name)
    return files[0].read_text(encoding="utf-8")


def _entries(text: str) -> list[str]:
    return re.findall(r"^## .*$", text, flags=re.MULTILINE)


def _issues(text: str) -> list[tuple[str, str, str]]:
    return re.findall(r"^### Issue `([0-9a-f]{8})` · `([^`]+)` at `([^`]+)`$", text, flags=re.MULTILINE)


class _FailingPage(HtmlPage):
    async def fill(self, field_id: str, value: str) -> None:
        if field_id == "why":  # a fill code that still stops a bounded run (not a per-posting park)
            raise PageError("option_not_selected", "fill", "why")
        await super().fill(field_id, value)


def _assert_private(text: str) -> None:
    for marker in _markers():
        assert marker.casefold() not in text.casefold(), marker
    labels = set(re.findall(r"`([a-z0-9_-]+#[0-9a-f]{8})`", text))
    assert labels and all(label.startswith(f"{_SLUG}#") for label in labels)


@pytest.mark.parametrize("form", ["clean", "missing"])
def test_run_appends_one_entry_with_did_expected_actual(
    form: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S44D-01 (success and park), S44D-03 (run part)
    parts = (*_KNOWN, _CV, _WHY) if form == "clean" else (*_KNOWN, _CV, _MISSING)
    diary = _rig(monkeypatch, tmp_path, HtmlPage([_form(*parts, final=True)]))
    assert app.main(_ARGS) == 0
    report = json.loads(Path(json.loads(capsys.readouterr().out.splitlines()[-1])["report"]).read_text())
    text = _text(diary)
    assert text.startswith("# Run diary ") and len(_entries(text)) == 1
    assert f"· `run` · run `{report['run_id']}`" in text
    assert (f"- **Did:** `run --provider nvidia --greenhouse-board {_SLUG} --form-site greenhouse --no-submit"
            " --max-postings 3`") in text
    assert "- **Expected:** every eligible posting reaches `NO_SUBMIT`" in text
    assert f"model calls {report['model_calls']};" in text and "tailored 2" in text
    assert "  - Search: boards listed 1; boards failed 0; descriptions fetched 0." in text  # inline rows: 0 GETs
    assert "tailoring `tailoring-draft-v" in text and "graph `" in text and "résumé extraction `" in text
    rows = [line for line in text.splitlines() if line.startswith(f"| `{_SLUG}#")]
    assert len(rows) == 3
    assert "`DOCS:letter_length`" in text  # the gate-parked posting is an issue from the report
    if form == "clean":
        assert "stopped `after_form`" in text and "form `cancelled` (`NO_SUBMIT`)" in text
        assert [code for _, code, _ in _issues(text)] == ["DOCS:letter_length"]
    else:
        assert sorted(code for _, code, _ in _issues(text)) == ["DOCS:letter_length", "MISSING"]
        assert _LABEL not in text  # a MISSING reason never carries its question
    _assert_private(text)


def test_stop_error_page_error_is_one_issue_with_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S44D-01 (error), S44D-02 (form PageError)
    diary = _rig(monkeypatch, tmp_path, _FailingPage([_form(*_KNOWN, _CV, _WHY, final=True)]))
    assert app.main(_ARGS) == 1
    text = _text(diary)
    assert len(_entries(text)) == 1 and "stopped `error`" in text
    issues = _issues(text)
    page_issues = [i for i in issues if i[1] == "option_not_selected"]
    assert len(page_issues) == 1 and page_issues[0][2] == "form"
    assert "- Exception: `PageError`" in text and 'id "why"' in text
    assert re.search(r"`src/job_automation/[\w/]+\.py:\d+`", text)
    _assert_private(text)


def test_draft_schema_failure_has_reason_tokens_and_stable_fingerprint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-02 (tailoring _DraftDTO, fingerprint)
    diary = _rig(monkeypatch, tmp_path, HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)]), draft="invalid")
    first = app.main(_ARGS)
    second = app.main(_ARGS)
    assert first == second == 0  # 44e: the failing posting is parked and the bounded run goes on
    text = _text(diary)
    assert len(_entries(text)) == 2
    schema = [i for i in _issues(text) if i[2] == "tailor"]
    assert len(schema) == 2 and schema[0] == schema[1]  # same code, node and fingerprint across runs
    assert "- Exception: `LLMSchemaError`" in text
    assert "schema reason `invalid_json`" in text and "completion tokens 5" in text
    assert "`tailor:schema_invalid`" in text  # the posting row names the parked step
    _assert_private(text)


def test_scoring_failure_is_one_issue_naming_its_posting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-02 regression (live): a timeout before tailoring has no active posting, only the scored key
    diary = _rig(monkeypatch, tmp_path, HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)]), extract="timeout")
    assert app.main(_ARGS) == 0  # 44e: the posting is parked at extract and the bounded run goes on
    text = _text(diary)
    issues = _issues(text)
    timeouts = [(code, node) for _, code, node in issues if node == "extract"]
    assert timeouts == [("LLMTimeout", "extract")]  # no second report entry for the parked posting
    assert re.search(rf"^- Posting: `{_SLUG}#[0-9a-f]{{8}}`$", text, flags=re.MULTILINE)
    assert "`extract:timeout`" in text  # the posting row keeps its reason
    _assert_private(text)


def test_unexpected_exception_is_recorded_then_reraised_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-02 (unexpected RuntimeError)
    diary = _rig(monkeypatch, tmp_path, HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)]))
    boom = RuntimeError(f"secret {_RESPONSE} {_COMPANY}")

    @asynccontextmanager
    async def broken(settings: object, job: object, text: str, *, resume_pdf: Path | None = None
                     ) -> AsyncIterator[tuple[HtmlPage, str]]:
        raise boom
        yield  # pragma: no cover

    monkeypatch.setattr(_job_search, "_browser", broken)
    with pytest.raises(RuntimeError) as raised:
        app.main(_ARGS)
    assert raised.value is boom
    text = _text(diary)
    assert len(_entries(text)) == 1 and "unexpected `RuntimeError`" in text
    issues = _issues(text)
    assert len(issues) == 1 and issues[0][1] == "RuntimeError"
    assert re.search(r"`src/job_automation/[\w/]+\.py:\d+`", text)
    _assert_private(text)


def _report() -> RunReport:
    return RunReport(run_id="r1", last_step="search", stopped="no_postings", next_step="Nothing to do.")


def test_catalog_run_records_search_counts_and_catalog_label(tmp_path: Path) -> None:  # S45A-05
    diary = RunDiary(tmp_path)
    diary.start(CATALOG_BOARDS)
    did = did_from_run_args(argparse.Namespace(greenhouse_board=CATALOG_BOARDS, no_form=True))
    stats = SearchStats(boards_listed=231, boards_failed=4, descriptions_fetched=7)
    diary.record_run(did, _report().model_copy(update={"search": stats}))
    text = _text(tmp_path)
    assert "- **Did:** `run --greenhouse-board catalog --no-form`" in text
    assert "  - Search: boards listed 231; boards failed 4; descriptions fetched 7." in text
    assert diary.source == "catalog"


def test_single_word_messages_never_pass_as_codes(tmp_path: Path) -> None:  # S44D-03
    diary = RunDiary(tmp_path)
    diary.start(_SLUG)
    try:
        raise ValueError(_LABEL)
    except ValueError as exc:
        diary.collect(exc, "tailor", "k1", _COMPANY, "Engineer")
    report = _report().model_copy(update={"stopped": "error", "error": f"ValueError: {_LABEL}"})
    diary.record_run(None, report)
    text = _text(tmp_path)
    assert _LABEL not in text and "error `ValueError`" in text
    assert [code for _, code, _ in _issues(text)] == ["ValueError"]


def test_write_safety_mode_symlink_and_unwritable(tmp_path: Path) -> None:  # S44D-04
    fresh = RunDiary(tmp_path / "fresh")
    fresh.record_run(None, _report())
    [created] = (tmp_path / "fresh").glob("*.md")
    assert stat.S_IMODE(created.stat().st_mode) == 0o600

    checked_out = tmp_path / "tracked"
    checked_out.mkdir(mode=0o700)
    month = created.name
    (checked_out / month).write_text("# Run diary\n\n", encoding="utf-8")
    os.chmod(checked_out / month, 0o644)  # how git recreates a tracked file
    RunDiary(checked_out).record_run(None, _report())
    assert stat.S_IMODE((checked_out / month).stat().st_mode) == 0o600
    assert len(_entries((checked_out / month).read_text())) == 1

    target = tmp_path / "elsewhere.md"
    target.write_text("keep\n", encoding="utf-8")
    linked = tmp_path / "linked"
    linked.mkdir(mode=0o700)
    (linked / month).symlink_to(target)
    RunDiary(linked).record_run(None, _report())
    assert target.read_text() == "keep\n"
    (tmp_path / "dir-link").symlink_to(checked_out, target_is_directory=True)
    RunDiary(tmp_path / "dir-link").record_run(None, _report())
    assert len(_entries((checked_out / month).read_text())) == 1

    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        RunDiary(locked).record_run(None, _report())  # swallowed: never raises
        assert not list(locked.iterdir())
    finally:
        locked.chmod(0o700)


def test_unwritable_diary_keeps_outcome_and_exit_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # S44D-04
    _rig(monkeypatch, tmp_path / "on", HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)]))
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("JOB_AGENT_RUN_DIARY_DIR", str(blocked / "diary"))
    assert app.main(_ARGS) == 0
    with_diary = json.loads(Path(json.loads(capsys.readouterr().out.splitlines()[-1])["report"]).read_text())
    off = _rig(monkeypatch, tmp_path / "off", HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)]))  # a cold cache too
    monkeypatch.setattr(_job_search, "build_run_diary", lambda settings: None)  # the same run without a diary
    assert app.main(_ARGS) == 0
    without = json.loads(Path(json.loads(capsys.readouterr().out.splitlines()[-1])["report"]).read_text())
    assert not off.exists()
    assert with_diary["model_calls"] == without["model_calls"] and with_diary["stopped"] == without["stopped"]
    assert [p["status"] for p in with_diary["postings"]] == [p["status"] for p in without["postings"]]


def test_trace_off_builds_no_diary(monkeypatch: pytest.MonkeyPatch) -> None:  # S44D-04
    assert isinstance(build_run_diary(AppSettings()), RunDiary)
    monkeypatch.setenv("JOB_AGENT_TRACE", "0")
    assert build_run_diary(AppSettings()) is None


def test_suite_never_writes_the_checkout_diary(monkeypatch: pytest.MonkeyPatch) -> None:  # S44D-04
    assert not AppSettings().diary_dir().resolve().is_relative_to(_CHECKOUT_DIARY.parent.parent)
    monkeypatch.delenv("JOB_AGENT_RUN_DIARY_DIR")
    assert AppSettings().diary_dir() == _CHECKOUT_DIARY
    with pytest.raises(ValueError):
        AppSettings(run_diary_dir=Path("/tmp/a/../b"))
