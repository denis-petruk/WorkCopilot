"""Send only work lines to the résumé extraction request; code reads the rest and puts the facts back.

The owner types their name, and until then nothing is sent. Contacts and links are read by code.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

from job_automation.candidate.domain.contact_block import Private, classify, private_values, releasable
from job_automation.candidate.domain.intake import ExtractedLink, ExtractedResume
from job_automation.candidate.domain.models import Candidate, Link, PersonalInfo, plausible_person_name
from job_automation.candidate.domain.privacy import (
    PLACEHOLDER_HARD_PII,
    redact_hard_pii,
    resume_heading,
    split_private_blocks,
    trim_url_punctuation,
    url_spans,
)
from job_automation.shared.egress import Identifiers, bare_link, fold_accents, mask, one_per_account
from job_automation.shared.errors import OwnerNameRequiredError

# A scheme-less domain in the header. Lowercase ending only, so "Node.js" and "ASP.NET" stay prose.
_SITE = re.compile(r"(?:[\w-]+\.)+(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|page|blog|us|uk)(?:/\S*)?$")
_PROFILE = re.compile(r"(?:linkedin\.com/in|github\.com|gitlab\.com)/[^/?#]+$", re.IGNORECASE)
_PROFILE_HOST = re.compile(r"(?:^|\.)(?:linkedin|github|gitlab)\.com(?:/|$)", re.IGNORECASE)
_PARTICLES = frozenset({"van", "von", "de", "del", "da", "der", "den", "la", "le", "bin", "al"})
_NAME_LABEL = re.compile(r"(?:cv|curriculum vitae|r[eé]sum[eé]|(?:full )?name)\b\W*", re.IGNORECASE)
_ROLE = re.compile(
    r"\b(?:developer|engineer|manager|designer|analyst|architect|consultant|specialist|scientist|director|lead|"
    r"accountant|assistant|administrator|coordinator|intern|student|teacher|nurse|marketer|stack|software|data)\b",
    re.IGNORECASE,
)
_LABEL = re.compile(r"^[^\W\d][\w ]{0,20}:\s*")
_STREET_END = re.compile(r",|\b(?:unit|apt|suite|кв)\b|#", re.IGNORECASE)


@dataclass(frozen=True, slots=True, repr=False)
class WithheldIdentity:
    text: str  # safe for the model
    identifiers: Identifiers  # for the egress guard
    urls: tuple[tuple[str, str], ...]  # (token in the text, the real URL)
    links: tuple[str, ...]  # the candidate's own profile and website links
    withheld: tuple[str, ...]  # lines that are not sent; for the owner only
    releasable: tuple[str, ...]  # of those, the ones the owner may let go

    @property
    def approved(self) -> str:
        """What the owner let go, links put back: the only résumé text that code may copy into the profile."""
        text = self.text
        for token, url in self.urls:
            text = text.replace(token, url)
        return text


def _folded(text: str) -> str:
    return fold_accents(text).casefold()


def _titled(words: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(w.title() if w.islower() or w.isupper() else w for w in words)


def owner_words(source_text: str, owner_name: str) -> tuple[str, ...]:
    """The owner's name as they typed it. It must occur in the résumé, or a typo would leave the real one in."""
    words = tuple(owner_name.split())
    if words and all(map(plausible_person_name, words)) and _folded(words[-1]) in _folded(source_text):
        return _titled(words)
    raise OwnerNameRequiredError


def likely_name(source_text: str) -> str:
    """What looks like the owner's name, or nothing. They see it on the check screen before anything is sent."""
    found: list[str] = []
    for line in [text for text in source_text.splitlines() if text.strip()][:8]:
        if resume_heading(line):
            break
        plain = _NAME_LABEL.sub("", line.strip(" #*•\t"), count=1)
        words = re.split(r"[|,(\t·•]| [-–—] ", plain)[0].strip(" *").split()
        written = all(plausible_person_name(w) and (w[0].isupper() or w in _PARTICLES) for w in words)
        if written and 2 <= len(words) <= 4:
            name = " ".join(words)
            found.append(name.title() if name.isupper() else name)
    addresses = _folded(" ".join(word for word in source_text.split() if "@" in word or "/" in word))
    named = [name for name in found if _folded(name.split()[-1]) in addresses]  # the email or a profile link agrees
    return next(iter(named or [name for name in found if not _ROLE.search(name)]), "")


