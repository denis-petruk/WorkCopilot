"""Work authorization comes from the owner's own answers, never from the address on the résumé."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import ApplicationProfile, Candidate, WorkAuthorization
from job_automation.candidate.domain.work_auth import confirmed_authorizations
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import PostingContext, confirmed_answer
from tests.support.intake_fakes import MemoryRepo, load_resume
from tests.support.sample_data import build_candidate, sample_forms_candidate

_NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
_RESUME = "Pat Doe\nToronto, ON, Canada · +1 416-555-0100 · pat@example.test\n\nEXPERIENCE\nAcme Corp\n"


def _auth(source: str, **facts: bool) -> WorkAuthorization:
    return WorkAuthorization.model_validate({
        "country_code": "CA", "source": source, "confirmed_at": datetime(2026, 1, 1, tzinfo=UTC),
        "authorized": True, "requires_sponsorship": False, **facts,
    })  # fmt: skip


def _load(repo: MemoryRepo, text: str) -> Candidate:
    named = ExtractedResume.model_validate({"first_name": "Pat", "last_name": "Doe"})
    return load_resume(repo, text, named, now=_NOW)


@pytest.mark.parametrize("override", [{"requires_sponsorship": True}, {"authorized": False}])
def test_loading_a_resume_records_no_answer_and_never_changes_one(override: dict[str, bool]) -> None:
    repo = MemoryRepo()
    saved = _load(repo, _RESUME)
    assert saved.personal_info.location is not None and saved.personal_info.location.country == "Canada"
    assert saved.application_profile.work_authorizations == []

    answers = ApplicationProfile(work_authorizations=[_auth("human_confirmed", **override)])
    repo.candidate = saved.model_copy(update={"application_profile": answers})
    assert _load(repo, _RESUME + "SKILLS\nPython\n").application_profile == answers  # a different document


def test_a_suggestion_an_older_version_stored_is_used_by_nothing() -> None:
    candidate = build_candidate(sample_forms_candidate()).model_copy(
        update={"application_profile": ApplicationProfile(work_authorizations=[_auth("resume_default")])}
    )
    field = FormField(id="f", label="Are you legally authorized to work in Canada?", kind="select",
                      options=("Yes", "No"), required=True)  # fmt: skip
    assert confirmed_authorizations(candidate.application_profile) == []
    assert confirmed_answer(field, candidate, PostingContext("X", "CA", "Greenhouse")) is None
