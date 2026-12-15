"""Offline acceptance through composition, real local storage, and a fake LLM port."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.intake import (
    ConfirmReadyCommand,
    ExtractedExperience,
    ExtractedLink,
    ExtractedResume,
    ReviewPatchCommand,
    UpfrontPersonalFactsCommand,
)
from job_automation.candidate.domain.models import (
    AmbiguityResolution,
    Candidate,
    ConflictResolution,
    Location,
    PersonalInfo,
    Position,
)
from job_automation.entrypoints import _intake, app
from job_automation.entrypoints.bootstrap import IntakeContainer, build_intake_container
from job_automation.entrypoints.config import AppSettings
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

    monkeypatch.setattr(_intake, "build_intake_container", offline_container)

    command_path = tmp_path / "command.json"
    command_path.touch(mode=0o600)
    command_path.write_text(_upfront().model_dump_json(), encoding="utf-8")
    assert app.main(["upfront", "--input-file", str(command_path)]) == 0
    output = capsys.readouterr().out
    draft = json.loads(output)["candidate"]
    for value in (_DOB, _EMAIL, _PHONE):
        assert value not in output
    assert draft["revision"] == 1 and port.calls == []

    resume_path = tmp_path / "synthetic.txt"
    resume_path.write_bytes(_RESUME)
    assert app.main(["ingest", "--resume-file", str(resume_path), "--expected-revision", "1"]) == 0
    imported = json.loads(capsys.readouterr().out)["candidate"]
    assert imported["intake_status"] == "in_review" and len(port.calls) == 1
    command_path.write_text(json.dumps({
        "candidate_id": imported["candidate_id"], "professional_summary": "Reviewed from local CLI",
    }), encoding="utf-8")
    assert app.main(["review", "--input-file", str(command_path), "--expected-revision", "2"]) == 0
    assert json.loads(capsys.readouterr().out)["candidate"]["professional_summary"] == "Reviewed from local CLI"
    assert app.main(["confirm", "--expected-revision", "3"]) == 0
    assert json.loads(capsys.readouterr().out)["candidate"]["intake_status"] == "ready"
    assert app.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["candidate"]["revision"] == 4

    canary = "SYNTHETIC-INVALID-DATE-CANARY"
    command_path.write_text(json.dumps({"personal_info": {"date_of_birth": canary}}), encoding="utf-8")
    assert app.main(["upfront", "--input-file", str(command_path), "--expected-revision", "4"]) == 1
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
    assert app.main(["status"]) == 0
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
    assert app.main(["status"]) == 0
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
    assert app.main(["status"]) == 0
    capture = capsys.readouterr()
    for secret in (leaked_phone, leaked_email, leaked_ssn):
        assert secret not in capture.out + capture.err


def test_gaps_asks_only_missing_without_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    """IFP-01: only missing fields and work authorization are prompted, echoed via input()."""
    from types import SimpleNamespace
    from typing import cast

    from job_automation.candidate.domain.intake import IntakeReviewState
    from job_automation.candidate.domain.models import IntakeGap

    candidate = Candidate(candidate_id="synthetic", revision=0, personal_info=PersonalInfo(
        last_name="Example", email=_EMAIL,
    ))
    review = IntakeReviewState(base_revision=0, gaps=(
        IntakeGap(gap_id="first", field_key="personal_info.first_name", reason="required_fact_missing", blocking=True),
        IntakeGap(gap_id="dob", field_key="personal_info.date_of_birth", reason="local_fact_missing", blocking=False),
    ))
    saved: list[UpfrontPersonalFactsCommand] = []

    def submit(command: UpfrontPersonalFactsCommand) -> Candidate:
        saved.append(command)
        return candidate

    service = SimpleNamespace(get_active_state=lambda: (candidate, review), submit_upfront_facts=submit)
    prompts: list[str] = []
    feed = iter(["Mina", _DOB, "Canada", "y", "n", "", "y"])

    def scripted(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(feed)

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr("builtins.input", scripted)
    assert _intake._run_interactive_gaps(cast(IntakeContainer, SimpleNamespace(service=service)), None) == 0
    assert [p.split(" [")[0].removesuffix(": ") for p in prompts] == [
        "First name", "Date of birth (YYYY-MM-DD)", "Work authorization country (Enter to finish)",
        "Authorized to work?", "Needs sponsorship?", "Work authorization country (Enter to finish)", "Save?",
    ]
    assert len(saved) == 1
    assert saved[0].personal_info is not None
    assert saved[0].personal_info.first_name == "Mina"
    assert saved[0].application_profile is not None
    assert saved[0].application_profile.work_authorizations[0].country_code == "CA"


def _form_service(tmp_path: Path, port: _ExtractionPort | None = None) -> CandidateIntakeService:
    settings = AppSettings(app_data_root=tmp_path / "application")
    service = build_intake_container(settings, llm_port=port or _ExtractionPort(), clock=lambda: _NOW).service
    service.submit_upfront_facts(UpfrontPersonalFactsCommand(
        personal_info=PersonalInfo(
            first_name="Mina", last_name="Example", email=_EMAIL,
            location=Location(city="Toronto", country="Canada"),
        ),
    ))
    return service


def _script(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    feed = iter(answers)

    def ask(prompt: str = "") -> str:
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", ask)


def _stored(service: CandidateIntakeService) -> Candidate:
    state = service.get_active_state()
    assert state is not None
    return state[0]


_ALL_FIELDS = ["first_name", "last_name", "email", "phone", "city", "country", "date_of_birth"]


def test_profile_form_saves_after_yes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """IFP-02, IFP-03: saved only after y; authorization is a human_confirmed row."""
    service = _form_service(tmp_path)
    before = _stored(service).revision
    _script(monkeypatch, ["", "", "", _PHONE, "", "", _DOB, "Canada", "y", "n", "", "y"])
    assert _intake._run_form(service, _ALL_FIELDS, True) == 0
    after = _stored(service)
    assert after.revision == before + 1
    assert after.personal_info.phone_number == _PHONE
    assert after.personal_info.date_of_birth == date.fromisoformat(_DOB)
    auth = after.application_profile.work_authorizations[0]
    assert (auth.country_code, auth.authorized, auth.source) == ("CA", True, "human_confirmed")
    from job_automation.jobs.domain.models import JobModel
    from job_automation.jobs.domain.policies import match_job

    held = tuple(after.application_profile.work_authorizations)
    assert match_job(JobModel(countries=("CA",)), (lambda item: True, held)).route == "proceed"


def test_profile_form_no_saves_nothing(  # IFP-02
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    service = _form_service(tmp_path)
    before = _stored(service).revision
    _script(monkeypatch, ["", "", "", _PHONE, "", "", "", "", "n"])
    assert _intake._run_form(service, _ALL_FIELDS, True) == 0
    assert "intake: not_saved" in capsys.readouterr().err
    assert _stored(service).revision == before

    def eof(prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert _intake._run_form(service, _ALL_FIELDS, True) == 0
    assert _stored(service).revision == before


def test_profile_form_enter_keeps_dash_clears(  # IFP-01
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _form_service(tmp_path)
    _script(monkeypatch, ["", "", "-", "y"])
    assert _intake._run_form(service, ["first_name", "last_name", "email"], False) == 0
    info = _stored(service).personal_info
    assert (info.first_name, info.last_name, info.email) == ("Mina", "Example", None)
    assert info.location is not None and info.location.city == "Toronto"


def test_profile_form_reasks_invalid_field(  # IFP-01
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    service = _form_service(tmp_path)
    _script(monkeypatch, ["bad", "new@example.invalid", "y"])
    assert _intake._run_form(service, ["email"], False) == 0
    err = capsys.readouterr().err
    assert "invalid: personal_info.email:invalid" in err and "bad" not in err.replace("invalid", "")
    assert _stored(service).personal_info.email == "new@example.invalid"
    _script(monkeypatch, ["a", "b", "c", "y"])
    assert _intake._run_form(service, ["email"], False) == 0
    assert _stored(service).personal_info.email == "new@example.invalid"


def test_upfront_without_source_runs_form_and_stops_on_no(  # IFP-04
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from types import SimpleNamespace

    service = _form_service(tmp_path)
    before = _stored(service).revision
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    monkeypatch.setattr(_intake, "build_intake_container", lambda settings: SimpleNamespace(service=service))
    _script(monkeypatch, ["", "", "", "", "", "", "", "", "n"])
    assert app.main(["upfront"]) == 0
    assert "intake: not_saved" in capsys.readouterr().err
    assert _stored(service).revision == before


def test_work_auth_reasks_until_answered_and_caps_bad_country(  # IFP-02
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _form_service(tmp_path)
    _script(monkeypatch, ["Narnia", "Narnia", "Narnia", "y"])
    assert _intake._run_form(service, [], True) == 0
    assert not _stored(service).application_profile.work_authorizations
    _script(monkeypatch, ["Canada", "maybe", "y", "", "", "y"])
    assert _intake._run_form(service, [], True) == 0
    assert _stored(service).application_profile.work_authorizations[0].authorized is True
    before = _stored(service).revision
    _script(monkeypatch, ["Canada", "maybe"])  # EOF while unanswered cancels
    assert _intake._run_form(service, [], True) == 0
    assert _stored(service).revision == before
    _script(monkeypatch, ["Canada", "x", "x", "x", "y"])  # unanswered yes/no is capped, nothing saved
    assert _intake._run_form(service, [], True) == 0
    assert _stored(service).revision == before


def test_form_stale_revision_and_no_llm_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # IFP-05
    port = _ExtractionPort()
    service = _form_service(tmp_path, port)
    current = _stored(service).revision
    _script(monkeypatch, ["", "y"])
    with pytest.raises(StaleRevisionError):
        _intake._run_form(service, ["email"], False, current + 1)
    assert _stored(service).revision == current
    _script(monkeypatch, ["", "y"])
    assert _intake._run_form(service, ["email"], False) == 0
    assert port.calls == []


def test_intake_end_to_end_truthfulness_compact_v12_and_recovery(tmp_path: Path) -> None:  # S38-01..S38-04
    from job_automation.shared.llm import LLMSchemaError

    source = (
        "Pat Doe\n"
        "Toronto, ON, Canada · +1 416-555-0100 · pat@example.invalid\n\n"
        "TECHNICAL SKILLS\n"
        "\x7f Backend & APIs: Python, ASP.NET Core, Entity Framework\n"
        "Core, RESTful APIs\n"
        "\x7f Architecture: Unit/Integration Testing, CI/CD, Git/GitHub\n\n"
        "EXPERIENCE\n"
        "Senior Developer, Acme Corp\n"
        "Toronto, ON, Canada · 2022-01 to Present\n"
        "- Built deterministic Python and SQLite services.\n\n"
        "PROJECTS\n"
        "QueryBridge — Local SQL Assistant\n"
        "2025 · github.com/pat/qb\n"
        "- Built local query planner.\n"
        "Technologies: Python, FastAPI, SQLite\n"
        "Status: Early-stage prototype\n\n"
        "Planned Portfolio Development (Not Yet Verified)\n"
        "- Build RAG pipeline with vector and lexical retrieval.\n"
        "Current study: GraphRAG\n\n"
        "EDUCATION\n"
        "State University\n"
        "B.Sc. in Computer Science (2018-09 – 2022-05)\n\n"
        "CERTIFICATIONS\n"
        "Azure Fundamentals — Microsoft\n\n"
        "TECHNICAL LEADERSHIP & COMMUNITY INVOLVEMENT\n"
        "Open Source Maintainer — LocalTools (2023-01 – Present)\n"
        "- Reviewed community pull requests.\n"
    )
    settings = AppSettings(app_data_root=tmp_path)
    port = _ExtractionPort()
    port.payload = {
        "complete": True,
        "first_name": "Pat",
        "last_name": "Doe",
        "experience": [
            {
                "company": "Acme Corp",
                "title": "Senior Developer",
                "start_date": "2022-01",
                "end_date": "Present",
                "highlights": ["Built deterministic Python and SQLite services."],
                "skills": ["Python", "SQLite", "RAG"],
            },
        ],
        "projects": [
            {
                "name": "QueryBridge — Local SQL Assistant",
                "highlights": ["Built local query planner."],
                "links": [{"type": "GitHub", "url": "https://github.com/pat/qb"}],
                "skills": ["Python", "FastAPI", "SQLite"],
            },
        ],
        "skills": [
            {"name": "RAG", "source_category": "Planned"},
            {"name": "GraphRAG", "source_category": "Current study"},
        ],
        "education": [
            {
                "institution": "State University",
                "program": "B.Sc. in Computer Science",
                "start_date": "2018-09",
                "end_date": "2022-05",
            },
        ],
        "credentials": [
            {"name": "Azure Fundamentals — Microsoft"},
        ],
    }
    service = build_intake_container(settings, llm_port=port, clock=lambda: _NOW).service
    candidate, _ = asyncio.run(service.ingest_and_extract_resume(raw_bytes=source.encode("utf-8"), filename="cv.txt"))

    assert port.calls[0].cache_key == "resume-extraction-v12"
    assert "416-555-0100" not in port.calls[0].prompt
    assert "pat@example.invalid" not in port.calls[0].prompt
    assert "Acme Corp" in port.calls[0].prompt and "Toronto, ON, Canada" in port.calls[0].prompt
    assert candidate.personal_info.location == Location(city="Toronto", region="ON", country="Canada")
    assert any(
        emp.company == "Acme Corp"
        and pos.location == Location(city="Toronto", region="ON", country="Canada")
        for emp in candidate.employment
        for pos in emp.positions
    )
    assert any(
        emp.company == "LocalTools" and pos.title == "Open Source Maintainer"
        for emp in candidate.employment
        for pos in emp.positions
    )
    assert candidate.projects[0].name == "QueryBridge"
    assert candidate.projects[0].description == "Local SQL Assistant"
    assert candidate.projects[0].tech_stack == "Python, FastAPI, SQLite"
    assert "Status: Early-stage prototype" in candidate.projects[0].highlights
    assert candidate.education[0].credential == "B.Sc."
    assert candidate.education[0].program == "Computer Science"
    assert candidate.credentials[0].name == "Azure Fundamentals"
    assert candidate.credentials[0].issuer == "Microsoft"

    skill_by_name = {sk.name: sk for sk in candidate.skills}
    assert {
        "Python", "FastAPI", "SQLite", "ASP.NET Core", "Entity Framework Core",
        "RESTful APIs", "Unit/Integration Testing", "CI/CD", "Git", "GitHub",
    } <= set(skill_by_name)
    assert skill_by_name["Entity Framework Core"].source_category == "Backend & APIs"
    assert skill_by_name["Unit/Integration Testing"].source_category == "Architecture"
    assert "RAG" not in skill_by_name and "GraphRAG" not in skill_by_name

    # Failure path: omitting required completion flag fails closed without mutating stored candidate.
    port.payload = {"first_name": "Pat", "last_name": "Doe"}
    with pytest.raises(LLMSchemaError, match="resume:invalid_structure"):
        asyncio.run(service.ingest_and_extract_resume(
            raw_bytes=(source + "\nUpdated\n").encode("utf-8"),
            filename="cv2.txt",
            expected_revision=candidate.revision,
        ))
    state = service.get_active_state()
    assert state is not None and state[0].revision == candidate.revision