def name_fields(words: tuple[str, ...]) -> dict[str, str | None]:
    """First, middle and last name; a particle ("van", "de") starts the last name."""
    last = next((i for i in range(1, len(words)) if words[i].casefold() in _PARTICLES), len(words) - 1)
    return {
        "first_name": words[0],
        "middle_name": " ".join(words[1:last]) or None,
        "last_name": " ".join(words[last:]) if len(words) > 1 else None,
    }


def _tokenise_links(line: str, name_parts: tuple[str, ...], urls: dict[str, str], links: list[str]) -> str:
    for start, end in reversed(url_spans(line)):
        url = trim_url_punctuation(line[start:end])
        bare = bare_link(url)
        explicit = url.lower().startswith(("http://", "https://", "www.")) or bool(_PROFILE_HOST.search(bare))
        if not explicit and not (any(part in _folded(bare) for part in name_parts) and _SITE.match(bare)):
            continue
        token = f"[URL_{len(urls) + 1}]"
        urls[token] = url
        line = line[:start] + token + line[start + len(url):]
        if _PROFILE.search(bare):
            links.append(url)
    return line


def _written_links(lines: tuple[str, ...]) -> Iterator[str]:
    """Links on the withheld lines: the candidate's own profile and website addresses."""
    for line in lines:
        for start, end in url_spans(line):
            url = trim_url_punctuation(line[start:end])
            bare = bare_link(url)
            explicit = url.lower().startswith(("http://", "https://", "www."))
            if explicit or _PROFILE_HOST.search(bare) or _SITE.match(bare):
                yield url


def _identifiers(words: tuple[str, ...], held: Private, links: tuple[str, ...]) -> Identifiers:
    """What must not leave. A street is also hidden without the flat and the town that follow it."""
    parts = tuple(w for w in words if w.casefold() not in _PARTICLES and len(w) > 1)
    streets = (_STREET_END.split(_LABEL.sub("", street.strip("-•*#_ ")))[0].strip() for street in held.streets)
    return Identifiers(
        names=(" ".join(words), *parts), emails=held.emails, phones=held.phones,
        streets=tuple(dict.fromkeys((*held.streets, *filter(None, streets)))),
        postal_codes=held.postal_codes, links=links, handles=held.handles,
    )  # fmt: skip


def withhold_identity(
    source_text: str, words: tuple[str, ...], *,
    private_lines: tuple[str, ...] = (), released_lines: tuple[str, ...] = (),
) -> WithheldIdentity:
    """``text`` is exactly what may be sent: work lines only, masked. Code reads everything else.

    ``private_lines`` are lines of ``text`` that the owner marked; they are removed too. ``released_lines`` are
    withheld lines that the owner lets go. One with a contact, an identifier or a name stays, whoever asks.
    """
    released = frozenset(line.strip() for line in released_lines if releasable(line, words))
    lines = classify(source_text, name=words, released=released)
    held = private_values(lines.withheld)
    blocks, dropped = split_private_blocks(lines.kept, released)
    kept = "\n".join(line for line in blocks if line.strip() != PLACEHOLDER_HARD_PII)
    name_parts = tuple(
        _folded(p) for w in words if w.casefold() not in _PARTICLES for p in w.split("-") if len(p) > 2
    )
    links = [*held.links, *_written_links(lines.withheld)]
    urls: dict[str, str] = {}
    sent = [
        _tokenise_links(line, name_parts, urls, links)
        for line in redact_hard_pii(kept).splitlines()  # contacts are handled above
    ]
    own = tuple(dict.fromkeys(links))
    identifiers = _identifiers(words, held, own)
    marked = {line.strip() for line in private_lines if line.strip()}
    shown = mask("\n".join(sent), identifiers)[0].splitlines()
    removed = tuple(line for line in shown if line.strip() in marked)
    text = "\n".join(line for line in shown if line.strip() not in marked).strip("\n")
    return WithheldIdentity(
        text, identifiers, tuple(urls.items()), own,
        tuple(line for line in (*lines.withheld, *dropped, *removed) if line.strip()),
        (*lines.releasable, *(line for line in dropped if releasable(line, words)), *removed),
    )


