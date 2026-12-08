"""Offline acceptance through composition, real local storage, and a fake LLM port."""

from __future__ import annotations

import asyncio
import getpass
import json
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from job_automation import intake_cli
from job_automation.bootstrap import IntakeContainer, build_intake_container
from job_automation.candidate.intake_contracts import (
    ConfirmReadyCommand,
    ExtractedExperience,
    ExtractedLink,
    ExtractedResume,
    ReviewPatchCommand,
    UpfrontPersonalFactsCommand,
)
from job_automation.candidate.models import (
    AmbiguityResolution,
    ConflictResolution,
    Location,
    PersonalInfo,
    Position,
)
from job_automation.candidate.service import CandidateIntakeService
from job_automation.config import AppSettings
from job_automation.infrastructure.documents.decoder import LocalDocumentDecoder
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import (
    CandidateNotReadyError,
    PersistenceError,
    StaleRevisionError,
)
from job_automation.shared.llm import LLMRequest, LLMResult, LLMTimeout, UsageSnapshot
from job_automation.shared.llm_trace import TraceEvent, TracePublisher

_NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)
_RESUME = b"Mina Example\nExperience: Synthetic Studio, Engineer\nSkills: Python, Rust\n"
_EMAIL = "synthetic-contact@example.invalid"
_PHONE = "416-555-0100"
_DOB = "1995-04-12"
_SENSITIVE = "SYNTHETIC-PRIVATE-CLEARANCE"


class _ExtractionPort:
    def __init__(self) -> None:
        self.calls: list[LLMRequest] = []
        self.hook: Callable[[], Awaitable[None]] | None = None
        self.payload: dict[str, object] = _extraction_payload()

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.calls.append(request)
        if self.hook:
            await self.hook()
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate(self.payload),
            model_name="synthetic-extract",
            usage=UsageSnapshot(calls=1, prompt_tokens=700, completion_tokens=120),
        )


def _extraction_payload(
    *, summary: str = "Initial extracted summary", start: str = "2022-01", extra_skill: str | None = None,
) -> dict[str, object]:
    skills = [{"name": name} for name in ("Python", "Rust")]
    if extra_skill:
        skills.append({"name": extra_skill})
    return {
        "complete": True,
        "first_name": "Mina",
        "middle_name": "Q",
        "last_name": "Example",
        "location_country": None,
        "professional_summary": summary,
        "experience": [{
            "company": "Synthetic Studio",
            "title": "Engineer",
            "start_date": start,
            "end_date": "2024-01",
            "highlights": ["Delivered the synthetic fixture."],
            "skills": ["Python"],
        }],
        "projects": [],
        "skills": skills,
        "education": [],
        "credentials": [],
        "languages": [],
        "interests": [],
        "links": [],
    }


def _upfront(expected_revision: int | None = None, *, city: str = "Fixture City") -> UpfrontPersonalFactsCommand:
    return UpfrontPersonalFactsCommand(
        expected_revision=expected_revision,
        personal_info=PersonalInfo(
            first_name="Mina",
            last_name="Example",
            email=_EMAIL,
            phone_number=_PHONE,
            date_of_birth=date.fromisoformat(_DOB),
            location=Location(country="Canada", city=city),
        ),
    )


