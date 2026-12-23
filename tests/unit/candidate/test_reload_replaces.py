"""A new résumé replaces what was read from the old one; what the owner entered stays (synthetic)."""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pytest

from job_automation.candidate.application.service import CandidateIntakeService
from job_automation.candidate.domain.intake import UpfrontPersonalFactsCommand
from job_automation.candidate.domain.models import (
    ApplicationProfile,
    Candidate,
    Location,
    PersonalInfo,
    Project,
    WorkAuthorization,
)
from job_automation.candidate.domain.review import replace_resume
from job_automation.entrypoints import _web_owner, app
from job_automation.entrypoints.bootstrap import build_intake_container, build_pipeline_ports
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.errors import SendReviewRequiredError
from tests.support.web_rig import SyntheticExtract, resume_pdf

_NOW = datetime(2026, 12, 18, tzinfo=UTC)


def _stored(confirmed: set[str], info: PersonalInfo) -> Candidate:
    answers = ApplicationProfile(
        work_authorizations=[WorkAuthorization(
            country_code="US", authorized=False, requires_sponsorship=True, confirmed_at=_NOW
        )],
        notice_period_days=14, available_from="2027-01", pronouns="they/them",
    )  # fmt: skip
    return Candidate(
        candidate_id="cand-1", revision=7, intake_status="ready", confirmed_at=_NOW, master_artifact_id="art-1",
        personal_info=info, application_profile=answers, professional_summary="Old summary",
        projects=[Project(project_id="proj-old", name="Old project")], interests=["Old interest"],
        confirmed_fields=frozenset(f"personal_info.{name}" for name in confirmed),
    )


def test_answers_and_entered_contacts_stay_and_everything_read_is_replaced() -> None:
    stored = _stored(
        {"email", "phone_number", "preferred_name", "date_of_birth", "location.city", "location.street"},
        PersonalInfo(
            first_name="Ada", email="ada@example.test", phone_number="416-555-0199", preferred_name="Addie",
            date_of_birth=datetime(1990, 1, 2, tzinfo=UTC).date(), location=Location(city="Toronto"),
        ),
    )  # fmt: skip
    read = Candidate(
        candidate_id="cand-1",
        personal_info=PersonalInfo(
            first_name="Adah", email="other@example.test", phone_number="416-555-0111",
            location=Location(city="Ottawa", street="1 Sample Street", country="Canada"),
        ),
        projects=[Project(project_id="proj-new", name="New project")],
    )  # fmt: skip

    found = replace_resume(stored, read)

    info = found.personal_info
    assert (info.email, info.phone_number, info.preferred_name) == ("ada@example.test", "416-555-0199", "Addie")
    assert info.date_of_birth == stored.personal_info.date_of_birth
    assert info.first_name == "Adah"  # never confirmed, so the new résumé wins
    assert info.location == Location(city="Toronto", street="1 Sample Street", country="Canada")  # empty ones filled
    assert "personal_info.location.street" not in found.confirmed_fields  # read, not yet checked by the owner
    assert found.application_profile == stored.application_profile
    assert [p.name for p in found.projects] == ["New project"]
    assert found.professional_summary is None and found.interests == []
    assert (found.candidate_id, found.revision, found.master_artifact_id) == ("cand-1", 7, "art-1")
    assert (found.intake_status, found.confirmed_at) == ("in_review", None)  # confirmed again before a run


def test_an_unconfirmed_value_the_new_resume_lacks_is_dropped() -> None:
    stored = _stored(set(), PersonalInfo(first_name="Ada", phone_number="416-555-0199"))
    found = replace_resume(stored, Candidate(candidate_id="cand-1"))
    assert found.personal_info == PersonalInfo()


def _save(service: CandidateIntakeService, candidate: Candidate, personal: dict[str, object]) -> None:
    """Save facts the owner typed, as the page does before it confirms them."""
    service.submit_upfront_facts(UpfrontPersonalFactsCommand.model_validate(
        {"expected_revision": candidate.revision, "personal_info": PersonalInfo.model_validate(personal)}
    ))


def test_the_owner_is_told_what_is_replaced_and_the_same_file_changes_nothing(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(resume_pdf())
    loaded = app.load_resume(settings, resume, llm_port=SyntheticExtract(), owner_name="Ada Example", private_lines=())
    service = build_intake_container(settings).service
    stored = service.get_active_state()
    assert stored is not None
    form = _web_owner._personal_values(loaded.personal_info, {
        "first_name": "Ada", "last_name": "Example", "email": "mine@example.test", "country": "Canada",
    })  # fmt: skip
    _save(service, stored[0], form)

    other = tmp_path / "newer.pdf"
    other.write_bytes(resume_pdf() + b"\n%newer")
    with pytest.raises(SendReviewRequiredError) as preview:
        app.load_resume(settings, other, llm_port=SyntheticExtract(), owner_name="Ada Example")
    assert any(line.startswith("Work:") for line in preview.value.replaced)
    again = app.load_resume(settings, other, llm_port=SyntheticExtract(), owner_name="Ada Example", private_lines=())
    assert again.personal_info.email == "mine@example.test" and again.intake_status == "in_review"


def test_an_unchanged_file_is_not_read_again(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(resume_pdf())
    load = partial(app.load_resume, settings, resume, llm_port=SyntheticExtract(), private_lines=())
    first = load()
    service = build_intake_container(settings).service
    _save(service, first, {"location": Location(country="Canada"), "first_name": "Ada", "last_name": "Example"})
    stored = service.get_active_state()
    assert stored is not None
    with_name = partial(load, owner_name="Ada Example")  # as the page does: it always sends the name

    assert with_name() == stored[0] and load() == stored[0]
    assert service.get_active_state() == stored


def test_the_page_says_an_older_profile_needs_the_resume_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "data"))
    settings = AppSettings()
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(resume_pdf())
    app.load_resume(settings, resume, llm_port=SyntheticExtract(), private_lines=())
    with SQLiteDatabase(settings.app_data_root / "application.db").transaction() as connection:
        connection.execute("UPDATE candidates SET schema_version = 2")

    assert _web_owner.status() == {"loaded": False, "ready": False, "outdated": True}
    ports = build_pipeline_ports(settings, title="Developer", location="CA")
    try:
        assert ports.ready() == "candidate:resume_upload_required"
    finally:
        ports.close()
    app.load_resume(settings, resume, llm_port=SyntheticExtract(), private_lines=())
    assert _web_owner.status() == {"loaded": True, "ready": False, "outdated": False}
