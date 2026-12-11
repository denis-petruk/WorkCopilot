"""CLI `main` with injected ports: offline search, scripted LLM, run guard."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import NoReturn

import pytest
from pydantic import BaseModel

from job_automation import intake_cli, job_search_cli
from job_automation.config import AppSettings
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.job_search_cli import _ROLES, CliPorts, MissingRolesError
from job_automation.jobs.contracts import ListJobResults
from job_automation.jobs.models import JobPreferencesPayload, SearchScope, SearchTarget
from job_automation.jobs.service import JobSearchService
from job_automation.offline import ScriptedLLM, offline_ports
from job_automation.run_benchmark import _seed
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMError, LLMPriority, LLMRequest
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.service import TailoringService


@pytest.fixture(autouse=True)
def _root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))


def _prefs_file(tmp_path: Path) -> Path:
    payload = JobPreferencesPayload(
        schema_version=1,
        targets=(SearchTarget(title="Python Developer"),),
        scopes=(SearchScope(country_code="CA", work_mode="remote"),),
    )
    path = tmp_path / "prefs.json"
    path.touch(mode=0o600)
    path.write_text(payload.model_dump_json(), encoding="utf-8")
    return path


def test_main_search_offline_writes_results(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: offline search writes ready results."""
    path = _prefs_file(tmp_path)
    db = SQLiteDatabase(tmp_path / "app" / "application.db")
    db.apply_migrations()
    _seed(db, {})  # a confirmed synthetic candidate, as extract leaves it
    ports = offline_ports()
    assert job_search_cli.main(["preferences-create", "--input-file", str(path)], ports=ports) == 0
    created = json.loads(capsys.readouterr().out)
    pid = created["preferences_id"]
    assert job_search_cli.main(["search", "--preferences-id", pid, "--expected-revision", "1"], ports=ports) == 0
    capsys.readouterr()
    assert job_search_cli.main(["results", "--preferences-id", pid], ports=ports) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["ready"] >= 1


def test_scripted_llm_unscripted_prompt_raises() -> None:
    """QTW-02: an unscripted prompt is a typed error."""
    request = LLMRequest(
        request_id=RequestId("r1"), prompt="x", schema_name="Nope", model_role="MODEL_EXTRACT",
        priority=LLMPriority.APPLICATION, max_tokens=10, timeout_s=1,
    )
    with pytest.raises(LLMError, match="offline:unscripted:Nope"):
        asyncio.run(ScriptedLLM().invoke(request, BaseModel))


def test_run_with_ports_without_apply_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: injected ports without --apply are refused."""
    assert job_search_cli.main(["run"], ports=offline_ports()) == 2
    assert "run:offline_needs_apply" in capsys.readouterr().err


def _resume(tmp_path: Path) -> Path:
    path = tmp_path / "resume.txt"
    path.write_text("Alex Example\nCanada\nPython developer.\n", encoding="utf-8")
    return path


def _ready(tmp_path: Path, ports: CliPorts, capsys: pytest.CaptureFixture[str]) -> None:
    """Extract with --yes, then the owner's upfront facts and confirm through the intake commands."""
    argv = ["extract", "--resume-file", str(_resume(tmp_path)), "--yes"]
    assert job_search_cli.main(argv, ports=ports) == 0
    facts = tmp_path / "facts.json"
    facts.touch(mode=0o600)
    facts.write_text(json.dumps({
        "personal_info": {"first_name": "Alex", "last_name": "Example"}, "expected_revision": 1}), encoding="utf-8")
    assert intake_cli.main(["upfront", "--input-file", str(facts)]) == 0
    capsys.readouterr()
    assert intake_cli.main(["status"]) == 0
    revision = json.loads(capsys.readouterr().out)["candidate"]["revision"]
    assert intake_cli.main(["confirm", "--expected-revision", str(revision)]) == 0
    capsys.readouterr()