def test_intake_restart_resolves_review_and_preserves_human_edits(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path)
    port = _ExtractionPort()
    events: list[TraceEvent] = []
    publisher = TracePublisher(events.append)
    service = build_intake_container(settings, llm_port=port, trace_publisher=publisher, clock=lambda: _NOW).service
    initial = service.submit_upfront_facts(_upfront())
    assert initial.intake_status == "draft" and initial.revision == 1
    assert port.calls == []

    original = _RESUME + f"Email: {_EMAIL}\nDOB: {_DOB}\nSecurity Clearance\n{_SENSITIVE}\n".encode()
    imported, review = asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=original, filename="synthetic.txt", expected_revision=initial.revision,
    ))
    assert imported.intake_status == "in_review" and imported.revision == 2
    assert imported.master_artifact_id and review.base_revision == imported.revision
    assert imported.personal_info.date_of_birth == date.fromisoformat(_DOB)
    assert any(gap.reason == "sensitive_content_requires_local_review" for gap in review.gaps)
    assert not any(gap.blocking for gap in review.gaps)
    assert len(port.calls) == 1
    assert {"call.started", "call.completed"} <= {event.event_type for event in events}
    diagnostics = "\n".join(event.model_dump_json() for event in events)
    for marker in (_EMAIL, _DOB, _PHONE, _SENSITIVE):
        assert marker not in port.calls[0].prompt
        assert marker not in diagnostics

    candidate_id = imported.candidate_id
    rust = next(skill for skill in imported.skills if skill.name == "Rust")
    python = next(skill for skill in imported.skills if skill.name == "Python")
    [position] = imported.employment[0].positions
    assert python.position_ids == [position.position_id]
    edited, _ = service.apply_review_edits(ReviewPatchCommand(
        candidate_id=candidate_id,
        expected_revision=imported.revision,
        professional_summary="Human-confirmed summary",
        delete_entity_ids=(rust.candidate_skill_id,),
        clear_fields=("personal_info.middle_name",),
    ))
    assert edited.personal_info.middle_name is None and [skill.name for skill in edited.skills] == ["Python"]

    revised = _RESUME + b"Updated wording for the synthetic file.\n"
    port.payload = _extraction_payload(summary="New extracted summary", start="2023-01")
    changed, pending = asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=revised, filename="synthetic.txt", expected_revision=edited.revision,
    ))
    assert len(port.calls) == 2
    [conflict] = pending.conflicts
    [ambiguity] = pending.ambiguities
    assert conflict.field_key == "professional_summary"
    assert conflict.incoming_value == "New extracted summary"
    assert ambiguity.candidate_entity_ids == [position.position_id]
    assert isinstance(ambiguity.incoming_entity, Position)
    assert ambiguity.incoming_entity.start_date == "2023-01"

    restarted = build_intake_container(settings, llm_port=port, clock=lambda: _NOW).service
    assert restarted.get_active_state() == (changed, pending)
    with pytest.raises(CandidateNotReadyError):
        restarted.confirm_candidate_ready(ConfirmReadyCommand(
            candidate_id=candidate_id, expected_revision=changed.revision,
        ))
    resolved, resolved_review = restarted.apply_review_edits(ReviewPatchCommand(
        candidate_id=candidate_id,
        expected_revision=changed.revision,
        conflict_resolutions=(ConflictResolution(conflict_id=conflict.conflict_id, action="accept_incoming"),),
        ambiguity_resolutions=(AmbiguityResolution(
            ambiguity_id=ambiguity.ambiguity_id, action="merge_into_existing", target_entity_id=position.position_id,
        ),),
    ))
    assert not any(item.resolution_status == "pending" for item in resolved_review.conflicts)
    assert not any(item.resolution_status == "pending" for item in resolved_review.ambiguities)
    assert not any(gap.blocking for gap in resolved_review.gaps)
    assert resolved.professional_summary == conflict.incoming_value
    assert resolved.employment[0].positions[0].position_id == position.position_id
    assert resolved.employment[0].positions[0].start_date == "2023-01"
    assert resolved.skills[0].position_ids == [position.position_id]
    ready = restarted.confirm_candidate_ready(ConfirmReadyCommand(
        candidate_id=candidate_id, expected_revision=resolved.revision,
    ))
    assert ready.intake_status == "ready"

    with pytest.raises(StaleRevisionError):
        asyncio.run(restarted.ingest_and_extract_resume(
            raw_bytes=revised, filename="synthetic.txt", expected_revision=resolved.revision,
        ))
    identical, _ = asyncio.run(restarted.ingest_and_extract_resume(
        raw_bytes=revised, filename="synthetic.txt", expected_revision=ready.revision,
    ))
    assert identical == ready and len(port.calls) == 2

    new_bytes, _ = asyncio.run(restarted.ingest_and_extract_resume(
        raw_bytes=revised + b"\n", filename="synthetic.txt", expected_revision=ready.revision,
    ))
    assert len(port.calls) == 3
    assert new_bytes.revision == ready.revision + 1 and new_bytes.intake_status == "ready"
    assert new_bytes.master_artifact_id != ready.master_artifact_id
    with SQLiteDatabase(tmp_path / "application.db").transaction(write=False) as db:
        artifacts = dict(db.execute("SELECT artifact_id, status FROM artifacts"))
    assert artifacts[ready.master_artifact_id] == "superseded"
    assert artifacts[new_bytes.master_artifact_id] == "active"

    port.payload = _extraction_payload(summary="New extracted summary", start="2023-01", extra_skill="Go")
    delta, _ = asyncio.run(restarted.ingest_and_extract_resume(
        raw_bytes=revised + b"Skills: Python, Rust, Go\n", filename="synthetic.txt",
        expected_revision=new_bytes.revision,
    ))
    assert len(port.calls) == 4 and delta.intake_status == "in_review"
    assert delta.personal_info.middle_name is None
    assert {skill.name for skill in delta.skills} == {"Python", "Go"}


