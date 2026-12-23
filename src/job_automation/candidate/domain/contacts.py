"""Who a résumé is about, read by code on this computer, and the lines that found no place in the profile."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from job_automation.candidate.domain.extraction import name_line
from job_automation.candidate.domain.identity import name_fields, owner_words, withhold_identity
from job_automation.candidate.domain.models import Candidate, Location, PersonalInfo
from job_automation.candidate.domain.privacy import extract_and_scrub_local_pii
from job_automation.shared.errors import CandidateInvariantError, OwnerNameRequiredError


@dataclass(frozen=True, slots=True, repr=False)
class ResumeContacts:
    """Nothing here came from a model. An uncertain name is only a guess: the owner is asked for it."""

    info: PersonalInfo  # name, email, phone and address, as far as they were found
    links: tuple[str, ...]
    name_certain: bool


def read_contacts(text: str) -> ResumeContacts:
    """The contacts in the résumé's text, and whether the name is certain enough to be removed everywhere."""
    local, certain = extract_and_scrub_local_pii(text), True
    try:
        words = owner_words(text, local)
    except OwnerNameRequiredError:
        words, certain = name_line(text) or (), False
    held = withhold_identity(text, local, words)
    found = held.local
    place = {key: getattr(found, key) for key in ("street", "unit", "city", "region", "postal_code", "country")}
    values = {
        **(name_fields(words) if words else {}), "phone_number": found.phone_number, "location": Location(**place),
    }  # fmt: skip
    try:
        info = PersonalInfo.model_validate({**values, "email": found.email})
    except (ValidationError, CandidateInvariantError):  # an address the profile would refuse is left for the owner
        info = PersonalInfo.model_validate(values)
    return ResumeContacts(info, held.links, certain)


def unplaced_lines(text: str, candidate: Candidate) -> tuple[str, ...]:
    """Résumé lines that are in no part of ``candidate``. Shown quietly on the page, never asked about."""
    return ()  # the candidate area replaces this stand-in
