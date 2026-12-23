"""A new résumé replaces what was read from the old one; what the owner entered stays (synthetic)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_automation.candidate.domain.models import (
    ApplicationProfile,
    Candidate,
    Location,
    PersonalInfo,
    Project,
    WorkAuthorization,
)
from job_automation.candidate.domain.review import replace_resume
from job_automation.entrypoints.bootstrap import build_intake_container
from job_automation.entrypoints.config import AppSettings
from job_automation.shared.errors import CandidateNotReadyError, SendReviewRequiredError
from tests.support.web_rig import RESUME, SyntheticExtract, read_resume, resume_pdf

_NOW = datetime(2026, 12, 18, tzinfo=UTC)


def _stored(confirmed: set[str], info: PersonalInfo) -> Candidate:
    answers = ApplicationProfile(
        work_authorizations=[WorkAuthorization(
            country_code="US", authorized=False, requires_sponsorship=True, confirmed_at=_NOW
        )],
        notice_period_days=14, available_from="2027-01", pronouns="they/them",
    )  # fmt: skip
    return Candidate(
        candidate_id="cand-1", revision=7, intake_status="ready", confirmed_at=_NOW,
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
    assert (found.candidate_id, found.revision) == ("cand-1", 7)
    assert (found.intake_status, found.confirmed_at) == ("in_review", None)  # confirmed again before a run


def test_an_unconfirmed_value_the_new_resume_lacks_is_dropped() -> None:
    stored = _stored(set(), PersonalInfo(first_name="Ada", phone_number="416-555-0199"))
    found = replace_resume(stored, Candidate(candidate_id="cand-1"))
    assert found.personal_info == PersonalInfo()


def test_the_owner_is_told_what_is_replaced_and_what_they_typed_stays(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "data")
    loaded = read_resume(settings, resume_pdf(), name="Alex Example", private=[])
    assert loaded.intake_status == "in_review"
    ready = build_intake_container(settings).service.confirm(PersonalInfo(
        first_name="Alex", last_name="Example", email="mine@example.test", location=Location(country="Canada"),
    ), ApplicationProfile())  # fmt: skip
    assert ready.intake_status == "ready" and "personal_info.email" in ready.confirmed_fields

    newer = resume_pdf(RESUME + "- Moved it to Rust.\n")
    with pytest.raises(SendReviewRequiredError) as preview:
        read_resume(settings, newer, name="Alex Example")
    assert any(line.startswith("Work:") for line in preview.value.replaced)
    again = read_resume(settings, newer, name="Alex Example", private=[])
    assert again.personal_info.email == "mine@example.test" and again.intake_status == "in_review"


def test_an_unchanged_file_is_not_read_again(tmp_path: Path) -> None:
    settings, port = AppSettings(app_data_root=tmp_path / "data"), SyntheticExtract()
    first = read_resume(settings, resume_pdf(), port=port, name="Alex Example", private=[])
    calls = len(port.sent)
    assert calls and read_resume(settings, resume_pdf(), port=port, name="Alex Example", private=[]) == first
    assert len(port.sent) == calls


def test_a_profile_without_a_country_or_a_read_resume_cannot_be_used(tmp_path: Path) -> None:
    service = build_intake_container(AppSettings(app_data_root=tmp_path / "data")).service
    named = PersonalInfo(first_name="Alex", last_name="Example")
    with pytest.raises(CandidateNotReadyError):
        service.confirm(named, ApplicationProfile())
    read_resume(AppSettings(app_data_root=tmp_path / "data"), resume_pdf(), private=[])
    with pytest.raises(CandidateNotReadyError):
        service.confirm(named, ApplicationProfile())