def test_concurrent_cas_preserves_winning_edit_and_pending_file_lock(tmp_path: Path) -> None:
    async def exercise() -> None:
        settings = AppSettings(app_data_root=tmp_path, artifact_pending_grace_seconds=0)
        port = _ExtractionPort()
        service = build_intake_container(settings, llm_port=port, clock=lambda: _NOW).service
        competitor = build_intake_container(
            settings, llm_port=port, clock=lambda: _NOW + timedelta(hours=1),
        ).service
        initial = service.submit_upfront_facts(_upfront())
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold_inference() -> None:
            entered.set()
            await release.wait()

        port.hook = hold_inference
        task = asyncio.create_task(service.ingest_and_extract_resume(
            raw_bytes=_RESUME, filename="race.txt", expected_revision=initial.revision,
        ))
        database = SQLiteDatabase(tmp_path / "application.db")
        try:
            await asyncio.wait_for(entered.wait(), timeout=3)
            with database.transaction(write=False) as db:
                pending = db.execute("SELECT status, rel_path FROM artifacts").fetchone()
                assert pending is not None and pending["status"] == "pending_import"
                path = tmp_path / pending["rel_path"]
            assert path.read_bytes() == _RESUME
            assert competitor.reconcile_orphan_artifacts() == 0 and path.is_file()
            with pytest.raises(PersistenceError, match="import_in_progress"):
                await competitor.ingest_and_extract_resume(
                    raw_bytes=_RESUME + b"Other bytes", filename="other.txt", expected_revision=initial.revision,
                )
            winning = competitor.submit_upfront_facts(_upfront(initial.revision, city="Updated Fixture City"))
        finally:
            release.set()

        with pytest.raises(StaleRevisionError):
            await task
        state = service.get_active_state()
        assert state is not None and state[0] == winning
        assert winning.revision == initial.revision + 1 and winning.master_artifact_id is None
        assert not path.exists()
        with database.transaction(write=False) as db:
            assert db.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("cancel", [False, True], ids=["timeout", "task-cancelled"])
def test_failure_removes_staged_file_and_row_without_mutating_candidate(tmp_path: Path, cancel: bool) -> None:
    async def exercise() -> None:
        port = _ExtractionPort()
        settings = AppSettings(app_data_root=tmp_path, max_extract_retries=0)
        service = build_intake_container(settings, llm_port=port, clock=lambda: _NOW).service
        candidate = service.submit_upfront_facts(_upfront())
        before = service.get_active_state()
        entered = asyncio.Event()

        async def fail_inference() -> None:
            entered.set()
            if cancel:
                await asyncio.Event().wait()
            raise LLMTimeout("synthetic-failure")

        port.hook = fail_inference
        task = asyncio.create_task(service.ingest_and_extract_resume(
            raw_bytes=_RESUME, filename="failed.txt", expected_revision=candidate.revision,
        ))
        await asyncio.wait_for(entered.wait(), timeout=3)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else LLMTimeout):
            await task

        assert len(port.calls) == 1 and service.get_active_state() == before
        with SQLiteDatabase(tmp_path / "application.db").transaction(write=False) as db:
            assert db.execute("SELECT count(*) FROM artifacts").fetchone()[0] == 0
        assert not list((tmp_path / "artifacts" / "master").iterdir())

    asyncio.run(exercise())


