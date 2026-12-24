"""What a new résumé keeps of the stored profile, and the owner's own edits."""

from __future__ import annotations

from datetime import datetime

from job_automation.candidate.domain.models import ApplicationProfile, Candidate, PersonalInfo


def replace_resume(stored: Candidate | None, read: Candidate, name: dict[str, str | None]) -> Candidate:
    """A newly read résumé replaces everything read from the old one. The owner's answers and contacts stay, with the
    name they typed, and the owner checks them all again before a run."""
    old = stored or read
    return read.model_copy(update={
        "candidate_id": old.candidate_id, "revision": old.revision, "intake_status": "in_review",
        "application_profile": old.application_profile, "personal_info": old.personal_info.model_copy(update=name),
    })  # fmt: skip


def confirm_details(candidate: Candidate, edit: PersonalInfo, profile: ApplicationProfile, now: datetime) -> Candidate:
    """The profile with the contacts and answers the owner gave, ready to be used."""
    return candidate.model_copy(update={"personal_info": edit, "application_profile": profile}).confirm_ready(now)