def _full_names(info: PersonalInfo, given: tuple[str, ...]) -> tuple[str, ...]:
    fulls = tuple(f"{g} {info.last_name}" for g in given if info.last_name)
    if info.first_name and info.middle_name and info.last_name:
        fulls += (f"{info.first_name} {info.middle_name} {info.last_name}",)
    return fulls


def _own_links(candidate: Candidate, given: tuple[str, ...]) -> list[Link]:
    """The profile's links, and the project links that carry the owner's name or handle.

    A project link to someone else's repository would mask that owner's name everywhere.
    """
    personal = [_folded(n) for n in (*given, candidate.personal_info.last_name or "") if len(n) > 2]
    personal += [_folded(bare_link(link.url).rpartition("/")[2]) for link in candidate.links]
    return [
        *candidate.links,
        *(
            link for project in candidate.projects for link in project.links
            if any(part and part in _folded(link.url) for part in personal)
        ),
    ]


def candidate_identifiers(candidate: Candidate) -> Identifiers:
    """Everything the stored profile knows that identifies the candidate."""
    info = candidate.personal_info
    given = tuple(n for n in (info.first_name,) if n)
    where = info.location
    return Identifiers(
        names=(*_full_names(info, given), *given, *(n for n in (info.middle_name, info.last_name) if n)),
        emails=(info.email,) if info.email else (),
        phones=(info.phone_number,) if info.phone_number else (),
        streets=(where.street,) if where and where.street else (),
        postal_codes=(where.postal_code,) if where and where.postal_code else (),
        links=tuple(link.url for link in _own_links(candidate, given)),
    )


def _link_type(url: str) -> str:
    host = bare_link(url).casefold().partition("/")[0]
    return "LinkedIn" if host.endswith("linkedin.com") else "GitHub" if host.endswith("github.com") else "Website"


def _name_key(text: str) -> str:
    return re.sub(r"[\W_]+", "", _folded(text))


def place_project_links(extracted: ExtractedResume, held: WithheldIdentity, source_text: str) -> ExtractedResume:
    """Give each project the links the résumé writes for it: the address ends in the project's name, or stands within
    three lines of it. The model often never sees them, because they hold the owner's account name."""
    names = [_name_key(project.name) for project in extracted.projects]
    known = {f"https://{bare_link(url)}": url for url in (*held.links, *(url for _, url in held.urls))}
    found: list[dict[str, ExtractedLink]] = [
        {link.url: link for link in project.links if f"https://{bare_link(link.url)}" in known}  # others are made up
        for project in extracted.projects
    ]
    lines = [_folded(line) for line in source_text.splitlines()]
    for whole, url in known.items():
        bare = bare_link(url)
        if _PROFILE.search(bare) or "linkedin.com" in bare.casefold() or any(whole in links for links in found):
            continue
        end = _name_key(bare.rstrip("/").rpartition("/")[2])
        at = next((n for n, name in enumerate(names) if name and name == end), None)
        row = next((n for n, line in enumerate(lines) if _folded(bare) in line), None)
        if at is None and row is not None:
            near = (_name_key(line) for line in reversed(lines[max(0, row - 3) : row + 1]))
            at = next((n for line in near for n, name in enumerate(names) if name and line.startswith(name)), None)
        if at is not None:
            found[at].setdefault(whole, ExtractedLink(type=_link_type(url), url=whole))
    return extracted.model_copy(update={"projects": [
        project.model_copy(update={"links": list(links.values())})
        for project, links in zip(extracted.projects, found, strict=True)
    ]})  # fmt: skip


def restore_links(extracted: ExtractedResume, held: WithheldIdentity) -> ExtractedResume:
    """Swap the tokens back for the real URLs and add the profile links the model was not shown."""
    text = extracted.model_dump_json(exclude_unset=True)
    for token, url in held.urls:  # a model sometimes drops the brackets
        text = re.sub(rf"\[?\b{token[1:-1]}\b\]?", json.dumps(url)[1:-1].replace("\\", r"\\"), text)
    restored = ExtractedResume.model_validate_json(text)
    links = {link.url: link for link in restored.links}
    for url in held.links:  # the text and the PDF's own annotations may both write the same address
        whole = url if "://" in url else f"https://{url}"
        links.setdefault(whole, ExtractedLink(type=_link_type(url), url=whole))
    return restored.model_copy(update={"links": [links[url] for url in one_per_account(links)]})
