"""Run diary: one anonymized entry per round or upload, one issue per failure, and never a changed outcome."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_automation.entrypoints import bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.entrypoints.run_diary import RunDiary, build_run_diary
from job_automation.forms.ports import PageError
from job_automation.infrastructure.llm.resume_parser import RESUME_EXTRACTION_VERSION
from job_automation.jobs.ports import SearchStats
from job_automation.orchestration.run_ports import RunReport
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, SchemaFailure
from tests.support.forms_rig import _KNOWN, _form, _Rig, _sync
from tests.support.html_page import HtmlPage
from tests.support.run_rig import RunRig, run_rig
from tests.support.sample_data import sample_forms_candidate
from tests.support.scripted_wire import reply
from tests.support.web_rig import ScriptedRun, SyntheticExtract, began, serving

_COMPANY, _LABEL, _RESPONSE = "Quillon Dynamics", "Brindlemoor", "Xyloquent"


def _private(text: str) -> None:
    person = sample_forms_candidate()["personal_info"]
    for marker in (person["first_name"], person["email"], person["phone_number"], person["location"]["city"],
                   "Harbor Tools", _COMPANY, "Vantorix", _RESPONSE, "fiction-secret", "greenhouse.io", "https://",
                   "Alex", "alex@example.test", "Built internal tools", str(Path.home())):  # fmt: skip
        assert marker.casefold() not in text.casefold(), marker


def _text(folder: Path) -> str:
    [file] = folder.glob("*.md")
    assert re.fullmatch(r"\d{4}-\d{2}\.md", file.name)
    text = file.read_text(encoding="utf-8")
    _private(text)
    return text


def _entries(text: str) -> list[str]:
    return re.findall(r"^## .* UTC · `(\w+)` · `[\w-]+`$", text, flags=re.MULTILINE)


def _issues(text: str) -> list[tuple[str, str]]:
    return re.findall(r"^### Issue `([^`]+)` at `([^`]+)`$", text, flags=re.MULTILINE)


def _rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **more: Any) -> RunRig:
    rig = run_rig(monkeypatch, tmp_path, **more)
    rig.rows[0].update(company_name=_COMPANY, title="Software Engineer Vantorix")
    return rig


def test_each_round_is_one_entry_of_codes_and_counts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rig = _rig(monkeypatch, tmp_path, extra=f'<label for="q">{_LABEL}</label><input id="q" type="text" required>')
    assert rig.run().ok
    text = _text(tmp_path / "diary")
    assert text.startswith("# Run diary ") and _entries(text) == ["run", "run"]  # the second found nothing left
    assert "applied 1 ·" in text and "  - Search: boards listed 1; boards failed 0; descriptions fetched 0." in text
    assert "tailoring `tailoring-" in text and "graph `" in text and "résumé extraction `" in text
    [row] = [line for line in text.splitlines() if line.startswith("| `job#")]
    assert "| applied | `OWNER_SUBMITTED` |" in row
    assert not _issues(text) and _LABEL not in text  # what the owner had to fill in is their business


@pytest.mark.parametrize(("boom", "code"), [
    (PageError("browser_timeout", "navigate"), "browser_timeout"),
    (RuntimeError(f"secret {_RESPONSE} {_COMPANY}"), "RuntimeError"),
])  # fmt: skip
def test_a_failure_is_one_issue_with_its_source(
    boom: Exception, code: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path)

    def broken(settings: object, url: str) -> None:
        raise boom

    monkeypatch.setattr(bootstrap, "open_chrome", broken)
    if isinstance(boom, PageError):  # costs that job only
        assert rig.run().ok
    else:
        with pytest.raises(RuntimeError) as raised:  # recorded, then raised unchanged
            rig.run()
        assert raised.value is boom
    text = _text(tmp_path / "diary")
    assert _issues(text)[0] == (code, "fill")
    assert bool(re.search(r"- Posting: `job#[0-9a-f]{8}`", text)) is isinstance(boom, PageError)
    assert re.search(r"- Source: `src/job_automation/[\w/]+\.py:\d+`", text)
    assert ("unexpected `RuntimeError`" in text) is not isinstance(boom, PageError)


def test_a_model_answer_that_never_validates_is_described_by_its_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = _rig(monkeypatch, tmp_path)

    def bad(schema: str, text: str) -> httpx.Response | None:
        return reply({"content": f"{_RESPONSE} raw"}) if schema == "JobModelExtraction" else None

    rig.wire.fault = bad
    rig.run()
    text = _text(tmp_path / "diary")
    assert _issues(text)[0] == ("schema", "match")


def _report(**changes: Any) -> RunReport:
    return RunReport(run_id="r1", stopped="nothing_left").model_copy(update=changes)


def test_a_one_word_message_is_not_a_code_and_search_counts_are_kept(tmp_path: Path) -> None:
    diary = RunDiary(tmp_path)
    diary.collect(ValueError(_LABEL), "write", "k1", _COMPANY, "Engineer")
    stats = SearchStats(boards_listed=231, boards_failed=4, descriptions_fetched=7)
    diary.record_run(_report(search=stats, stopped="error", error=f"ValueError: {_LABEL}"))
    text = _text(tmp_path)
    assert "  - Search: boards listed 231; boards failed 4; descriptions fetched 7." in text
    assert _LABEL not in text and "stopped `error`, error `other`" in text
    assert _issues(text) == [("ValueError", "write")] and "`job#?`" in text


def test_a_form_failure_names_its_field_without_the_typed_value(tmp_path: Path) -> None:
    """Custom questions have numeric ids, which the number mask must leave; the employer's name goes."""
    found = PageError("browser_timeout", "fill", "question_31234567002")
    found.label, found.kind = f"Why {_COMPANY}? Call +1 416 555 0100", "text"
    diary = RunDiary(tmp_path)
    diary.collect(found, "fill", "0123456789ab", _COMPANY, "Engineer")
    diary.record_run(_report())
    expected = '- Field: step "fill"; id "question_31234567002"; label "Why <company>? Call <number>"; type "text"'
    assert expected in _text(tmp_path).splitlines()


