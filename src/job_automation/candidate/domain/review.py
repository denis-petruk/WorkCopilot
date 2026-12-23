"""What a new résumé keeps of the stored profile, and the owner's own edits."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from job_automation.candidate.domain.models import ApplicationProfile, Candidate, Location, PersonalInfo

_OWN = "personal_info."


def replace_resume(stored: Candidate | None, read: Candidate) -> Candidate:
    """A newly read résumé replaces everything read from the old one. The owner's answers stay, and so does
    every contact detail they entered or confirmed; the résumé only fills the empty ones."""
    if stored is None:
        return read.model_copy(update={"intake_status": "in_review"})
    info, confirmed = _keep_entered(stored, read.personal_info)
    return read.model_copy(update={
        "candidate_id": stored.candidate_id,
        "revision": stored.revision,
        "intake_status": "in_review",
        "application_profile": stored.application_profile,
        "personal_info": info,
        "confirmed_fields": confirmed,
    })  # fmt: skip


def _keep_entered(stored: Candidate, read: PersonalInfo) -> tuple[PersonalInfo, frozenset[str]]:
    """``read`` with the stored values the owner confirmed, and which fields are still confirmed."""
    old_place = stored.personal_info.location or Location()
    new_place = read.location or Location()
    info_updates: dict[str, object] = {}
    place_updates: dict[str, object] = {}
    confirmed: set[str] = set()
    for path in stored.confirmed_fields:
        if not path.startswith(_OWN):
            continue
        name = path.removeprefix(_OWN)
        old: BaseModel = stored.personal_info
        new: BaseModel = read
        updates = info_updates
        if name.startswith("location."):
            name, old, new, updates = name.removeprefix("location."), old_place, new_place, place_updates
        if name == "location" or name not in type(old).model_fields:
            continue
        if getattr(old, name) is not None:
            updates[name] = getattr(old, name)
        elif getattr(new, name) is not None:
            continue  # it was empty: the résumé fills it, and the owner has not confirmed that
        confirmed.add(path)
    if place_updates:
        info_updates["location"] = new_place.model_copy(update=place_updates)
    return read.model_copy(update=info_updates), frozenset(confirmed)


def _edited_info(info: PersonalInfo, edit: PersonalInfo, confirmed: set[str]) -> PersonalInfo:
    """The typed fields; each one is the owner's from now on."""
    updates: dict[str, object] = {}
    for name in edit.model_fields_set:
        value: object = getattr(edit, name)
        if isinstance(value, Location):
            place = info.location or Location()
            updates[name] = place.model_copy(update={f: getattr(value, f) for f in value.model_fields_set})
            confirmed.update(f"{_OWN}location.{f}" for f in value.model_fields_set)
        else:
            updates[name] = value
            confirmed.add(_OWN + name)
    return info.model_copy(update=updates)


def confirm_details(candidate: Candidate, edit: PersonalInfo, profile: ApplicationProfile, now: datetime) -> Candidate:
    """The profile with the contacts and answers the owner gave, ready to be used."""
    confirmed = set(candidate.confirmed_fields)
    return candidate.model_copy(update={
        "personal_info": _edited_info(candidate.personal_info, edit, confirmed),
        "application_profile": profile,
        "confirmed_fields": frozenset(confirmed),
    }).confirm_ready(now)  # fmt: skip