def _intake_status(capsys: pytest.CaptureFixture[str]) -> str:
    assert intake_cli.main(["status"]) == 0
    return str(json.loads(capsys.readouterr().out)["candidate"]["intake_status"])


def test_extract_yes_leaves_upfront_facts_unconfirmed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: --yes skips only the profile prompt; the profile is not ready until facts are confirmed."""
    argv = ["extract", "--resume-file", str(_resume(tmp_path)), "--yes"]
    assert job_search_cli.main(argv, ports=offline_ports()) == 0
    assert "extract: upfront_facts_pending" in capsys.readouterr().err
    assert _intake_status(capsys) != "ready"


def test_extract_with_owner_facts_is_ready(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: ready through the normal intake path."""
    _ready(tmp_path, offline_ports(), capsys)
    assert _intake_status(capsys) == "ready"


def test_extract_prompt_no_keeps_draft(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: declining the prompt saves nothing."""
    args = job_search_cli.build_parser().parse_args(["extract", "--resume-file", str(_resume(tmp_path))])
    llm = offline_ports().llm["MODEL_EXTRACT"]
    assert job_search_cli._extract(args, AppSettings(), llm_port=llm, confirm=lambda _: "n") == 0
    assert "extract: not_saved" in capsys.readouterr().err
    assert _intake_status(capsys) != "ready"


def test_extract_missing_file_returns_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: a missing résumé is invalid input."""
    argv = ["extract", "--resume-file", str(tmp_path / "missing.txt"), "--yes"]
    assert job_search_cli.main(argv, ports=offline_ports()) == 1
    assert "extract: invalid_input" in capsys.readouterr().err


@pytest.fixture
def _canada_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Work-authorization setup answers for Canada, so `_run` never reads stdin."""
    monkeypatch.setattr(job_search_cli, "_setup_ask", lambda q: "n" if "sponsorship" in q.label else "y")


def _flow(tmp_path: Path, ports: CliPorts, capsys: pytest.CaptureFixture[str]) -> str:
    """Ready profile, document review off, one saved search, search; returns the preferences id."""
    _ready(tmp_path, ports, capsys)
    assert job_search_cli.main(["document-review", "--set", "off"], ports=ports) == 0
    capsys.readouterr()
    assert job_search_cli.main(["preferences-create", "--input-file", str(_prefs_file(tmp_path))], ports=ports) == 0
    pid = str(json.loads(capsys.readouterr().out)["preferences_id"])
    assert job_search_cli.main(["search", "--preferences-id", pid, "--expected-revision", "1"], ports=ports) == 0
    capsys.readouterr()
    return pid


def test_tailor_offline_writes_documents(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: tailoring writes documents under the data root."""
    ports = offline_ports()
    _flow(tmp_path, ports, capsys)
    assert job_search_cli.main(["tailor"], ports=ports) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("HANDOFF ")]
    assert lines
    job_id = json.loads(lines[0].removeprefix("HANDOFF "))["job_id"]
    assert any(job_id in str(f) for f in (tmp_path / "app").rglob("*") if f.is_file())  # saved under the data root