def test_cli_runs_local_upfront_ingest_review_confirm_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    port = _ExtractionPort()
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))

    def offline_container(settings: AppSettings) -> IntakeContainer:
        return build_intake_container(settings, llm_port=port, clock=lambda: _NOW)

    monkeypatch.setattr(intake_cli, "build_intake_container", offline_container)

    command_path = tmp_path / "command.json"
    command_path.touch(mode=0o600)
    command_path.write_text(_upfront().model_dump_json(), encoding="utf-8")
    assert intake_cli.main(["upfront", "--input-file", str(command_path)]) == 0
    output = capsys.readouterr().out
    draft = json.loads(output)["candidate"]
    for value in (_DOB, _EMAIL, _PHONE):
        assert value not in output
    assert draft["revision"] == 1 and port.calls == []

    resume_path = tmp_path / "synthetic.txt"
    resume_path.write_bytes(_RESUME)
    assert intake_cli.main(["ingest", "--resume-file", str(resume_path), "--expected-revision", "1"]) == 0
    imported = json.loads(capsys.readouterr().out)["candidate"]
    assert imported["intake_status"] == "in_review" and len(port.calls) == 1
    command_path.write_text(json.dumps({
        "candidate_id": imported["candidate_id"], "professional_summary": "Reviewed from local CLI",
    }), encoding="utf-8")
    assert intake_cli.main(["review", "--input-file", str(command_path), "--expected-revision", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["candidate"]["professional_summary"] == "Reviewed from local CLI"
    assert intake_cli.main(["confirm", "--expected-revision", "3"]) == 0
    assert json.loads(capsys.readouterr().out)["candidate"]["intake_status"] == "ready"
    assert intake_cli.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["candidate"]["revision"] == 4

    canary = "SYNTHETIC-INVALID-DATE-CANARY"
    command_path.write_text(json.dumps({"personal_info": {"date_of_birth": canary}}), encoding="utf-8")
    assert intake_cli.main(["upfront", "--input-file", str(command_path), "--expected-revision", "4"]) == 1
    failure = capsys.readouterr()
    assert failure.out == "" and failure.err == "intake: invalid_input\n"
    assert canary not in failure.err


def test_validation_diagnostics_never_render_invalid_private_values() -> None:
    canary = "SYNTHETIC-INVALID-PRIVATE-VALUE"
    with pytest.raises(ValidationError) as error:
        UpfrontPersonalFactsCommand.model_validate({"personal_info": {"date_of_birth": canary}})
    assert "date_of_birth" in str(error.value) and canary not in str(error.value)


def test_injected_extraction_cannot_persist_or_display_hard_pii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    canary = "SYNTHETIC-PASSPORT-CANARY"
    address_suffix = "SYNTHETIC-UNIT-CONTINUATION"
    happened = "Maintained the synthetic service"
    texts: list[str] = []

    class InjectedExtraction:
        async def extract(self, text: str) -> ExtractedResume:
            texts.append(text)
            return ExtractedResume(
                professional_summary="Synthetic professional profile",
                experience=[ExtractedExperience(
                    company="Synthetic Studio",
                    title="Engineer",
                    highlights=[happened, f"Passport number: {canary}"],
                )],
            )

    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    service = CandidateIntakeService(
        repository=SQLiteCandidateRepository(database),
        artifact_store=LocalFileArtifactStore(tmp_path),
        decoder=LocalDocumentDecoder(max_bytes=10_000, max_pages=3),
        extractor=InjectedExtraction(),
        clock=lambda: _NOW,
    )
    source = (
        "Mina Example\nAddress: 123 Synthetic Street\n"
        f"  Apt {address_suffix}\n  Fixture City, ON\n  A1A 1A1\n"
        "Experience: Synthetic Studio, Engineer\n"
    )
    candidate, _ = asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=source.encode(), filename="synthetic.txt",
    ))
    assert len(texts) == 1
    assert "Experience: Synthetic Studio, Engineer" in texts[0]
    for marker in ("123 Synthetic Street", address_suffix, "A1A 1A1"):
        assert marker not in texts[0]
    assert candidate.employment[0].positions[0].highlights == [happened]
    with database.transaction(write=False) as db:
        assert canary not in "\n".join(db.iterdump())

    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path))
    assert intake_cli.main(["status"]) == 0
    capture = capsys.readouterr()
    assert happened in capture.out
    assert canary not in capture.out + capture.err


