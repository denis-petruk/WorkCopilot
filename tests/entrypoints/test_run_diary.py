"""Run diary: one anonymized entry per run or load, one issue per failure, private writes, never a changed outcome."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from job_automation.entrypoints import _auto, _job_search, app, bootstrap
from job_automation.entrypoints._prompts import HandoffResult
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import Did, RunDiary, build_run_diary
from job_automation.forms.application.toolbox import FormToolbox, SecretVault
from job_automation.forms.ports import PageError
from job_automation.infrastructure.llm.resume_parser import RESUME_EXTRACTION_VERSION
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import RunReport
from job_automation.jobs.domain.models import Job
from job_automation.jobs.ports import CATALOG_BOARDS, SearchStats
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, SchemaFailure, UsageSnapshot
from tests.integration.test_auto_run import _Owner as _Person
from tests.support.forms_rig import _KNOWN, _form, _sync
from tests.support.html_page import HtmlPage
from tests.support.offline import board_row, seeded_database
from tests.support.sample_data import build_candidate, sample_forms_candidate, sample_tailor_case
from tests.support.scripted_wire import draft_open_answer, install, reply, schema_of

_SLUG = "zeroboard"
_COMPANY, _TITLE_MARK, _RESPONSE, _LABEL = "Quillon Dynamics", "Vantorix", "Xyloquent", "Brindlemoor"
_SECRET = "fiction-secret-Tokvane"
_WHY = '<label for="why">Why us?</label><textarea id="why" required></textarea>'
_CV = '<label for="cv">Resume</label><input id="cv" type="file" required>'
_MISSING = f'<label for="q">{_LABEL}</label><input id="q" type="text" required>'
_CITY = sample_forms_candidate()["personal_info"]["location"]["city"]


def _markers() -> list[str]:
    person = sample_forms_candidate()["personal_info"]
    resume = sample_tailor_case()["responses"][0]
    return [
        person["first_name"], person["email"], person["phone_number"], person["location"]["city"], "Harbor Tools",
        _COMPANY, _TITLE_MARK, _RESPONSE, _SECRET, "job-boards.greenhouse.io", "https://",
        json.dumps(resume)[40:80],
    ]


def _postings() -> list[dict[str, Any]]:
    """Amber is listed twice (one posting) and Violet lies beyond a limit of three; Cedar has no description."""
    return [
        board_row(_SLUG, i, f"Software Engineer {_TITLE_MARK} {marker}", _COMPANY,
                  f"Required: {skills}. Team: {marker}." if marker != "Cedar" else None)
        for i, marker, skills in [(1, "Amber", "Python"), (1, "Amber", "Python"), (2, "Birch", "Python and SQL"),
                                  (3, "Cedar", "Python"), (4, "Violet", "Python")]
    ]  # fmt: skip


@dataclass
class _ScriptedModel:
    """The model wire of a run; the knobs act on the posting named by ``fail`` only.

    ``extract="flaky"`` makes Amber refuse the response format and Birch answer once with nonsense;
    ``"at_limit"`` makes both refuse the format first, so Birch runs out of attempts.
    """

    draft: str
    extract: str
    fail: str
    birch: str
    wire: list[tuple[str, str]]

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        if "tools" in body:
            return draft_open_answer(body, f"Done {_RESPONSE}.")
        text = json.dumps(body["messages"])
        marker = next((w for w in ("Amber", "Birch") if w in text), "")
        schema = schema_of(body)
        self.wire.append((marker, schema))
        if schema == "JobModelExtraction":
            return self._extraction(req, marker)
        if schema == "_DraftDTO":
            if marker == self.fail and self.draft == "unavailable":
                return httpx.Response(503, json={"error": "scripted outage"})
            return reply({"content": self._draft(marker)})
        if schema == "_LetterDTO":
            return reply({"content": json.dumps({"letter": f"Still short {_RESPONSE}."})})
        answers = [{"id": "why", "value": f"I enjoy building {_RESPONSE} services."}]
        return reply({"content": json.dumps({"answers": answers})})

    def _extraction(self, req: httpx.Request, marker: str) -> httpx.Response:
        attempt = self.wire.count((marker, "JobModelExtraction"))
        if marker == self.fail:
            if self.extract == "timeout":
                raise httpx.ReadTimeout("scripted timeout", request=req)
            if self.extract == "outage":
                return httpx.Response(503)
            if self.extract == "invalid":
                return reply({"content": "RAW-WITNESS"})
        faults = self.extract in ("flaky", "at_limit")
        if faults and attempt == 1 and (marker == "Amber" or self.extract == "at_limit"):
            return httpx.Response(400, json={"error": {"message": "response_format unsupported"}})
        if faults and marker == "Birch" and attempt == (2 if self.extract == "at_limit" else 1):
            return reply({"content": "invalid synthetic response"})
        skills = ["Python", "SQL"] if marker == "Birch" else ["Python"]
        return reply({"content": json.dumps({"required_skills": [{"name": s} for s in skills]})})

    def _draft(self, marker: str) -> str:
        failing = self.draft if marker == self.fail else ""
        if failing == "invalid":
            return f"not json {_RESPONSE}"
        response = sample_tailor_case()["responses"][0]
        if marker == "Birch" and self.birch == "short":
            response["letter"] = f"Too short {_RESPONSE}."
        if failing == "charset":
            response["letter"] += " \u6f22"  # a CJK glyph: outside WinAnsi, the PDF writer refuses it
        return json.dumps(response)


def _rig(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page: HtmlPage, *, draft: str = "valid", extract: str = "ok",
    fail: str = "Amber", birch: str = "short", opened: list[str] | None = None,
    wire: list[tuple[str, str]] | None = None, profile: dict[str, Any] | None = None,
) -> Path:
    """An offline `auto` setup: public board, scripted model wire, a fake page. Returns the diary directory.

    The ``draft``/``extract`` knobs and ``page`` apply to the posting named by ``fail`` only; every other posting
    gets a fresh, clean page. ``birch="pass"`` gives Birch a letter that passes the document gate. ``opened``
    collects the apply URL of every form page the run opens; ``wire`` collects (posting marker, schema) per model call.
    """
    root, diary = tmp_path / "data", tmp_path / "diary"
    for name, value in (("APP_DATA_ROOT", str(root)), ("TRACE", "1"), ("NVIDIA_API_KEY", _SECRET),
                        ("RUN_TITLE", "Software Engineer"), ("RUN_LOCATION", "CA"), ("RUN_DIARY_DIR", str(diary))):
        monkeypatch.setenv(f"JOB_AGENT_{name}", value)
    seeded_database(root, profile)

    def board(request: httpx.Request) -> list[dict[str, Any]]:
        assert str(request.url) == f"https://boards-api.greenhouse.io/v1/boards/{_SLUG}/jobs"
        return _postings()

    install(monkeypatch, _ScriptedModel(draft, extract, fail, birch, [] if wire is None else wire), board)

    @asynccontextmanager
    async def browser(settings: object, job: Job, *, resume_pdf: Path | None = None
                      ) -> AsyncIterator[tuple[HtmlPage, str]]:
        if opened is not None:
            opened.append(job.apply_page)
        given = page if fail in job.posting.title else HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)])
        yield given, str(resume_pdf)

    monkeypatch.setattr(_job_search, "_browser", browser)
    return diary


class _Declines(_Person):
    async def handoff(self, job_key: str, submitted: Callable[[], bool]) -> HandoffResult:
        return "not_submitted"


def _round() -> RunReport:
    """One round of `auto`, which writes one diary entry; the person approves and never clicks Submit."""
    settings = AppSettings()
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    person = _Declines(lambda: pytest.fail("no page is needed"))
    owner = _auto._Owner(person, lambda event: None, threading.Event())
    return _auto._run_round(
        settings, database, owner, title="Software Engineer", location="CA", greenhouse_board=_SLUG,
        form_sites=frozenset({"greenhouse"}), diary_flags=(),
    )  # fmt: skip


def _text(diary: Path) -> str:
    files = list(diary.glob("*.md"))
    assert len(files) == 1 and re.fullmatch(r"\d{4}-\d{2}\.md", files[0].name)
    return files[0].read_text(encoding="utf-8")


def _entries(text: str) -> list[str]:
    return re.findall(r"^## .*$", text, flags=re.MULTILINE)


def _issues(text: str) -> list[tuple[str, str, str]]:
    return re.findall(r"^### Issue `([0-9a-f]{8})` · `([^`]+)` at `([^`]+)`$", text, flags=re.MULTILINE)


def _assert_private(text: str) -> None:
    for marker in _markers():
        assert marker.casefold() not in text.casefold(), marker
    labels = set(re.findall(r"`([a-z0-9_-]+#[0-9a-f]{8})`", text))
    assert labels and all(label.startswith(f"{_SLUG}#") for label in labels)


@pytest.mark.parametrize("form", ["clean", "missing"])
def test_run_appends_one_entry_with_did_expected_actual(
    form: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-01 (success and park), S44D-03 (run part)
    parts = (*_KNOWN, _CV, _WHY) if form == "clean" else (*_KNOWN, _CV, _MISSING)
    diary = _rig(monkeypatch, tmp_path, HtmlPage([_form(*parts, final=True)]))
    report = _round()
    text = _text(diary)
    assert text.startswith("# Run diary ") and len(_entries(text)) == 1
    assert f"· `auto` · run `{report.run_id}`" in text
    assert "- **Did:** `auto`" in text
    assert "- **Expected:** every matching posting is prepared and handed to the owner." in text
    assert f"model calls {report.model_calls};" in text
    assert "  - Search: boards listed 1; boards failed 0; descriptions fetched 0." in text  # inline rows: 0 GETs
    assert "tailoring `tailoring-draft-v" in text and "graph `" in text and "résumé extraction `" in text
    rows = [line for line in text.splitlines() if line.startswith(f"| `{_SLUG}#")]
    assert rows
    if form == "missing":
        assert "MISSING" in [code for _, code, _ in _issues(text)]
        assert _LABEL not in text  # a MISSING reason never carries its question
    _assert_private(text)


@pytest.mark.parametrize(
    ("boom", "code"),
    [(PageError("option_not_selected", "fill", "why"), "option_not_selected"),
     (RuntimeError(f"secret {_RESPONSE} {_COMPANY}"), "RuntimeError")],
    ids=["page", "bug"],
)  # fmt: skip
def test_an_error_that_stops_the_run_is_one_issue_with_its_source(
    boom: Exception, code: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-01, S44D-02
    diary = _rig(monkeypatch, tmp_path, HtmlPage([]))

    @asynccontextmanager
    async def broken(settings: object, job: object, *, resume_pdf: Path | None = None
                     ) -> AsyncIterator[tuple[HtmlPage, str]]:
        raise boom
        yield  # pragma: no cover

    monkeypatch.setattr(_job_search, "_browser", broken)
    if isinstance(boom, PageError):
        assert _round().stopped == "error"
    else:
        with pytest.raises(RuntimeError) as raised:  # recorded, then re-raised unchanged
            _round()
        assert raised.value is boom
    text = _text(diary)
    assert len(_entries(text)) == 1
    assert ("stopped `error`" if isinstance(boom, PageError) else "unexpected `RuntimeError`") in text
    assert [issue[1] for issue in _issues(text)] == [code]
    assert re.search(r"`(src|tests)/[\w/]+\.py:\d+`", text)
    _assert_private(text)


def _report() -> RunReport:
    return RunReport(run_id="r1", last_step="search", stopped="no_postings", next_step="Nothing to do.")


def test_catalog_counts_are_recorded_and_a_one_word_message_is_not_a_code(tmp_path: Path) -> None:  # S45A-05
    diary = RunDiary(tmp_path)
    diary.start(CATALOG_BOARDS)
    try:
        raise ValueError(_LABEL)
    except ValueError as exc:
        diary.collect(exc, "tailor", "k1", _COMPANY, "Engineer")
    did = Did("auto", ("--watch",))
    stats = SearchStats(boards_listed=231, boards_failed=4, descriptions_fetched=7)
    report = _report().model_copy(update={"search": stats, "stopped": "error", "error": f"ValueError: {_LABEL}"})
    diary.record_run(did, report)
    text = _text(tmp_path)
    assert "- **Did:** `auto --watch`" in text and diary.source == "catalog"
    assert "  - Search: boards listed 231; boards failed 4; descriptions fetched 7." in text
    assert _LABEL not in text and "error `ValueError`" in text  # S44D-03
    assert [code for _, code, _ in _issues(text)] == ["ValueError"]


def test_write_safety_mode_symlink_and_unwritable(tmp_path: Path) -> None:  # S44D-04
    fresh = RunDiary(tmp_path / "fresh")
    fresh.record_run(None, _report())
    [created] = (tmp_path / "fresh").glob("*.md")
    assert stat.S_IMODE(created.stat().st_mode) == 0o600

    month = created.name
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o700)
    (shared / month).write_text("# Run diary\n\n", encoding="utf-8")
    os.chmod(shared / month, 0o644)  # readable by others: nothing is added to it
    RunDiary(shared).record_run(None, _report())
    assert (shared / month).read_text() == "# Run diary\n\n"

    target = tmp_path / "elsewhere.md"
    target.write_text("keep\n", encoding="utf-8")
    linked = tmp_path / "linked"
    linked.mkdir(mode=0o700)
    (linked / month).symlink_to(target)
    RunDiary(linked).record_run(None, _report())
    assert target.read_text() == "keep\n"
    (tmp_path / "dir-link").symlink_to(tmp_path / "fresh", target_is_directory=True)
    RunDiary(tmp_path / "dir-link").record_run(None, _report())
    assert len(_entries(created.read_text())) == 1

    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        RunDiary(locked).record_run(None, _report())  # swallowed: never raises
        assert not list(locked.iterdir())
    finally:
        locked.chmod(0o700)


def test_an_unwritable_diary_keeps_the_exit_status_and_trace_off_writes_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:  # S44D-04
    _rig(monkeypatch, tmp_path, HtmlPage([_form(*_KNOWN, _CV, _WHY, final=True)]))
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("JOB_AGENT_RUN_DIARY_DIR", str(blocked / "diary"))
    assert _round().error == ""
    assert isinstance(build_run_diary(AppSettings()), RunDiary)
    monkeypatch.setenv("JOB_AGENT_TRACE", "0")
    assert build_run_diary(AppSettings()) is None


def test_the_diary_lives_in_the_private_data_folder(monkeypatch: pytest.MonkeyPatch) -> None:  # S44D-04
    checkout = Path(__file__).resolve().parents[2]
    assert not AppSettings().diary_dir().resolve().is_relative_to(checkout)
    monkeypatch.delenv("JOB_AGENT_RUN_DIARY_DIR")
    settings = AppSettings()
    assert settings.diary_dir() == settings.app_data_root / "run-diary"
    with pytest.raises(ValueError):
        AppSettings(run_diary_dir=Path("/tmp/a/../b"))


# --- a form failure names its field without any typed value ---


def _combo(field_id: str, label: str, options: str, *, static: bool) -> str:
    """A combobox whose options appear only once it opens, as on the live board (the snapshot sees a text field)."""
    readonly = " readonly" if static else ""
    return (f'<label for="{field_id}">{label}</label>'
            f'<input id="{field_id}" role="combobox" required{readonly} data-fill-options="{options}">')


def _field_line(tmp_path: Path, combo: str) -> tuple[str, str]:
    """The diary's account of a fill that found no such option, with the typed value and the employer known."""
    candidate = build_candidate(sample_forms_candidate())
    toolbox = FormToolbox(site="greenhouse", page=HtmlPage([_form(combo)]), candidate=candidate)
    field_id = combo.split('for="')[1].split('"')[0]
    with pytest.raises(PageError) as caught:
        asyncio.run(toolbox.fill_form_fields({field_id: "Atlantis"}))
    diary = RunDiary(tmp_path)
    diary.start(_SLUG)
    diary.collect(caught.value, "form", "k1", _COMPANY, f"Software Engineer {_TITLE_MARK}")
    diary.record_run(Did("auto"), _report())
    text = _text(tmp_path)
    _assert_private(text)
    [line] = [line for line in text.splitlines() if line.startswith("- Field: ")]
    return line, text