def test_tailor_preferences_errors_return_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: no saved search and several saved searches are distinct typed errors, both exit 1."""
    ports = offline_ports()
    assert job_search_cli.main(["tailor"], ports=ports) == 1
    assert "NoPreferencesError" in capsys.readouterr().err
    _ready(tmp_path, ports, capsys)
    for _ in range(2):
        job_search_cli.main(["preferences-create", "--input-file", str(_prefs_file(tmp_path))], ports=ports)
    assert job_search_cli.main(["tailor"], ports=ports) == 1
    assert "AmbiguousPreferencesError" in capsys.readouterr().err


def test_run_apply_offline_writes_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], _canada_answers: None,
) -> None:
    """QTW-02: run --apply writes a private report."""
    ports = offline_ports()
    _flow(tmp_path, ports, capsys)
    assert job_search_cli.main(["tailor"], ports=ports) == 0
    capsys.readouterr()
    assert job_search_cli.main(["run", "--apply", "--ats", "nomatch"], ports=ports) == 0
    report = Path(json.loads(capsys.readouterr().out)["report"])
    assert report.stat().st_mode & 0o777 == 0o600
    outcomes = [row["outcome"] for row in json.loads(report.read_text(encoding="utf-8"))["postings"]]
    assert "ats_filtered" in outcomes


def test_run_parser_unchanged(capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-03: run flags parse as before; --apply is hidden from help."""
    parser = job_search_cli.build_parser()
    args = parser.parse_args(
        ["run", "--title", "Python Developer", "--location", "CA", "--max-postings", "2", "--ats", "greenhouse"]
    )
    assert (args.title, args.location, args.max_postings, args.ats, args.apply) == (
        "Python Developer", "CA", 2, "greenhouse", False,
    )
    with pytest.raises(SystemExit):
        parser.parse_args(["run", "--help"])
    assert "--apply" not in capsys.readouterr().out


class _Reached(Exception):
    """Raised by the fake open_page: it runs after deliver, so writer calls for one posting are done."""


def test_tailor_writer_calls_match_run_per_posting(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, _canada_answers: None,
) -> None:
    """QTW-02: tailor and run make the same writer calls per posting."""
    counting = {role: CountingLLMPort(ScriptedLLM()) for role in _ROLES}
    ports = replace(offline_ports(), llm=counting)
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "tailor"))
    _flow(tmp_path, ports, capsys)
    assert job_search_cli.main(["tailor"], ports=ports) == 0
    handoffs = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("HANDOFF ")]
    assert len(handoffs) == 1
    tailor_writer = counting["MODEL_WRITER"].dispatched_calls
    counting["MODEL_WRITER"].dispatched_calls = 0

    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "run"))
    _flow(tmp_path, ports, capsys)
    counting["MODEL_WRITER"].dispatched_calls = 0

    def reached(*_: object, **__: object) -> NoReturn:
        raise _Reached

    args = job_search_cli.build_parser().parse_args(["run", "--ats", "127.0.0.1"])
    with pytest.raises(_Reached):
        asyncio.run(
            job_search_cli._run(
                args, AppSettings(), ports=dict(ports.llm), search_port=ports.search, open_page=reached,
            )
        )
    assert counting["MODEL_WRITER"].dispatched_calls == tailor_writer
    assert tailor_writer > 0


def test_run_apply_without_search_port_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: run --apply fails closed without ports or without a search port."""
    for ports in (None, replace(offline_ports(), search=None)):
        assert job_search_cli.main(["run", "--apply"], ports=ports) == 2
        assert "run:apply_needs_ports" in capsys.readouterr().err


def test_ports_missing_role_is_typed_error() -> None:
    """QTW-02: a llm mapping without all three roles is a typed error, not a KeyError."""
    with pytest.raises(MissingRolesError):
        CliPorts(llm={"MODEL_EXTRACT": ScriptedLLM()})


def test_tailor_is_bounded_by_run_max_postings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QTW-02: tailor without --max-postings passes at most run_max_postings of two ready postings to deliver."""
    ports = offline_ports()
    pid = _flow(tmp_path, ports, capsys)
    monkeypatch.setenv("JOB_AGENT_RUN_MAX_POSTINGS", "1")
    real, sizes = JobSearchService.list_results, list[int]()

    def two_ready(self: JobSearchService, preferences_id: str) -> ListJobResults:
        found = real(self, preferences_id)
        return found.model_copy(update={"ready": found.ready * 2})

    async def deliver(_self: object, items: Iterable[object], *_: object) -> list[object]:
        sizes.append(len(list(items)))
        return []

    monkeypatch.setattr(JobSearchService, "list_results", two_ready)
    monkeypatch.setattr(TailoringService, "deliver", deliver)
    assert job_search_cli.main(["tailor", "--preferences-id", pid], ports=ports) == 0
    assert sizes == [1]