@_sync
async def test_the_form_service_adds_the_field_and_never_the_value(tmp_path: Path) -> None:
    page = HtmlPage([_form(*_KNOWN, final=True)])
    page.fill_error = "browser_timeout"
    with pytest.raises(PageError) as caught:
        await _Rig(tmp_path).fill(page)
    assert caught.value.label and caught.value.kind == "text"
    assert sample_forms_candidate()["personal_info"]["first_name"] not in repr((caught.value.args, vars(caught.value)))


def test_write_safety_mode_symlink_and_unwritable(tmp_path: Path) -> None:  # S44D-04
    RunDiary(tmp_path / "fresh").record_run(_report())
    [created] = (tmp_path / "fresh").glob("*.md")
    assert stat.S_IMODE(created.stat().st_mode) == 0o600

    month = created.name
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o700)
    (shared / month).write_text("# Run diary\n\n", encoding="utf-8")
    os.chmod(shared / month, 0o644)  # readable by others: nothing is added to it
    RunDiary(shared).record_run(_report())
    assert (shared / month).read_text() == "# Run diary\n\n"

    target = tmp_path / "elsewhere.md"
    target.write_text("keep\n", encoding="utf-8")
    linked = tmp_path / "linked"
    linked.mkdir(mode=0o700)
    (linked / month).symlink_to(target)
    RunDiary(linked).record_run(_report())
    assert target.read_text() == "keep\n"
    (tmp_path / "dir-link").symlink_to(tmp_path / "fresh", target_is_directory=True)
    RunDiary(tmp_path / "dir-link").record_run(_report())
    assert len(_entries(created.read_text())) == 1

    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        RunDiary(locked).record_run(_report())  # swallowed: never raises
        assert not list(locked.iterdir())
    finally:
        locked.chmod(0o700)


@pytest.mark.parametrize("traced", [True, False])
def test_an_unwritable_or_switched_off_diary_changes_nothing(
    traced: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "blocked").write_text("not a directory", encoding="utf-8")
    where = str(tmp_path / ("blocked" if traced else "off") / "diary")
    assert run_rig(monkeypatch, tmp_path, RUN_DIARY_DIR=where, TRACE="1" if traced else "0").run().ok
    assert not Path(where).exists() and (build_run_diary(AppSettings()).directory is None) is not traced


def test_the_diary_lives_in_the_private_data_folder(monkeypatch: pytest.MonkeyPatch) -> None:  # S44D-04
    checkout = Path(__file__).resolve().parents[2]
    assert not AppSettings().diary_dir().resolve().is_relative_to(checkout)
    monkeypatch.delenv("JOB_AGENT_RUN_DIARY_DIR")
    settings = AppSettings()
    assert settings.diary_dir() == settings.app_data_root / "run-diary"
    with pytest.raises(ValueError):
        AppSettings(run_diary_dir=Path("/tmp/a/../b"))


class _Broken(SyntheticExtract):
    async def invoke(self, request: LLMRequest, schema: Any) -> LLMResult:
        error = LLMSchemaError(_RESPONSE, reason=SchemaFailure.SCHEMA_MISMATCH)
        error.completion_tokens = 321
        raise error


@pytest.mark.parametrize("broken", [False, True])
def test_reading_a_resume_is_one_private_entry(
    broken: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    folder = tmp_path / "diary"
    monkeypatch.setenv("JOB_AGENT_RUN_DIARY_DIR", str(folder))
    with serving(monkeypatch, ScriptedRun(), _Broken() if broken else None) as page:
        began(page)
        if broken:
            page.server.run.join(10)
            assert "didn’t make sense" in page.state()["run"]["message"]
        else:
            page.decision("review")
    text = _text(folder)
    assert _entries(text) == ["load"] and RESUME_EXTRACTION_VERSION in text
    if broken:
        assert "error `resume:schema_validation`" in text and _issues(text) == [("resume:schema_validation", "load")]
        assert re.search(r"- Source: `src/job_automation/infrastructure/llm/resume_parser\.py:\d+`", text)
    else:
        assert "the profile was saved." in text and not _issues(text)