_OPTIONS = "Springfield|Shelbyville"
_ASKED = "Why do you want to work in this office?"  # a model writes only open questions
_STATIC = f'label "{_ASKED}"; type "text"; options "2"; list "static"; option texts "Springfield; Shelbyville"'


@pytest.mark.parametrize(
    ("combo", "expected", "absent"),
    [
        # live Greenhouse custom questions have numeric ids, which the number mask must leave
        (_combo("question_31234567002", _ASKED, _OPTIONS, static=True),
         f'- Field: step "fill"; id "question_31234567002"; {_STATIC}', "Atlantis"),
        (_combo("ct", _ASKED, _OPTIONS, static=False),
         f'- Field: step "fill"; id "ct"; label "{_ASKED}"; type "text"; options "2"; list "type-ahead"',
         "Springfield"),
        (_combo("op", f"Why do you want to work at {_COMPANY}?", f"{_COMPANY} desk|Front desk", static=True),
         'label "Why do you want to work at <company>?"; type "text"; options "2"; list "static";'
         ' option texts "<company> desk; Front desk"', "Atlantis"),
    ],
    ids=["static", "typeahead_count_only", "company_masked"],
)  # fmt: skip
def test_option_not_found_names_the_field(
    combo: str, expected: str, absent: str, tmp_path: Path
) -> None:  # S44D-02, S44D-03
    line, text = _field_line(tmp_path, combo)
    assert expected in line and absent not in text  # the typed value is never kept
    assert [node for _, code, node in _issues(text) if code == "option_not_found"] == ["form"]
    assert re.search(r"`src/job_automation/forms/application/toolbox\.py:\d+`", text)


