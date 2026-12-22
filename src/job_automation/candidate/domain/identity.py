"""Keep the name and profile links out of the résumé extraction request; code puts the links back.

Contact details are already scrubbed by ``privacy``. The name is stored by ``fill_missing_name`` from the source.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from job_automation.candidate.domain.extraction import name_line
from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.candidate.domain.models import Candidate
from job_automation.candidate.domain.privacy import (
    HEADING_KEYS,
    LocalPIIExtraction,
    resume_heading,
    trim_url_punctuation,
    url_spans,
)
from job_automation.shared.egress import Identifiers, bare_link, mask

# A scheme-less domain in the header. Lowercase ending only, so "Node.js" and "ASP.NET" stay prose.
_SITE = re.compile(r"(?:[\w-]+\.)+(?:com|net|org|io|dev|me|ai|co|app|ca|xyz|tech|info|site|page|blog|us|uk)(?:/\S*)?$")
_PROFILE = re.compile(r"(?:linkedin\.com/in|github\.com|gitlab\.com)/[^/?#]+$", re.IGNORECASE)
_PROFILE_HOST = re.compile(r"(?:^|\.)(?:linkedin|github|gitlab)\.com(?:/|$)", re.IGNORECASE)
_PARTICLES = frozenset({"van", "von", "de", "del", "da", "der", "den", "la", "le", "bin", "al"})


@dataclass(frozen=True, slots=True, repr=False)
class WithheldIdentity:
    text: str  # safe for the model
    identifiers: Identifiers  # for the egress guard
    urls: tuple[tuple[str, str], ...]  # (token in the text, the real URL)
    links: tuple[str, ...]  # the candidate's own profile and website links


def withhold_identity(source_text: str, local: LocalPIIExtraction) -> WithheldIdentity:
    text = local.llm_safe_text
    header_end = 0
    for line in text.splitlines(keepends=True):
        heading = resume_heading(line)
        if heading and HEADING_KEYS.get(" ".join(heading["label"].lower().split())):
            break
        header_end += len(line)
    urls: dict[str, str] = {}
    links: list[str] = []
    for start, end in reversed(url_spans(text)):
        url = trim_url_punctuation(text[start:end])
        in_header = start < header_end
        bare = bare_link(url)
        explicit = url.lower().startswith(("http://", "https://", "www.")) or bool(_PROFILE_HOST.search(bare))
        if not explicit and not (in_header and _SITE.match(bare)):
            continue
        token = f"[URL_{len(urls) + 1}]"
        urls[token] = url
        text = text[:start] + token + text[start + len(url):]
        if in_header or _PROFILE.search(bare):
            links.insert(0, url)
    own = tuple(dict.fromkeys(links))
    names: tuple[str, ...] = ()
    if words := name_line(source_text):
        parts = tuple(w for w in words if w.casefold() not in _PARTICLES and len(w) > 1)
        names = (" ".join(words), *parts)
    identifiers = Identifiers(
        names=names,
        emails=(local.email,) if local.email else (),
        phones=(local.phone_number,) if local.phone_number else (),
        streets=(local.street,) if local.street else (),
        postal_codes=(local.postal_code,) if local.postal_code else (),
        links=own,
    )
    return WithheldIdentity(mask(text, identifiers)[0], identifiers, tuple(urls.items()), own)


def candidate_identifiers(candidate: Candidate) -> Identifiers:
    """Everything the stored profile knows that identifies the candidate."""
    info = candidate.personal_info
    given = tuple(n for n in (info.preferred_name, info.first_name) if n)
    fulls = tuple(f"{g} {info.last_name}" for g in given if info.last_name)
    if info.first_name and info.middle_name and info.last_name:
        fulls += (f"{info.first_name} {info.middle_name} {info.last_name}",)
    where = info.location
    links = [*candidate.links, *(link for project in candidate.projects for link in project.links)]
    return Identifiers(
        names=(*fulls, *given, *(n for n in (info.middle_name, info.last_name) if n)),
        emails=(info.email,) if info.email else (),
        phones=(info.phone_number,) if info.phone_number else (),
        streets=(where.street,) if where and where.street else (),
        postal_codes=(where.postal_code,) if where and where.postal_code else (),
        links=tuple(link.url for link in links),
    )


def _link_type(url: str) -> str:
    host = bare_link(url).casefold().partition("/")[0]
    return "LinkedIn" if host.endswith("linkedin.com") else "GitHub" if host.endswith("github.com") else "Website"


def restore_links(extracted: ExtractedResume, held: WithheldIdentity) -> ExtractedResume:
    """Swap the tokens back for the real URLs and add the profile links the model was not shown."""
    urls = dict(held.urls)

    def back(value: object) -> object:
        if isinstance(value, str):
            return re.sub(r"\[URL_\d+\]", lambda m: urls.get(m[0], m[0]), value)
        if isinstance(value, list):
            return [back(item) for item in value]
        if isinstance(value, dict):
            return {k: back(v) for k, v in value.items()}
        return value

    data = extracted.model_dump(exclude_unset=True)
    restored = {key: back(value) for key, value in data.items()}
    listed = restored.get("links")
    found = list(listed) if isinstance(listed, list) else []
    seen = {bare_link(str(link.get("url", ""))).casefold() for link in found if isinstance(link, dict)}
    found += [{"type": _link_type(u), "url": u} for u in held.links if bare_link(u).casefold() not in seen]
    if found:
        restored["links"] = found
    if restored == data:
        return extracted
    result = ExtractedResume.model_validate(restored)
    if extracted.role_evidence_only:
        result.mark_role_evidence_only()
    return result