def test_injected_extraction_scrubs_inline_hard_pii_and_contact_markers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    leaked_email = "a@example.invalid"
    happened = "Built offline synthetic tests"

    class InjectedExtraction:
        async def extract(self, text: str) -> ExtractedResume:
            return ExtractedResume(
                professional_summary="Synthetic professional profile",
                experience=[ExtractedExperience(
                    company="Synthetic Studio",
                    title="Engineer",
                    highlights=[happened, f"[REDACTED_HARD_PII] {leaked_email}"],
                )],
            )

    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    service = CandidateIntakeService(
        repository=SQLiteCandidateRepository(database),
        artifact_store=LocalFileArtifactStore(tmp_path),
        decoder=LocalDocumentDecoder(max_bytes=10_000, max_pages=3),
        extractor=InjectedExtraction(),
        clock=lambda: _NOW,
    )
    candidate, _ = asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=_RESUME, filename="synthetic.txt",
    ))
    assert candidate.employment[0].positions[0].highlights == [happened]
    with database.transaction(write=False) as db:
        assert leaked_email not in "\n".join(db.iterdump())

    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path))
    assert intake_cli.main(["status"]) == 0
    capture = capsys.readouterr()
    assert happened in capture.out
    assert leaked_email not in capture.out + capture.err


def test_invalid_extra_key_is_not_exposed_by_command_validation() -> None:
    canary = "SYNTHETIC-PRIVATE-EXTRA-KEY"
    with pytest.raises(ValidationError, match="candidate:invalid_fields") as error:
        UpfrontPersonalFactsCommand.model_validate({"personal_info": {canary: "synthetic fixture"}})
    assert canary not in str(error.value)
    assert canary not in repr(error.value.errors(include_input=False))


def test_reimport_with_extraction_notices_on_merged_deferred_and_tombstoned_roles_commits_cleanly(
    tmp_path: Path,
) -> None:
    settings = AppSettings(app_data_root=tmp_path)
    port = _ExtractionPort()
    port.payload = {
        **_extraction_payload(),
        "experience": [
            {
                "company": "Synthetic Studio",
                "title": "Engineer",
                "start_date": "2022-01",
                "end_date": "2024-01",
                "highlights": ["Delivered the synthetic fixture."],
                "skills": ["Python"],
            },
            {
                "company": "Synthetic Studio",
                "title": "Intern",
            },
        ],
    }
    service = build_intake_container(settings, llm_port=port, clock=lambda: _NOW).service
    initial = service.submit_upfront_facts(_upfront())
    imported, _ = asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=_RESUME, filename="v1.txt", expected_revision=initial.revision,
    ))
    eng_pos = next(pos for pos in imported.employment[0].positions if pos.title == "Engineer")
    intern_pos = next(pos for pos in imported.employment[0].positions if pos.title == "Intern")
    deleted, _ = service.apply_review_edits(ReviewPatchCommand(
        candidate_id=imported.candidate_id,
        expected_revision=imported.revision,
        delete_entity_ids=(intern_pos.position_id,),
    ))

    port.payload = {
        **_extraction_payload(),
        "experience": [
            {
                "company": "Synthetic Studio",
                "title": "Engineer",
                "employment_type": "Built checks and measured review time.",
                "start_date": "2022-01",
                "end_date": "2024-01",
            },
            {
                "company": "Synthetic Studio",
                "title": "Engineer",
                "employment_type": "Led synthetic reviews for every release.",
                "start_date": "2022-04",
                "end_date": "2024-01",
            },
            {
                "company": "Synthetic Studio",
                "title": "Intern",
                "start_date": "2021-09",
                "end_date": "2021-05",
            },
        ],
    }
    reimported, review = asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=_RESUME + b"\nUpdated\n", filename="v2.txt", expected_revision=deleted.revision,
    ))
    assert reimported.revision == deleted.revision + 1
    assert any(
        gap.field_key == f"position:{eng_pos.position_id}.employment_type"
        and gap.reason == "misplaced_prose_recovered"
        and gap.blocking
        for gap in review.gaps
    )
    assert any(
        gap.field_key == "employment" and gap.reason == "misplaced_prose_recovered" and gap.blocking
        for gap in review.gaps
    )
    assert any(
        gap.field_key == "employment" and gap.reason == "date_consistency_requires_review" and gap.blocking
        for gap in review.gaps
    )
    assert service.get_active_state() == (reimported, review)
    blocking_ids = tuple(gap.gap_id for gap in review.gaps if gap.blocking)
    ack_candidate, ack_review = service.apply_review_edits(ReviewPatchCommand(
        candidate_id=reimported.candidate_id,
        expected_revision=reimported.revision,
        acknowledge_gap_ids=blocking_ids,
    ))
    assert not any(gap.blocking for gap in ack_review.gaps)
    assert ack_candidate.revision == reimported.revision + 1