@_sync
async def test_toolbox_rebuild_keeps_context_redacts_and_carries_no_value() -> None:
    vault = SecretVault()
    vault.store_credential("Shelbyville")
    label = "Why do you want to work in this office?"  # a model writes only open questions
    page = HtmlPage([_form(_combo("pref", label, "Springfield|Shelbyville", static=True))])
    candidate = build_candidate(sample_forms_candidate())
    toolbox = FormToolbox(site="greenhouse", page=page, candidate=candidate, vault=vault)
    with pytest.raises(PageError) as caught:
        await toolbox.fill_form_fields({"pref": "Atlantis"})
    err = caught.value
    assert PageError.__bases__ == (Exception,)
    assert str(err) == "option_not_found:fill" and err.args == ("option_not_found", "fill", "pref")
    assert (err.label, err.kind, err.option_count, err.typeahead) == (label, "text", 2, False)
    assert err.options[0] == "Springfield" and "Shelbyville" not in err.options  # through the vault
    assert err.frames and all(path.startswith("src/job_automation/") for path, _, _ in err.frames)
    assert "Atlantis" not in repr((err.args, vars(err)))


# --- `load`: one entry per résumé load ---

_NAME, _EMAIL, _PHONE = "Zorvath Quellan", "zorvath.marker@example.org", "+1 416 555 0199"
_CITY_TOWN, _STREET, _FILE = "Kestrelford", "42 Thimblewick Lane", "Plumbrook"
_RESPONSE = "Xyloquent raw model answer"
_RESUME = f"""{_NAME}
{_STREET}, {_CITY_TOWN}, Canada | {_EMAIL} | {_PHONE}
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
    tmp_path.mkdir(exist_ok=True)
    source = tmp_path / f"{_FILE}-resume.txt"
    source.write_text(_RESUME, encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")  # the owner sends what is shown
    status = app.main(["load", str(source)])
    err = capsys.readouterr().err
    files = sorted(diary.glob("*.md"))
    assert len(files) == (1 if trace else 0)
    return status, err, files[0].read_text(encoding="utf-8") if files else ""


def _assert_load_private(text: str) -> None:  # S44D-03 (load)
    for marker in (_NAME, "Zorvath", "Quellan", _EMAIL, _PHONE, "555 0199", _CITY_TOWN, _STREET, "Thimblewick",
                   _FILE, _RESPONSE, "Xyloquent", str(Path.home())):
        assert marker.casefold() not in text.casefold(), marker


@pytest.mark.parametrize(
    ("fail", "status", "err", "actual", "issues"),
    [
        (None, 0, "", "the profile was saved.", []),
        ("experience", 1, "candidate:role_review_required\n", "review stop `candidate:role_review_required`.",
         [("candidate:role_review_required", "load:review")]),
        ("projects", 1, "resume:schema_validation\n", "error `resume:schema_validation`.",
         [("resume:schema_validation", "load:extract")]),
    ],
)  # fmt: skip
def test_load_writes_one_private_entry_and_keeps_its_exit_status(
    fail: str | None, status: int, err: str, actual: str, issues: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:  # S44D-01, S44D-02
    untraced = _load(monkeypatch, tmp_path, _Extract(fail), capsys, trace=False)
    port = _Extract(fail)
    got, printed, text = _load(monkeypatch, tmp_path / "traced", port, capsys)

    assert (got, printed) == (status, untraced[1]) and printed.endswith(err)
    assert re.findall(r"^## .* · `load` · load `load-\d{8}T\d{6}Z`$", text, flags=re.MULTILINE)
    assert len(_entries(text)) == 1 and "- **Did:** `load`" in text
    assert f"- **Actual:** {actual}" in text and f"  - Model calls {len(port.calls)}." in text and port.calls
    assert RESUME_EXTRACTION_VERSION in text
    assert [(code, node) for _, code, node in _issues(text)] == issues
    _assert_load_private(text)
    if fail == "projects":
        assert "- Exception: `LLMSchemaError`" in text
        assert "- Model output: section `Projects`, schema reason `schema_mismatch`, completion tokens 321" in text
        assert re.search(r"- Source: `src/job_automation/infrastructure/llm/resume_parser\.py:\d+`", text)
        again = _load(monkeypatch, tmp_path / "again", _Extract(fail), capsys)[2]
        assert _issues(again)[0][0] == _issues(text)[0][0]  # the same failure keeps its fingerprint
