"""Who a résumé is about, read by code on this computer."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from job_automation.candidate.domain.identity import find_name, name_fields, withhold_identity
from job_automation.candidate.domain.models import Location, PersonalInfo
from job_automation.candidate.domain.privacy import redact_hard_pii


@dataclass(frozen=True, slots=True, repr=False)
class ResumeContacts:
    """Nothing here came from a model. An uncertain name is only a guess: the owner is asked for it."""

    info: PersonalInfo  # name, email, phone and address, as far as they were found
    links: tuple[str, ...]
    name_certain: bool


def read_contacts(text: str) -> ResumeContacts:
    """The contacts in the résumé's text, and whether the name is certain enough to be removed everywhere."""
    safe = redact_hard_pii(text)[0]
    words, certain = find_name(safe)
    held = withhold_identity(safe, words)
    found = asdict(held.local)
    info = PersonalInfo.model_validate({
        **(name_fields(words) if words else {}),
        "email": found.pop("email"), "phone_number": found.pop("phone_number"), "location": Location(**found),
    })  # fmt: skip
    return ResumeContacts(info, held.links, certain)
