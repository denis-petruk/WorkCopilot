"""Who a résumé is about, read by code on this computer, and the lines that found no place in the profile."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from job_automation.candidate.domain.identity import find_name, name_fields, withhold_identity
from job_automation.candidate.domain.models import Candidate, Location, PersonalInfo
from job_automation.candidate.domain.privacy import redact_hard_pii, resume_heading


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


def _strings(value: object) -> list[str]:
    if isinstance(value, dict):
        return [found for item in value.values() for found in _strings(item)]
    if isinstance(value, list | tuple | frozenset):
        return [found for item in value for found in _strings(item)]
    return [value] if isinstance(value, str) else []


def missed_lines(text: str, data: object) -> tuple[str, ...]:
    """Lines of ``text`` that are in no value of ``data``, a profile or a reading of one."""
    placed = set(re.findall(r"\w+", " ".join(_strings(data)).casefold())) | {"present"}
    missed = []
    for line in (raw.strip() for raw in text.splitlines()):
        if not line or resume_heading(line):
            continue
        words = [w for w in re.findall(r"\w+", line.casefold()) if len(w) > 3 and not w.isdigit()]
        years = re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", line)
        if (words and 2 * sum(w in placed for w in words) < len(words)) or any(y not in placed for y in years):
            missed.append(line)
    return tuple(missed)


def unplaced_lines(text: str, candidate: Candidate) -> tuple[str, ...]:
    """Résumé lines that are in no part of ``candidate``. Shown quietly on the page, never asked about.

    A line is placed when most of its longer words and all of its years are somewhere in the profile, so a job the
    reading left out is listed even when its neighbours were read.
    """
    return missed_lines(text, candidate.model_dump())