def test_injected_extraction_scrubs_raw_pii_from_extraction_notices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    leaked_phone = "416-555-0199"
    leaked_email = "leak@example.invalid"
    leaked_ssn = "123-45-6789"

    class InjectedExtraction:
        async def extract(self, text: str) -> ExtractedResume:
            return ExtractedResume(
                experience=[ExtractedExperience(
                    company="Synthetic Studio",
                    title="Engineer",
                    employment_type=f"Built checks; call {leaked_phone} or SSN: {leaked_ssn}.",
                    start_date="2024-01",
                    end_date="2024-05",
                )],
                links=[ExtractedLink(type="Contact", url=leaked_email)],
            )

    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    service = CandidateIntakeService(
        repository=SQLiteCandidateRepository(database),
        artifact_store=LocalFileArtifactStore(tmp_path),
        decoder=LocalDocumentDecoder(max_bytes=10_000, max_pages=3),
        extractor=InjectedExtraction(),
        clock=lambda: _NOW,
    )
    candidate, review = asyncio.run(service.ingest_and_extract_resume(
        raw_bytes=_RESUME, filename="synthetic.txt",
    ))
    serialized_gaps = "\n".join(gap.model_dump_json() for gap in review.gaps)
    serialized_candidate = candidate.model_dump_json()
    for secret in (leaked_phone, leaked_email, leaked_ssn):
        assert secret not in serialized_gaps
        assert secret not in serialized_candidate
    assert any(gap.reason == "unsupported_url_dropped" for gap in review.gaps)
    with database.transaction(write=False) as db:
        dump = "\n".join(db.iterdump())
        for secret in (leaked_phone, leaked_email, leaked_ssn):
            assert secret not in dump

    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path))
    assert intake_cli.main(["status"]) == 0
    capture = capsys.readouterr()
    for secret in (leaked_phone, leaked_email, leaked_ssn):
        assert secret not in capture.out + capture.err


def test_cli_gaps_refuses_non_tty_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    monkeypatch.setattr(
        intake_cli,
        "build_intake_container",
        lambda settings: build_intake_container(settings, llm_port=_ExtractionPort(), clock=lambda: _NOW),
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert intake_cli.main(["gaps"]) == 1
    capture = capsys.readouterr()
    assert capture.out == ""
    assert capture.err == "intake: interactive_requires_tty\n"


def test_cli_gaps_interactive_order_skip_dob_routing_and_no_auto_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    port = _ExtractionPort()
    port.payload = {
        **_extraction_payload(),
        "first_name": None,
        "last_name": None,
        "location_country": None,
        "experience": [{
            "company": "Synthetic Studio",
            "title": "Engineer",
            "location": "EMEA",
            "start_date": "2022-01",
            "end_date": "2024-01",
            "highlights": ["Delivered the synthetic fixture."],
            "skills": ["Python"],
        }],
    }
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    monkeypatch.setattr(
        intake_cli,
        "build_intake_container",
        lambda settings: build_intake_container(settings, llm_port=port, clock=lambda: _NOW),
    )
    resume_path = tmp_path / "synthetic.txt"
    resume_path.write_bytes(_RESUME)
    assert intake_cli.main(["ingest", "--resume-file", str(resume_path)]) == 0
    ingested = json.loads(capsys.readouterr().out)
    initial_rev = ingested["candidate"]["revision"]

    prompts_seen: list[str] = []

    def fake_input_skip(prompt: str = "") -> str:
        prompts_seen.append(prompt)
        return ""

    def fake_getpass_skip(prompt: str = "") -> str:
        prompts_seen.append(prompt)
        return ""

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", fake_input_skip)
    monkeypatch.setattr(getpass, "getpass", fake_getpass_skip)
    assert intake_cli.main(["gaps", "--expected-revision", str(initial_rev)]) == 0
    skip_capture = capsys.readouterr()
    skipped_out = json.loads(skip_capture.out)
    assert skipped_out["candidate"]["revision"] == initial_rev
    assert [p.split(" (")[0] for p in prompts_seen] == [
        "First name",
        "Last name",
        "Country",
        "Email",
        "Phone number",
        "Date of birth",
    ]
    assert "1." in skip_capture.err and "location_unparsed" in skip_capture.err

    answers = iter(["", "Example", "Canada"])
    private_answers = iter([_EMAIL, _PHONE, _DOB])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(private_answers))
    assert intake_cli.main(["gaps", "--expected-revision", str(initial_rev)]) == 0
    raw_out = capsys.readouterr().out
    for secret in (_DOB, _EMAIL, _PHONE):
        assert secret not in raw_out
    updated = json.loads(raw_out)
    assert updated["candidate"]["revision"] == initial_rev + 2
    assert updated["candidate"]["intake_status"] == "in_review"
    assert updated["candidate"]["personal_info"]["last_name"] == "Example"
    assert updated["candidate"]["personal_info"]["location"]["country"] == "Canada"
    assert updated["review"]["upfront_facts_reviewed"] is True
    assert any(
        g["field_key"] == "personal_info.first_name" and g["reason"] == "required_fact_missing"
        for g in updated["review"]["gaps"]
    )

    settings = AppSettings(app_data_root=tmp_path / "application")
    stored = build_intake_container(settings, llm_port=port, clock=lambda: _NOW).service.get_active_state()
    assert stored is not None
    assert stored[0].personal_info.date_of_birth == date.fromisoformat(_DOB)


