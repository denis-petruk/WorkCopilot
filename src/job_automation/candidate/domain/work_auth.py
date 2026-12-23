"""Which work authorization answers may be used."""

from __future__ import annotations

from job_automation.candidate.domain.models import ApplicationProfile, WorkAuthorization


def confirmed_authorizations(profile: ApplicationProfile) -> list[WorkAuthorization]:
    """The owner's own answers. ``resume_default`` entries, which older versions suggested from the résumé address,
    are never used."""
    return [e for e in profile.work_authorizations if e.source == "human_confirmed"]
