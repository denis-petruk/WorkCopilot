"""What a new résumé keeps of the stored profile, and the owner's own edits."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from job_automation.candidate.domain.models import ApplicationProfile, Candidate, Location, PersonalInfo


def _over(base: PersonalInfo, top: dict[str, Any]) -> PersonalInfo:
    """``base`` with the values of ``top`` in their place, the address part by part."""
    place = (base.location or Location()).model_dump() | (top.get("location") or {})
    return PersonalInfo.model_validate({**base.model_dump(), **top, "location": place})


def replace_resume(stored: Candidate | None, read: Candidate) -> Candidate:
    """A newly read résumé replaces everything read from the old one. The owner's answers and contacts stay; the
    résumé only fills the empty ones. The owner checks them all again before a run."""
    if stored is None:
        return read.model_copy(update={"intake_status": "in_review"})
    return read.model_copy(update={
        "candidate_id": stored.candidate_id,
        "revision": stored.revision,
        "intake_status": "in_review",
        "application_profile": stored.application_profile,
        "personal_info": _over(read.personal_info, stored.personal_info.model_dump(exclude_none=True)),
    })  # fmt: skip


def confirm_details(candidate: Candidate, edit: PersonalInfo, profile: ApplicationProfile, now: datetime) -> Candidate:
    """The profile with the contacts and answers the owner gave, ready to be used."""
    info = _over(candidate.personal_info, edit.model_dump(exclude_unset=True))
    return candidate.model_copy(update={"personal_info": info, "application_profile": profile}).confirm_ready(now)
