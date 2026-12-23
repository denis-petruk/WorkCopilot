"""Home-country work authorization default from the résumé address. Pure: no I/O, no model calls."""

from __future__ import annotations

from datetime import datetime

import pycountry

from job_automation.candidate.domain.models import ApplicationProfile, Candidate, WorkAuthorization


def confirmed_authorizations(profile: ApplicationProfile) -> list[WorkAuthorization]:
    """The owner's own answers. A résumé default is only a suggestion until the owner answers for that country."""
    return [e for e in profile.work_authorizations if e.source == "human_confirmed"]


def home_country_code(candidate: Candidate) -> str | None:
    """ISO alpha-2 code of the résumé address country, or None when it is missing or unresolvable."""
    location = candidate.personal_info.location
    raw = location.country if location else None
    if not raw:
        return None
    try:
        return str(pycountry.countries.lookup(raw.strip()).alpha_2)
    except LookupError:
        return None


def with_home_work_authorization(candidate: Candidate, now: datetime) -> Candidate:
    """Suggest ``authorized`` without sponsorship for the résumé home country unless the user already answered it.
    The entry is marked ``resume_default``: nothing uses it until the owner answers (`confirmed_authorizations`).

    User-confirmed entries are never changed. A previous résumé default for another country is dropped, and an
    unresolvable country records nothing (fail closed). Other countries are never inferred.
    """
    profile = candidate.application_profile
    code = home_country_code(candidate)
    kept = [e for e in profile.work_authorizations if e.source == "human_confirmed" or e.country_code == code]
    if code is not None and all(e.country_code != code for e in kept):
        kept.append(
            WorkAuthorization(
                country_code=code,
                authorized=True,
                requires_sponsorship=False,
                source="resume_default",
                confirmed_at=now,
            )
        )
    if kept == profile.work_authorizations:
        return candidate
    return candidate.model_copy(
        update={"application_profile": profile.model_copy(update={"work_authorizations": kept})}
    )