def test_gaps_non_tty_does_not_initialize_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("container initialized")

    monkeypatch.setattr(intake_cli, "build_intake_container", forbidden)
    assert intake_cli.main(["gaps"]) == 1


def test_gaps_private_prompts_and_untrusted_detail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from types import SimpleNamespace
    from typing import cast

    from job_automation.candidate.intake_contracts import IntakeReviewState
    from job_automation.candidate.models import Candidate, IntakeGap

    candidate = Candidate(candidate_id="synthetic")
    review = IntakeReviewState(base_revision=0, gaps=(
        IntakeGap(gap_id="email", field_key="personal_info.email", reason="local_fact_missing", blocking=False),
        IntakeGap(gap_id="phone", field_key="personal_info.phone_number", reason="local_fact_missing", blocking=False),
        IntakeGap(
            gap_id="other", field_key="employment", reason="location_unparsed", blocking=False, detail="\x1b[2J\nspoof",
        ),
    ))
    service = SimpleNamespace(get_active_state=lambda: (candidate, review))
    prompts: list[str] = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    def private_input(prompt: str) -> str:
        prompts.append(prompt)
        return ""

    monkeypatch.setattr(getpass, "getpass", private_input)
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("private prompt echoed"))
    assert intake_cli._run_interactive_gaps(cast(IntakeContainer, SimpleNamespace(service=service)), None) == 0
    assert [p.split(" (")[0] for p in prompts] == ["Email", "Phone number"]
    assert "\x1b" not in capsys.readouterr().err


def test_gaps_rejects_intervening_write_after_dob(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from typing import cast

    from job_automation.candidate.intake_contracts import IntakeReviewState
    from job_automation.candidate.models import Candidate, IntakeGap

    candidate = Candidate(candidate_id="synthetic", revision=0)
    submitted = candidate.model_copy(update={"revision": 1})
    changed = candidate.model_copy(update={"revision": 2})
    review = IntakeReviewState(base_revision=0, gaps=(
        IntakeGap(gap_id="name", field_key="personal_info.first_name", reason="required_fact_missing", blocking=True),
        IntakeGap(gap_id="dob", field_key="personal_info.date_of_birth", reason="local_fact_missing", blocking=False),
    ))
    states = iter([(candidate, review), (changed, review)])
    service = SimpleNamespace(
        get_active_state=lambda: next(states),
        submit_upfront_facts=lambda command: submitted,
        apply_review_edits=lambda command: pytest.fail("intervening update overwritten"),
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "Mina")
    monkeypatch.setattr(getpass, "getpass", lambda prompt: "1995-04-12")
    with pytest.raises(StaleRevisionError):
        intake_cli._run_interactive_gaps(cast(IntakeContainer, SimpleNamespace(service=service)), None)
