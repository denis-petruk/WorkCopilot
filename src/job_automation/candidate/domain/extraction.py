"""Normalize extracted résumé evidence and map it into a v3 Candidate."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal, cast
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import ValidationError

from job_automation.candidate.domain.dates import (
    EducationEndStatus,
    format_partial_date,
    parse_education_end_date,
    parse_iso_partial_date,
    parse_partial_date,
)
from job_automation.candidate.domain.intake import (
    ExtractedCredential,
    ExtractedEducation,
    ExtractedExperience,
    ExtractedProject,
    ExtractedResume,
    ExtractedSkill,
    IntakeReviewState,
)
from job_automation.candidate.domain.models import (
    SKILL_REF_FIELDS,
    Candidate,
    Education,
    IntakeGap,
    Link,
    Location,
    MergeAmbiguity,
    MergeConflict,
    Position,
    PositionLocation,
    Project,
    intake_gap,
    is_http_url,
    is_prose_employment_type,
    plausible_person_name,
)
from job_automation.candidate.domain.privacy import (
    HEADING_KEYS,
    LocalPIIExtraction,
    has_identifier_value,
    recognize_country_name,
    redact_hard_pii,
    resume_heading,
    sanitize_redacted_values,
    trim_url_punctuation,
    url_spans,
)
from job_automation.candidate.domain.role_evidence import (
    ROLE_BULLETS,
    ROLE_DATES,
    anchored_leadership_projects,
    anchored_role_evidence,
    role_metadata_dates,
)
from job_automation.candidate.domain.skill_names import PlainSkillNames, SkillNames, strip_control_glyphs
from job_automation.candidate.domain.skill_names import match_text as match_text
from job_automation.shared.errors import CandidateInvariantError
from job_automation.shared.ids import stable_id
from job_automation.shared.llm import salvage
from job_automation.skills.domain.models import CandidateSkill

NoticeKind = Literal["position", "project", "education", "resume"]
_PRESENT_VALUES = {"present", "current"}
_SKILLS_HEADING = re.compile(r"[^:,;]{0,24}\bskills?\b[^:,;]{0,24}", re.IGNORECASE)
_TOP_LEVEL_COMMA = re.compile(r"[;,](?![^()]*\))")
_NON_SKILL_WORDS = frozenset({"skills", "tools", "technologies", "frameworks", "languages", "other", "misc"})
_NON_SKILL_PATTERNS = (
    re.compile(r"[A-Z][A-Za-z]+\.[A-Z]\w+"),  # Task.WhenAll
    re.compile(r"I[A-Z][a-z]+[A-Z]\w*"),  # IHttpClientFactory
    re.compile(r"[A-Z]{2,}s"),  # DTOs
)
_MAX_SKILL_NAME = 80
_ENTRY_FIELDS = ("experience", "projects", "education", "credentials")

_PLANNED_HEADING_RE = re.compile(
    r"\b(?:not yet verified|unverified|"
    r"planned\s+(?:portfolio|projects?|work|skills?|development|learning|study|roadmap)|"
    r"(?:learning|study)\s+(?:plan|roadmap)|"
    r"future\s+(?:projects?|skills?|learning|study)|"
    r"upcoming\s+(?:projects?|skills?))\b",
    re.IGNORECASE,
)


def _opens_planned_block(text: str) -> bool:
    """A planned label ('Planned projects', 'RAG — planned portfolio:') opens a block; a wrapped
    sentence that merely mentions 'unverified' does not."""
    if (match := _PLANNED_HEADING_RE.search(text)) is None:
        return False
    prefix = text[:match.start()].rstrip()
    return not prefix or (len(prefix) <= 40 and prefix.endswith(("—", "–", "-", ":", "(", "|")))


def _planned_label(text: str) -> bool:
    """A bullet is planned only when it is labelled ('RAG — planned portfolio: …', 'Planned projects:'),
    not when it merely starts with a planned phrase ('Planned development of a tide API')."""
    if not _opens_planned_block(text):
        return False
    match = _PLANNED_HEADING_RE.search(text)
    assert match is not None
    rest = text[match.end():].lstrip()
    return bool(text[:match.start()].strip()) or not rest or rest.startswith(("—", "–", ":", "(", "|"))


def _is_planned_label_line(cleaned: str, bare: str) -> bool:
    """A planned label line: any planned label on a plain line, a labelled one on a bullet line."""
    is_bullet = cleaned.lstrip().startswith(("-", "•", "*"))
    return _planned_label(bare) if is_bullet else _opens_planned_block(bare)


_PLANNED_LINE_RE = re.compile(
    r"(?:^\s*(?:current(?:ly)?|active|ongoing|in[- ]progress|planned|future|self)[- ]*"
    r"(?:study|studying|learning|exploring|preparing)\s*[:\-–—]|"
    r"\b(?:not yet verified|unverified|currently studying|currently learning|studying for|preparing for)\b|"
    r"\bno (?:completed )?hands-on implementation\b|"
    r"^\s*planned\s*:|"
    r"^\s*status\s*:\s*planned\b|"
    r"\((?:planned|unverified|not yet verified|in progress|studying|current study)\))",
    re.IGNORECASE,
)
_CPD_STUDY_LINE_RE = re.compile(
    r"\b(?:study|studying|self-study|learning|in progress|exam prep|planned)\b",
    re.IGNORECASE,
)
_PROTOTYPE_STATUS_RE = re.compile(r"^\s*status\s*:\s*.*\bprototype\b", re.IGNORECASE)
_CPD_HEADING_NAMES = frozenset({
    "cpd",
    "continuing education",
    "continuing professional development",
    "continuous professional development",
    "continuing professional development (cpd)",
    "professional development",
})
_NON_SKILL_SECTION_LABELS = frozenset({
    "address", "city", "country", "email", "e-mail", "github", "link", "linkedin",
    "links", "location", "mobile", "phone", "phone number", "postal code",
    "province", "state", "status", "technologies", "tech stack", "telephone", "website",
})


@dataclass(frozen=True, slots=True)
class ExtractionNotice:
    """One deterministic correction or drop made after model extraction."""

    entity_kind: NoticeKind
    item_index: int
    field_name: str
    reason: str
    blocking: bool
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class NormalizedExtraction:
    payload: ExtractedResume
    notices: tuple[ExtractionNotice, ...]


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _plain_line(raw: str) -> str:
    """A résumé line without its bullet, heading and bold markers."""
    return strip_control_glyphs(raw).strip().lstrip("-•*#").replace("**", "").strip()


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in cast(list[object], value) if isinstance(item, str) and item.strip()]


def _rows(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [cast(dict[str, object], item) for item in cast(list[object], value) if isinstance(item, dict)]


def _valid_url_authority(netloc: str, hostname: str | None, port: int | None) -> bool:
    if not hostname or hostname.endswith("..") or netloc.endswith(":"):
        return False
    try:
        ip_address(hostname)
    except ValueError:
        labels = hostname.rstrip(".").split(".")
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.IGNORECASE)
                   for label in labels):
            return False
    return port is None or 0 <= port <= 65535


def _supported_url(url: object, source_text: str) -> bool:
    if not isinstance(url, str):
        return False
    try:
        if not is_http_url(url):
            return False
        parsed = urlparse(url.strip())
        if not _valid_url_authority(parsed.netloc, parsed.hostname, parsed.port):
            return False
        probe = (
            parsed.scheme.casefold(), parsed.netloc.casefold(), parsed.path, parsed.params, parsed.query,
            parsed.fragment,
        )
        for start, end in url_spans(source_text):
            token = source_text[start:end]
            try:
                source = urlparse(token if token.lower().startswith(("http://", "https://")) else "https://" + token)
                if not _valid_url_authority(source.netloc, source.hostname, source.port):
                    continue
            except ValueError:
                continue
            source_parts = (
                source.scheme.casefold(), source.netloc.casefold(), source.path, source.params, source.query,
                source.fragment,
            )
            if probe == source_parts:
                return True
    except ValueError:
        return False
    return False


_MODEL_NOTE = re.compile(r"^\s*(?:reasoning|thinking|analysis|chain[- ]of[- ]thought)\s*:", re.IGNORECASE)


def _role_identity(text: str) -> str:
    return " ".join(re.findall(r"\w+", match_text(text)))


def _mentions_role_identity(line: str, identity: str) -> bool:
    return bool(identity) and f" {identity} " in f" {_role_identity(line)} "


def _structural_role_echo(entry: dict[str, object], headings: set[str], verified: tuple[str, ...]) -> bool:
    for field in ("title", "company"):
        name = _role_identity(_text(entry.get(field)) or "")
        if name in headings and not any(
            _mentions_role_identity(line, name) and not (
                (heading := resume_heading(line)) and not heading["inline"]
            )
            for line in verified
        ):
            return True
    return False


def _role_heading_parts(line: str) -> set[str]:
    return {
        match_text(re.sub(r"\s+\([^()]+\)\s*$", "", part.strip()))
        for part in re.split(r"[,|·–—]|\s+at\s+", line, flags=re.I)
    }


def _header_dates(lines: tuple[str, ...], i: int, title: str, company: str) -> tuple[re.Match[str] | None, int] | None:
    """When ``lines[i]`` heads this role: the dates on the header lines, and the last header line."""
    line = lines[i]
    inline = ROLE_DATES.search(line)
    if line.startswith(ROLE_BULLETS) or resume_heading(line):
        return None
    header = line[:inline.start()].rstrip(" (") if inline else line
    parts = _role_heading_parts(header)
    if {title, company} <= parts or (
        len(header) <= 120 and len(parts) > 1
        and _mentions_role_identity(header, _role_identity(title))
        and _mentions_role_identity(header, _role_identity(company))
    ):
        return inline, i
    # Some layouts put the title and company on their own adjacent lines.
    if len(line) > 100 or title not in parts or i + 1 >= len(lines):
        return None
    following = lines[i + 1]
    if len(following) > 100 or resume_heading(following) or following.startswith(ROLE_BULLETS):
        return None
    if company not in _role_heading_parts(following):
        return None
    return role_metadata_dates(following), i + 1


def _role_range(dates: re.Match[str]) -> tuple[str, str] | None:
    try:
        start = parse_partial_date(dates[1])
        end = parse_partial_date(dates[2])
    except (ValidationError, CandidateInvariantError):
        return None
    if not start.year or end.kind == "unknown" or not start.precedes_or_equals(end):
        return None
    start_text = format_partial_date(start)
    end_text = "Present" if end.kind == "ongoing" else format_partial_date(end)
    if start_text is None or end_text is None:
        return None
    return start_text, end_text


def _restore_position_evidence(entry: dict[str, object], lines: tuple[str, ...]) -> None:
    """Restore a unique range from the exact role header or its adjacent metadata."""
    title, company = match_text(_text(entry.get("title")) or ""), match_text(_text(entry.get("company")) or "")
    if not title or not company:  # redaction may have removed a required field before validation
        return
    matches: dict[tuple[str, str], list[str]] = {}
    for i in range(len(lines)):
        if (header := _header_dates(lines, i, title, company)) is None:
            continue
        dates, last = header
        if dates is None and last + 1 < len(lines) and (dates := role_metadata_dates(lines[last + 1])):
            last += 1
        if dates is None or (role_range := _role_range(dates)) is None:
            continue
        bullets = matches.setdefault(role_range, [])
        for following in lines[last + 1:]:
            if not following.startswith(ROLE_BULLETS):
                break
            if (bullet := sanitize_redacted_values(following[2:].strip())) and bullet not in bullets:
                bullets.append(bullet)
    if len(matches) != 1:
        return
    (start_text, end_text), bullets = next(iter(matches.items()))
    entry.update(start_date=start_text, end_date=end_text)
    if not entry.get("highlights") and bullets:
        entry["highlights"] = bullets


def _recover_employment_type(
    entry: dict[str, object], index: int, notices: list[ExtractionNotice]
) -> None:
    raw = entry.get("employment_type")
    if not isinstance(raw, str) or not is_prose_employment_type(raw):
        return
    entry["employment_type"] = None
    entry["highlights"] = [*_strings(entry.get("highlights")), raw.strip()]
    notices.append(
        ExtractionNotice("position", index, "employment_type", "misplaced_prose_recovered", True, raw.strip())
    )


def _resolve_education_end_status(
    end_iso: str | None, detected: EducationEndStatus | None, stated: object
) -> EducationEndStatus | None:
    if end_iso is None:
        return None
    if detected == "expected" or stated == "expected":
        return "expected"
    if stated == "completed":
        return "completed"
    return detected


def _reject_dates(
    entry: dict[str, object], kind: NoticeKind, index: int, notices: list[ExtractionNotice], stated: str,
) -> None:
    """Drop dates that cannot be right and ask the owner to check them."""
    entry["start_date"] = None
    entry["end_date"] = None
    if kind == "education":
        entry["end_date_status"] = None
    notices.append(ExtractionNotice(kind, index, "end_date", "date_consistency_requires_review", True, stated))


def _normalize_entry_dates(
    entry: dict[str, object], kind: NoticeKind, index: int, notices: list[ExtractionNotice]
) -> None:
    start_raw = _text(entry.get("start_date"))
    end_raw = _text(entry.get("end_date"))
    try:
        start = parse_partial_date(start_raw)
        end = parse_partial_date(end_raw)
    except (ValidationError, CandidateInvariantError):
        return _reject_dates(entry, kind, index, notices, f"{start_raw} .. {end_raw}")
    if start.kind == "ongoing":
        start = parse_partial_date(None)
    if start.year is not None and end.year is not None and not start.precedes_or_equals(end):
        return _reject_dates(entry, kind, index, notices, f"{start_raw} .. {end_raw}")
    entry["start_date"] = format_partial_date(start)
    entry["end_date"] = "Present" if end.kind == "ongoing" else format_partial_date(end)


def _normalize_education_dates(entry: dict[str, object], index: int, notices: list[ExtractionNotice]) -> None:
    start_raw = _text(entry.get("start_date"))
    end_raw = _text(entry.get("end_date"))
    try:
        start_iso = format_partial_date(parse_partial_date(start_raw))
        end_iso, detected = parse_education_end_date(end_raw)
    except (ValidationError, CandidateInvariantError):
        return _reject_dates(entry, "education", index, notices, f"{start_raw} .. {end_raw}")
    if start_iso is not None and end_iso is not None:
        if not parse_iso_partial_date(start_iso).precedes_or_equals(parse_iso_partial_date(end_iso)):
            return _reject_dates(entry, "education", index, notices, f"{start_raw} .. {end_raw}")
    entry["start_date"] = start_iso
    entry["end_date"] = end_iso
    entry["end_date_status"] = _resolve_education_end_status(end_iso, detected, entry.get("end_date_status"))


def _filter_links(
    container: dict[str, object], kind: NoticeKind, index: int, notices: list[ExtractionNotice], source_text: str
) -> None:
    links = container.get("links")
    if not isinstance(links, list):
        return
    kept: list[object] = []
    for link in cast(list[object], links):
        url = link.get("url") if isinstance(link, dict) else None
        if isinstance(url, str):
            candidate = trim_url_punctuation(url.strip())
            if not candidate.lower().startswith(("http://", "https://")):
                candidate = "https://" + candidate
            if _supported_url(candidate, source_text):
                url = candidate
                assert isinstance(link, dict)
                link["url"] = url
        if _supported_url(url, source_text):
            kept.append(link)
            continue
        notices.append(
            ExtractionNotice(kind, index, "links", "unsupported_url_dropped", False, _text(url))
        )
    container["links"] = kept


def split_project_name(name: str, description: str | None) -> tuple[str, str | None]:
    """Conservatively split 'Name — Subtitle' into (name, description) when description is empty."""
    if description is not None and description.strip():
        return name, description
    for sep in (" — ", " – ", ": ", " - "):
        if sep in name:
            left, right = name.split(sep, 1)
            left, right = left.strip(), right.strip()
            if left and right and len(left) <= 80 and "," not in left:
                return left, right
    return name, description


def coursework_skill_names(coursework: Sequence[str]) -> tuple[str, ...]:
    """Extract short, skill-like tokens from coursework while ignoring long course titles."""
    found: list[str] = []
    seen: set[str] = set()
    for item in coursework:
        cleaned = item.strip()
        if (
            not cleaned
            or len(cleaned) > 32
            or any(ch in "!?;" for ch in cleaned)
            or cleaned.endswith(".")
            or ". " in cleaned
        ):
            continue
        tokens = cleaned.split()
        if not 1 <= len(tokens) <= 3 or not all(any(ch.isalpha() for ch in tok) for tok in tokens):
            continue
        key = match_text(cleaned)
        if key and key not in seen:
            seen.add(key)
            found.append(cleaned)
    return tuple(found)


_PLAIN_NAMES = PlainSkillNames()
_NO_STACKS: Mapping[str, str] = {}
_STACK_SPLIT = re.compile(r"[,|·/]")
_NON_HEADING_START = "-•*–—·"
_URL_OR_DOMAIN_RE = re.compile(r"://|www\.|[a-z0-9-]+\.[a-z]{2,}/", re.IGNORECASE)
_DATE_META_RE = re.compile(
    r"\b(?:19|20)\d{2}\b|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+(?:19|20)\d{2}\b",
    re.IGNORECASE,
)
_TECH_PREFIX_RE = re.compile(r"^(?:technologies|tech\s*stack|stack|tools)\s*:\s*(.+)$", re.IGNORECASE)
_STATUS_PREFIX_RE = re.compile(r"^status\s*:\s*(.+)$", re.IGNORECASE)


def _stack_line(line: str, *, allow_single: bool = False) -> str | None:
    """A plain, short, comma-style line of tech items with no contact, URL, or date content (D8)."""
    # A wrapped PDF line runs from the stack into the description: "Python, SQLite. An agent that ..."
    raw = re.split(r"\.\s+(?=[A-Z])", strip_control_glyphs(line).strip())[0]
    if not raw or raw[0] in _NON_HEADING_START or raw.endswith(".") or len(raw) > 160:
        return None
    digits = sum(ch.isdigit() for ch in raw)
    if "@" in raw or _URL_OR_DOMAIN_RE.search(raw) or _DATE_META_RE.search(raw) or digits >= 7:
        return None
    if has_identifier_value(raw) or redact_hard_pii(raw)[1]:
        return None
    min_items = 1 if allow_single else 2
    items = [item for item in _STACK_SPLIT.split(raw) if item.strip()]
    if len(items) < min_items or any(len(item.split()) > 5 for item in items):  # prose has long "items"
        return None
    return raw


def _is_projects_heading(line: str) -> str | None:
    hm = resume_heading(line)
    if hm is None:
        return None
    return HEADING_KEYS.get(hm["label"].lower())


def _iter_resume_section_lines(source_text: str) -> Iterator[tuple[str, bool, bool]]:
    """Yield (clean_line, in_projects, is_section_heading) for each non-empty résumé line."""
    in_projects = False
    for raw in source_text.splitlines():
        stripped = strip_control_glyphs(raw).strip()
        if not stripped:
            continue
        clean = stripped.replace("**", "").lstrip("#").strip()
        if not clean:
            continue
        if (section_key := _is_projects_heading(clean)) is not None or resume_heading(clean) is not None:
            in_projects = section_key == "projects"
            yield clean, in_projects, True
            continue
        yield clean, in_projects, False


@dataclass(frozen=True)
class _ProjectLine:
    """One résumé line classified against the project block it belongs to (``project`` is None outside blocks)."""

    project: str | None
    kind: str  # heading | outside | tech | status | note | stack | meta | name
    clean: str
    body: str


def _is_project_meta_line(clean: str) -> bool:
    """URL/date/sentence/long-line guard: such lines describe a project but never name one."""
    return bool(
        _URL_OR_DOMAIN_RE.search(clean)
        or _DATE_META_RE.search(clean)
        or clean.endswith(".")
        or len(clean) > 100
    )


def _iter_project_block_lines(source_text: str) -> Iterator[_ProjectLine]:
    """Single source of project-block state: names projects and classifies other lines for stacks and caveats."""
    current: str | None = None
    lines_since_project = 0
    for clean, in_projects, is_heading in _iter_resume_section_lines(source_text):
        if is_heading:
            current = None
            lines_since_project = 0
            yield _ProjectLine(None, "heading", clean, "")
            continue
        body = clean.lstrip("-•*").strip()
        if not in_projects:
            yield _ProjectLine(None, "outside", clean, body)
            continue
        if _TECH_PREFIX_RE.match(body):
            kind = "tech"
        elif _STATUS_PREFIX_RE.match(body):
            kind = "status"
        elif clean[0] in _NON_HEADING_START:
            kind = "note"
        elif current is not None and lines_since_project == 0 and _stack_line(clean) is not None:
            kind = "stack"
        elif current is not None and _is_project_meta_line(clean):
            kind = "meta"
        else:
            current = match_text(split_project_name(clean, None)[0])
            lines_since_project = 0
            yield _ProjectLine(current, "name", clean, body)
            continue
        lines_since_project += 1
        yield _ProjectLine(current, kind, clean, body)


def project_tech_stacks(source_text: str) -> dict[str, str]:
    """match_text(project name) -> stack string from Technologies: or the line below the project heading."""
    stacks: dict[str, str] = {}
    prev_heading: str | None = None
    for line in _iter_project_block_lines(source_text):
        if line.kind == "heading":
            prev_heading = None
        elif line.kind == "outside":
            if (tech_m := _TECH_PREFIX_RE.match(line.body)) is not None and prev_heading is not None:
                if (stack := _stack_line(tech_m[1], allow_single=True)) is not None:
                    stacks.setdefault(match_text(split_project_name(prev_heading, None)[0]), stack)
            elif prev_heading is not None and (stack := _stack_line(line.clean)) is not None:
                stacks.setdefault(match_text(split_project_name(prev_heading, None)[0]), stack)
            prev_heading = line.clean
        elif line.project is not None:
            if line.kind == "tech" and (tech_m := _TECH_PREFIX_RE.match(line.body)) is not None:
                if (stack := _stack_line(tech_m[1], allow_single=True)) is not None:
                    stacks.setdefault(line.project, stack)
            elif line.kind == "stack" and (stack := _stack_line(line.clean)) is not None:
                stacks.setdefault(line.project, stack)
    return stacks


def _extract_status_caveats(source_text: str) -> dict[str, str]:
    """Extract 'Status: ...' caveat lines per project block so prototype statuses stay in highlights."""
    caveats: dict[str, str] = {}
    for line in _iter_project_block_lines(source_text):
        if line.kind != "status" or line.project is None:
            continue
        if (status_m := _STATUS_PREFIX_RE.match(line.body)) is not None and status_m[1].strip():
            caveats.setdefault(line.project, f"Status: {status_m[1].strip()}")
    return caveats


def partition_planned_lines(
    source_text: str, *, explicit_only: bool = False,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Partition résumé lines into (verified_lines, unverified_lines) deterministically.

    ``explicit_only`` counts as unverified only planned blocks and lines that open with a planned or
    current-study label, not completed CPD lines or entries that merely mention study or progress.
    """
    verified: list[str] = []
    unverified: list[str] = []
    in_planned_block = False
    in_cpd_block = False
    for raw in source_text.splitlines():
        cleaned = strip_control_glyphs(raw).strip()
        if not cleaned:
            continue
        bare = re.sub(r"\*+|`", "", cleaned.lstrip("-•*#").strip()).strip()
        if _PROTOTYPE_STATUS_RE.match(bare):
            verified.append(cleaned)
        elif not cleaned.lstrip().startswith(("-", "•", "*")) and _opens_planned_block(bare):
            in_planned_block = True
            in_cpd_block = False
            unverified.append(cleaned)
        elif _is_planned_label_line(cleaned, bare):  # a bulleted planned label is planned but opens no block
            unverified.append(cleaned)
        elif (hm := resume_heading(bare)) is not None:
            label_low = hm["label"].lower()
            in_planned_block = False
            in_cpd_block = HEADING_KEYS.get(label_low) == "cpd" or label_low in _CPD_HEADING_NAMES
            if hm["inline"].strip() and _PLANNED_LINE_RE.search(hm["inline"]):
                unverified.append(cleaned)
            else:
                verified.append(cleaned)
        elif in_planned_block or (_PLANNED_LINE_RE.match(bare) if explicit_only else (
            _PLANNED_LINE_RE.search(bare) or (in_cpd_block and _CPD_STUDY_LINE_RE.search(bare))
        )):
            unverified.append(cleaned)
        else:
            verified.append(cleaned)
    return tuple(verified), tuple(unverified)


def _normalize_blob(lines: Sequence[str]) -> str:
    return " ".join(" ".join(strip_control_glyphs(line).casefold() for line in lines).split())


def _text_mentions_skill(blob: str, name: str) -> bool:
    key = match_text(name)
    if not key or not blob:
        return False
    return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", blob, re.IGNORECASE))


def is_planned_skill(
    name: str,
    source_category: str | None,
    *,
    verified_lines: tuple[str, ...],
    unverified_lines: tuple[str, ...],
    from_planned_entry: bool = False,
) -> bool:
    """True when a skill comes only from planned/unverified/current-study text and is unverified elsewhere."""
    verified_blob = _normalize_blob(verified_lines)
    if _text_mentions_skill(verified_blob, name):
        return False
    if from_planned_entry:
        return True
    if source_category is not None:
        cat_key = match_text(source_category)
        if (
            _PLANNED_HEADING_RE.search(source_category)
            or _PLANNED_LINE_RE.search(source_category)
            or cat_key in {"planned", "current study", "study"}
        ):
            return True
    unverified_blob = _normalize_blob(unverified_lines)
    return _text_mentions_skill(unverified_blob, name)


def _is_planned_entry_dict(entry: Mapping[str, object]) -> bool:
    for field in ("name", "title", "program", "description"):
        val = entry.get(field)
        if isinstance(val, str) and (_PLANNED_HEADING_RE.search(val) or _PLANNED_LINE_RE.search(val)):
            return True
    return False


def is_skill_name(name: str, *, names: SkillNames) -> bool:
    """Deterministic non-skill filter (D2); catalog-known names always pass."""
    text = name.strip()
    if not text:
        return False
    if names.known(text):
        return True
    if len(text) > _MAX_SKILL_NAME or names.key(text) in _NON_SKILL_WORDS:
        return False
    return not any(pattern.fullmatch(text) for pattern in _NON_SKILL_PATTERNS)


def clean_skills(
    skills: Sequence[ExtractedSkill], *, names: SkillNames, source_text: str | None = None,
) -> list[ExtractedSkill]:
    """Filter non-skills and unverified planned skills, then dedup by ``names.key`` (D5)."""
    verified_lines, unverified_lines = (
        partition_planned_lines(source_text) if source_text is not None else ((), ())
    )
    groups: dict[str, list[ExtractedSkill]] = {}
    for skill in skills:
        if not is_skill_name(skill.name, names=names):
            continue
        if source_text is not None and is_planned_skill(
            skill.name,
            skill.source_category,
            verified_lines=verified_lines,
            unverified_lines=unverified_lines,
        ):
            continue
        groups.setdefault(names.key(skill.name), []).append(skill)
    kept: list[ExtractedSkill] = []
    for group in groups.values():
        category = next((s.source_category for s in group if s.source_category), None)
        kept.append(ExtractedSkill(name=strip_control_glyphs(group[0].name).strip(), source_category=category))
    return kept


def clean_candidate_skills(
    skills: Sequence[CandidateSkill],
    *,
    names: SkillNames,
    confirmed: frozenset[str] = frozenset(),
    section: Mapping[str, tuple[str, str]] | None = None,
    source_text: str | None = None,
) -> list[CandidateSkill]:
    """Filter non-skills & planned skills (human-confirmed exempt), dedup by ``names.key``, union refs (D5, D6)."""
    sect = section or {}
    verified_lines, unverified_lines = (
        partition_planned_lines(source_text) if source_text is not None else ((), ())
    )
    groups: dict[str, list[CandidateSkill]] = {}
    for skill in skills:
        is_confirmed = any(path.startswith(f"skill:{skill.candidate_skill_id}.") for path in confirmed)
        if not is_confirmed and not is_skill_name(skill.name, names=names):
            continue
        if (
            not is_confirmed
            and source_text is not None
            and is_planned_skill(
                skill.name,
                skill.source_category,
                verified_lines=verified_lines,
                unverified_lines=unverified_lines,
            )
        ):
            continue
        groups.setdefault(names.key(skill.name), []).append(skill)
    cleaned: list[CandidateSkill] = []
    for group in groups.values():
        head = next((s for s in group if match_text(s.name) in sect), group[0])
        name, category = sect.get(match_text(head.name), (strip_control_glyphs(head.name).strip(), None))
        category = category or next((s.source_category for s in group if s.source_category), None)
        union = {
            field: list(dict.fromkeys(ref for member in group for ref in getattr(member, field)))
            for field in SKILL_REF_FIELDS
        }
        cleaned.append(head.model_copy(update={**union, "name": name, "source_category": category}))
    return cleaned


def skill_id_map(
    before: Sequence[CandidateSkill], after: Sequence[CandidateSkill], *, names: SkillNames
) -> dict[str, str | None]:
    """Each stored skill id -> the id of the kept skill with the same identity key (None when dropped)."""
    kept_by_key = {names.key(skill.name): skill.candidate_skill_id for skill in after}
    return {skill.candidate_skill_id: kept_by_key.get(names.key(skill.name)) for skill in before}


def _remap_skill_field_key(field_key: str, mapping: Mapping[str, str | None]) -> str | None:
    """``skill:<id>.<field>`` re-pointed at the kept id; None when the skill was dropped."""
    if not field_key.startswith("skill:") or "." not in field_key:
        return field_key
    stored_id, _, field = field_key[len("skill:"):].partition(".")
    kept = mapping.get(stored_id, stored_id)
    return None if kept is None else f"skill:{kept}.{field}"


def remap_review_skill_ids(review: IntakeReviewState, mapping: Mapping[str, str | None]) -> IntakeReviewState:
    """Re-point review items that reference a stored skill id at the kept duplicate (or drop them) (D6, R7)."""
    gaps: dict[str, IntakeGap] = {}
    for gap in review.gaps:
        field_key = _remap_skill_field_key(gap.field_key, mapping)
        if field_key is None:
            continue
        if field_key != gap.field_key:
            gap = gap.model_copy(update={"field_key": field_key, "gap_id": stable_id("gap", field_key, gap.reason)})
        gaps.setdefault(gap.gap_id, gap)
    ambiguities: list[MergeAmbiguity] = []
    for item in review.ambiguities:
        if item.entity_kind == "skill":
            targets = list(dict.fromkeys(
                kept for target in item.candidate_entity_ids if (kept := mapping.get(target, target)) is not None
            ))
            resolved = item.resolved_target_id
            resolved = mapping.get(resolved, resolved) if resolved is not None else None
            item = item.model_copy(update={"candidate_entity_ids": targets, "resolved_target_id": resolved})
        ambiguities.append(item)
    conflicts: list[MergeConflict] = []
    for conflict in review.conflicts:
        if conflict.target_entity_id is not None and mapping.get(conflict.target_entity_id, "") is None:
            continue
        field_key = _remap_skill_field_key(conflict.field_key, mapping)
        if field_key is None:
            continue
        target = conflict.target_entity_id
        if target is not None:
            target = mapping.get(target, target)
        conflicts.append(conflict.model_copy(update={"field_key": field_key, "target_entity_id": target}))
    return review.model_copy(update={"gaps": tuple(gaps.values()), "ambiguities": tuple(ambiguities),
                                     "conflicts": tuple(conflicts)})


def _keep_detail(detail: str, names: SkillNames) -> bool:
    text = detail.strip()
    if re.search(r"\d", text) and not names.known(text):
        return False
    if not is_skill_name(text, names=names):
        return False
    return text[0].isupper() or text[0] == "." or names.known(text)


def _section_items(body: str, names: SkillNames) -> list[str]:
    """Split one skills line into names: ``,`` ``;`` `` and `` split, ``A/B`` splits on whitespace-free single tokens,
    parenthesised detail becomes its own skill (digits mean a duration or version, so that detail is dropped)."""
    found: list[str] = []
    for part in _TOP_LEVEL_COMMA.split(body):
        for item in re.split(r"\s+and\s+", part.strip().rstrip(".")):
            detail = re.fullmatch(r"(.+?)\s*\((.*)\)", item.strip())
            extra = [d for d in _TOP_LEVEL_COMMA.split(detail[2]) if _keep_detail(d, names)] if detail else []
            pieces = [detail[1], *extra] if detail else [item]
            for piece in pieces:
                halves = [h.strip() for h in piece.split("/")]
                if len(halves) > 1 and all(len(h) >= 3 and not any(ch.isspace() for ch in h) for h in halves):
                    found.extend(halves)
                else:
                    found.append(piece.strip())
    return [name for name in found if 0 < len(name) <= 40]


_LANGUAGE_LABELS = {"languages", "programming languages"}


class _SkillSections:
    """Reads a résumé line by line and collects what its skills sections list."""

    def __init__(self, names: SkillNames) -> None:
        self.found: dict[str, tuple[str, str]] = {}
        self._names = names
        self._heading = ""  # set while inside a skills section
        self._category = ""
        self._buffer = ""  # items not yet split

    def flush(self) -> None:
        if self._buffer and self._category:
            for name in _section_items(self._buffer, self._names):
                self.found.setdefault(match_text(name), (name, self._category))
        self._buffer = ""

    def _close(self) -> None:
        self.flush()
        self._heading = self._category = ""

    def skip_planned(self, raw: str) -> None:
        """A planned line is not read; a planned heading also ends the section."""
        if not raw.lstrip().startswith(("-", "•", "*")) and _PLANNED_HEADING_RE.search(raw.strip()):
            self._close()

    def read(self, raw: str) -> None:
        # Strip markdown bullets, bold, and heading markers.
        line = re.sub(r"\*+|`", "", raw.strip().lstrip("-•*#").strip()).strip()
        if not line:
            self.flush()  # a blank line does not end the section
            return
        label, colon, rest = line.partition(":")
        label, rest = label.strip(), rest.strip()
        if _SKILLS_HEADING.fullmatch(label):
            self._open(label, rest)
        elif resume_heading(line) is not None and not (
            self._heading and rest and label.casefold() in _LANGUAGE_LABELS
        ):
            self._close()
        elif self._heading and colon:
            self._row(label, rest)
        elif self._heading:
            self._continue(raw, line)

    def _open(self, label: str, items: str) -> None:
        self.flush()
        self._category = label
        if items:  # the whole section is on the heading line
            self._buffer = items
            self._close()
        else:
            self._heading = label

    def _row(self, label: str, items: str) -> None:
        """A 'category: items' line, unless the label belongs to another part of the résumé."""
        key = label.casefold()
        if key not in _LANGUAGE_LABELS and (
            key in _NON_SKILL_SECTION_LABELS or (key in HEADING_KEYS and HEADING_KEYS[key] != "skills")
        ):
            self._close()
            return
        self.flush()
        self._category, self._buffer = label, items

    def _continue(self, raw: str, line: str) -> None:
        """A line without a label: a bullet, a wrapped row, a plain list, or the end of the section."""
        if raw.lstrip()[:1] in "-•*":
            self.flush()
            self._buffer = line
        elif self._buffer:
            if self._buffer.rstrip().endswith(".") or len(line) > 80 or any(x in line for x in ("—", "–", "://")):
                self._close()
            else:
                self._buffer = f"{self._buffer} {line}"
        elif re.search(r"[,;]", line):
            self._buffer = line
        else:
            self._close()


def section_skills(source_text: str, names: SkillNames | None = None) -> tuple[tuple[str, str], ...]:
    """Every skill listed in a skills section of the source, as (name, category): the line label, else the heading."""
    sections = _SkillSections(names or PlainSkillNames())
    unverified = set(partition_planned_lines(source_text)[1])
    for raw in source_text.splitlines():
        clean = strip_control_glyphs(raw)
        if clean.strip() in unverified:
            sections.skip_planned(clean)
        else:
            sections.read(clean)
    sections.flush()
    return tuple(sections.found.values())


_DEGREE_PATTERN = (
    r"(?:Ph\.?D\.?|D\.Phil\.?|M\.D\.|J\.D\.|Ed\.D\.|M\.Sc\.?|M\.S\.|M\.A\.|M\.Eng\.?|"
    r"MBA|M\.B\.A\.|M\.F\.A\.|M\.P\.H\.|LL\.M\.|B\.Sc\.?|B\.S\.|B\.A\.|B\.Eng\.?|B\.E\.|"
    r"B\.Tech\.?|BBA|B\.B\.A\.|B\.F\.A\.|LL\.B\.|"
    r"Doctor(?:ate)? of Philosophy|Master(?:'s)?(?: of (?!in\b)[A-Za-z]+(?: (?!in\b)[A-Za-z]+)*)?|"
    r"Bachelor(?:'s)?(?: of (?!in\b)[A-Za-z]+(?: (?!in\b)[A-Za-z]+)*)?|Associate(?:'s)?(?: Degree)?|"
    r"Advanced Diploma|Graduate Certificate|Postgraduate Certificate|Diploma|Certificate)"
)
_CRED_PROG_RE = re.compile(
    rf"^(?P<cred>{_DEGREE_PATTERN})(?:\s+(?:in|of)\s+|\s*[,–—-]\s*|\s+)(?P<prog>.+?)$",
    re.IGNORECASE,
)
_CRED_ONLY_RE = re.compile(rf"^(?P<cred>{_DEGREE_PATTERN})$", re.IGNORECASE)
_CRED_INLINE_RE = re.compile(
    rf"(?P<cred>{_DEGREE_PATTERN})\s+(?:in|of)\s+(?P<prog>[A-Za-z][^\n(;,]+)",
    re.IGNORECASE,
)


def _split_education_credential(entry: dict[str, object], source_text: str | None = None) -> None:
    cred = _text(entry.get("credential"))
    prog = _text(entry.get("program"))
    if cred is None and prog is not None:
        if _CRED_ONLY_RE.fullmatch(prog):
            entry["credential"] = prog
            entry["program"] = None
            return
        if m := _CRED_PROG_RE.fullmatch(prog):
            entry["credential"] = m["cred"].strip()
            entry["program"] = m["prog"].strip()
            return
    elif cred is not None and prog is None:
        if m := _CRED_PROG_RE.fullmatch(cred):
            entry["credential"] = m["cred"].strip()
            entry["program"] = m["prog"].strip()
            return
    if _text(entry.get("credential")) is None and source_text:
        inst = _text(entry.get("institution"))
        for raw in source_text.splitlines():
            clean = _plain_line(raw)
            if not clean:
                continue
            matches_entry = (prog and prog.casefold() in clean.casefold()) or (
                inst and inst.casefold() in clean.casefold()
            )
            if matches_entry and (m := _CRED_INLINE_RE.search(clean)):
                entry["credential"] = m["cred"].strip()
                if prog is None:
                    entry["program"] = m["prog"].strip()
                return


def _lines_near(source_text: str, keys: set[str]) -> Iterator[str]:
    """Each line that names one of the keys, with up to two plain lines that follow it."""
    lines = source_text.splitlines()
    for index, raw in enumerate(lines):
        clean = _plain_line(raw)
        if not clean or not any(key in match_text(clean) for key in keys):
            continue
        yield clean
        for following in lines[index + 1 : index + 3]:
            stripped = strip_control_glyphs(following).strip()
            if not stripped or stripped[0] in "-•*" or resume_heading(stripped) is not None:
                break
            yield stripped.replace("**", "").strip()


def _is_city_or_remote(text: str) -> bool:
    location, unparsed = normalize_position_location(text)
    return not unparsed and (location == "remote" or (isinstance(location, Location) and location.city is not None))


def _backfill_position_location(entry: dict[str, object], source_text: str) -> None:
    """A location the model left out, read from the lines beside the company or title."""
    if _text(entry.get("location")) is not None:
        return
    company = _text(entry.get("company"))
    title = _text(entry.get("title"))
    keys = {key for key in (match_text(company or ""), match_text(title or "")) if key}
    for line in _lines_near(source_text, keys):
        for segment in re.split(r"\s*[|·•;—–]\s*", line):
            text = segment.strip()
            if text and match_text(text) not in keys and _is_city_or_remote(text):
                entry["location"] = text
                return


def _plausible_issuer(val: str) -> bool:
    cleaned = val.strip()
    if not cleaned or len(cleaned) > 80:
        return False
    if cleaned.casefold() in {"in progress", "completed", "planned", "current", "present"}:
        return False
    if _DATE_META_RE.fullmatch(cleaned) or re.fullmatch(r"\d{4}(?:\s*[-–—]\s*(?:\d{4}|present))?", cleaned, re.I):
        return False
    return any(ch.isalpha() for ch in cleaned)


def _restore_credential_year(entry: dict[str, object], lines: tuple[str, ...]) -> None:
    """Only a unique 'Name — Issuer, YYYY' in a credential section is sufficient evidence."""
    name, issuer = _text(entry.get("name")), _text(entry.get("issuer"))
    if not name or not issuer or _text(entry.get("date")):
        return
    pattern = re.compile(
        rf"{re.escape(name)}\s+(?:[-—–|·])\s+{re.escape(issuer)},\s*((?:19|20)\d{{2}})", re.IGNORECASE
    )
    in_credentials = False
    years = set()
    for line in lines:
        if heading := resume_heading(line):
            in_credentials = HEADING_KEYS.get(heading["label"].lower()) == "credentials"
        elif in_credentials and (match := pattern.fullmatch(line)):
            years.add(match[1])
    if len(years) == 1:
        entry["date"] = years.pop()


def _backfill_credential_issuer(entry: dict[str, object], source_text: str) -> None:
    if _text(entry.get("issuer")) is not None:
        return
    name = _text(entry.get("name"))
    if not name:
        return
    for sep in (" — ", " – ", " | ", " - "):
        if sep in name:
            left, right = name.split(sep, 1)
            if left.strip() and _plausible_issuer(right):
                entry["name"] = left.strip()
                entry["issuer"] = right.strip()
                return
    name_key = match_text(name)
    for raw in source_text.splitlines():
        clean = _plain_line(raw)
        if not clean or name_key not in match_text(clean):
            continue
        m = re.search(rf"{re.escape(name)}\s*(?:[—–|·]| - )\s*(?P<rest>.+)$", clean, re.IGNORECASE)
        if m is None:
            continue
        rest = re.split(r"\s*(?:\||·|\(\d{4}\))", m["rest"], maxsplit=1)[0].strip()
        if _plausible_issuer(rest):
            entry["issuer"] = rest
            return


def _stated_range(text: str | None) -> tuple[str, str] | None:
    """The first literal date range in ``text``, normalized, so spellings of one range compare equal."""
    if not text or (found := ROLE_DATES.search(text)) is None:
        return None
    try:
        start, end = parse_partial_date(found[1]), parse_partial_date(found[2])
    except (ValidationError, CandidateInvariantError):
        return None
    return format_partial_date(start) or found[1], format_partial_date(end) or found[2]


def _represents(row: Mapping[str, object], title: str, organization: str, dates: tuple[str, str] | None) -> bool:
    name, description = _text(row.get("name")) or "", _text(row.get("description"))
    stated = _stated_range(description)
    if stated and dates and stated != dates:  # a different stint of the same title
        return False
    mentions = _role_identity(f"{name} {description or ''}")
    return match_text(split_project_name(name, None)[0]) == match_text(title) or all(
        _mentions_role_identity(mentions, _role_identity(part)) for part in (title, organization)
    )


def _recover_leadership_entries(data: dict[str, object], source_text: str) -> None:
    # Leadership/community entries are projects, never roles. Add only dated source anchors.
    in_leadership = False
    lines: list[str] = []
    for raw in strip_control_glyphs(source_text).splitlines():
        line = raw.strip().replace("**", "").strip()
        bare = re.sub(r"`", "", line.lstrip("-•*#").strip()).strip()
        if heading := resume_heading(line):
            in_leadership = HEADING_KEYS.get(heading["label"].lower()) == "leadership"
        elif _is_planned_label_line(line, bare) or _PLANNED_LINE_RE.match(bare):
            # Only a planned label ends the section; a duty that mentions 'unverified' does not.
            in_leadership = False
        # Keep adjacency intact; do not attach dates across an excluded block.
        lines.append(line if in_leadership else "")

    anchors = anchored_leadership_projects("\n".join(lines))
    if not anchors:
        return
    leadership = {(_role_identity(project.name), _role_identity(org)) for org, project in anchors}
    work = {
        (_role_identity(role.title), _role_identity(role.company))
        for role in anchored_role_evidence(source_text, sections=frozenset({"experience"}))
    }
    if "experience" in data:  # a leadership entry returned as a role moves to its project row
        data["experience"] = [
            row for row in _rows(data.get("experience"))
            if (identity := (
                _role_identity(_text(row.get("title")) or ""), _role_identity(_text(row.get("company")) or ""),
            )) not in leadership or identity in work
        ]
    projects = _rows(data.get("projects"))
    for organization, project in anchors:
        dates = _stated_range(project.description)
        if not any(_represents(row, project.name, organization, dates) for row in projects):
            projects.append(project.model_dump(exclude_none=True))
    data["projects"] = projects


def _merge_projects(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """One row per project name; rows with different stated date ranges stay separate stints."""
    merged: list[dict[str, object]] = []
    for row in rows:
        key, dates = match_text(_text(row.get("name")) or ""), _stated_range(_text(row.get("description")))
        for prior in merged:
            other = _stated_range(_text(prior.get("description")))
            if match_text(_text(prior.get("name")) or "") != key or (dates and other and dates != other):
                continue
            for field, value in row.items():
                current = prior.get(field)
                if isinstance(current, list) and isinstance(value, list):
                    current.extend(item for item in cast(list[object], value) if item not in current)
                elif not current:
                    prior[field] = value
            break
        else:
            merged.append(row)
    return merged


def _is_planned_entry(entry: Mapping[str, object], verified: tuple[str, ...], planned: tuple[str, ...]) -> bool:
    """An entry named only in a planned block or on a line labelled as planned or current study."""
    name = _text(entry.get("name"))
    return name is not None and is_planned_skill(name, None, verified_lines=verified, unverified_lines=planned)


def _filter_entry_skills(entry: dict[str, object], verified: tuple[str, ...], unverified: tuple[str, ...]) -> None:
    raw_skills = entry.get("skills")
    if not isinstance(raw_skills, list):
        return
    planned_entry = _is_planned_entry_dict(entry)
    entry["skills"] = [
        item
        for item in cast(list[object], raw_skills)
        if isinstance(item, str)
        and not is_planned_skill(
            item, None, verified_lines=verified, unverified_lines=unverified, from_planned_entry=planned_entry
        )
    ]


def _normalize_experience(
    data: dict[str, object], source_text: str, verified: tuple[str, ...], unverified: tuple[str, ...],
    notices: list[ExtractionNotice], *, role_evidence_only: bool,
) -> None:
    source_key = match_text(source_text).replace("-", " ")
    headings = {
        _role_identity(h["label"]) for line in verified if (h := resume_heading(line)) and not h["inline"]
    }
    experience = [
        entry for entry in _rows(data.get("experience")) if not _structural_role_echo(entry, headings, verified)
    ]
    if "experience" in data:
        data["experience"] = experience
    for index, entry in enumerate(experience):
        if not role_evidence_only:
            _restore_position_evidence(entry, verified)
        kind = _text(entry.get("employment_type"))
        if kind and (
            _MODEL_NOTE.match(kind) or len(kind) > 300 or match_text(kind).replace("-", " ") not in source_key
        ):
            entry["employment_type"] = None
        _recover_employment_type(entry, index, notices)
        _normalize_entry_dates(entry, "position", index, notices)
        if not role_evidence_only:
            _backfill_position_location(entry, source_text)
        _filter_entry_skills(entry, verified, unverified)


def _normalize_projects(
    data: dict[str, object], source_text: str, verified: tuple[str, ...], unverified: tuple[str, ...],
    notices: list[ExtractionNotice],
) -> None:
    status_caveats = _extract_status_caveats(source_text)
    for index, entry in enumerate(_rows(data.get("projects"))):
        raw_name = entry.get("name")
        raw_desc = entry.get("description")
        if isinstance(raw_name, str) and (raw_desc is None or isinstance(raw_desc, str)):
            entry["name"], entry["description"] = split_project_name(raw_name, raw_desc)
        _filter_links(entry, "project", index, notices, source_text)
        caveat = status_caveats.get(match_text(str(entry.get("name", "")))) or (
            status_caveats.get(match_text(split_project_name(raw_name, None)[0]))
            if isinstance(raw_name, str)
            else None
        )
        if caveat is not None:
            highlights = _strings(entry.get("highlights"))
            if not any(caveat.casefold() in h.casefold() for h in highlights):
                entry["highlights"] = [*highlights, caveat]
        _filter_entry_skills(entry, verified, unverified)


def _drop_planned_entries(data: dict[str, object], source_text: str, verified: tuple[str, ...]) -> None:
    """Projects and credentials that are only planned or being studied are not facts yet."""
    _, planned = partition_planned_lines(source_text, explicit_only=True)
    if "projects" in data:
        data["projects"] = _merge_projects(
            [entry for entry in _rows(data.get("projects")) if not _is_planned_entry(entry, verified, planned)]
        )
    if "credentials" in data:
        data["credentials"] = [
            entry for entry in _rows(data.get("credentials")) if not _is_planned_entry(entry, verified, planned)
        ]


def _normalize_skill_rows(
    data: dict[str, object], source_text: str, names: SkillNames, verified: tuple[str, ...],
    unverified: tuple[str, ...],
) -> None:
    section = {match_text(name): (name, category) for name, category in section_skills(source_text, names)}
    rows = [
        row
        for row in _rows(data.get("skills"))
        if not is_planned_skill(
            str(row.get("name", "")),
            _text(row.get("source_category")),
            verified_lines=verified,
            unverified_lines=unverified,
        )
    ]
    for row in rows:
        key = match_text(str(row.get("name", "")))
        if (hit := section.get(key)) is not None:
            row["source_category"] = hit[1]  # the section's category wins over the model's (D1)
            if sum(match_text(str(r.get("name", ""))) == key for r in rows) > 1:
                row["name"] = hit[0]  # spelling variants of one name collapse to the section's (D5)
    listed = {match_text(str(row.get("name", ""))) for row in rows}  # entry skills merge later
    missing = [
        {"name": name, "source_category": category} for key, (name, category) in section.items() if key not in listed
    ]
    if missing or rows or "skills" in data:
        data["skills"] = [*rows, *missing]


def validate_and_normalize_extraction(
    payload: ExtractedResume, *, source_text: str, names: SkillNames = _PLAIN_NAMES
) -> NormalizedExtraction:
    """Apply deterministic corrections the model cannot be trusted to make."""
    data: dict[str, object] = sanitize_redacted_values(payload.model_dump(exclude_unset=True))
    notices: list[ExtractionNotice] = []
    verified, unverified = partition_planned_lines(source_text)
    if not payload.role_evidence_only:  # Partial recovery permits only the rows proved by the role scanner.
        _recover_leadership_entries(data, source_text)
    _normalize_experience(
        data, source_text, verified, unverified, notices, role_evidence_only=payload.role_evidence_only
    )
    _normalize_projects(data, source_text, verified, unverified, notices)
    _drop_planned_entries(data, source_text, verified)
    for index, entry in enumerate(_rows(data.get("education"))):
        _normalize_education_dates(entry, index, notices)
        _split_education_credential(entry, source_text)
        _filter_entry_skills(entry, verified, unverified)
    for entry in _rows(data.get("credentials")):
        _backfill_credential_issuer(entry, source_text)
        _restore_credential_year(entry, verified)
        _filter_entry_skills(entry, verified, unverified)
    _filter_links(data, "resume", 0, notices, source_text)
    _normalize_skill_rows(data, source_text, names, verified, unverified)
    normalized = salvage(ExtractedResume, data)  # one bad item or field is dropped, not the whole résumé
    if normalized is None or (
        any(data.get(field) for field in (*_ENTRY_FIELDS, "skills"))
        and not any(getattr(normalized, field) for field in (*_ENTRY_FIELDS, "skills"))
    ):
        raise CandidateInvariantError("candidate:invalid_extracted_field")
    return NormalizedExtraction(normalized, tuple(notices))


def _iso_date(raw: str | None) -> str | None:
    try:
        return format_partial_date(parse_partial_date(raw))
    except (ValidationError, CandidateInvariantError):
        return None


def _education_end(raw: str | None) -> tuple[str | None, EducationEndStatus | None]:
    try:
        return parse_education_end_date(raw)
    except (ValidationError, CandidateInvariantError):
        return None, None


def _is_current(raw: str | None) -> bool | None:
    if raw is None:
        return None
    if raw.strip().casefold() in _PRESENT_VALUES:
        return True
    try:
        return False if parse_partial_date(raw).year is not None else None
    except (ValidationError, CandidateInvariantError):
        return None


def _map_links(links: Sequence[object] | None, make_id: Callable[[str], str]) -> list[Link]:
    mapped: list[Link] = []
    for link in links or []:
        if isinstance(link, dict) and is_http_url(str(link.get("url", ""))):
            mapped.append(
                Link(link_id=make_id("lnk"), type=str(link.get("type", "")), url=str(link.get("url", "")).strip())
            )
    return mapped


_REMOTE_EXACT = frozenset({"remote", "fully remote", "100% remote", "remote work", "work from home", "wfh"})
_REMOTE_PREFIXES = ("remote ", "remote(", "remote/", "remote-", "remote,")
_REMOTE_SUFFIXES = (" remote", "(remote)", "/remote", "-remote")
_HYBRID_TAG_RE = re.compile(
    r"(?:\(\s*(?:hybrid|on-?site|onsite|in[- ]person|in[- ]office)\s*\)|"
    r"(?:^|\s*[|,·/—–-]\s*)(?:hybrid|on-?site|onsite)(?:\s*[|,·/—–-]\s*|$))",
    re.IGNORECASE,
)


def _city_location(text: str) -> Location | None:
    """'City, Country', 'City, ST' or 'City, Region, Country'."""
    parts = [part.strip() for part in text.split(",")]
    if not (2 <= len(parts) <= 3 and all(parts)):
        return None
    city = parts[0]
    if not any(ch.isalpha() for ch in city) or any(ch.isdigit() or ch == "/" for ch in city):
        return None
    coded = bool(re.fullmatch(r"[A-Za-z]{2}", parts[1]))
    if len(parts) == 2:
        if (country := recognize_country_name(parts[1])) is not None:
            return Location(city=city, country=country)
        return Location(city=city, region=parts[1].upper()) if coded else None
    if (country := recognize_country_name(parts[2])) is None:
        return None
    if coded:
        return Location(city=city, region=parts[1].upper(), country=country)
    if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,40}", parts[1]):
        return Location(city=city, region=parts[1], country=country)
    return None


def normalize_position_location(raw: str | None) -> tuple[PositionLocation | None, bool]:
    """Parse stated position location into 'remote', structured Location, or unparsed."""
    if raw is None or not raw.strip():
        return None, False
    cleaned = " ".join(raw.strip().split())
    lowered = cleaned.casefold()
    if (
        lowered in _REMOTE_EXACT
        or lowered.startswith(_REMOTE_PREFIXES)
        or lowered.endswith(_REMOTE_SUFFIXES)
    ):
        return "remote", False
    cleaned = " ".join(_HYBRID_TAG_RE.sub(" ", cleaned).split()).strip(" ,|-–—·/")
    if not cleaned:
        return None, True
    if (country := recognize_country_name(cleaned)) is not None:
        return Location(country=country), False
    location = _city_location(cleaned)
    return location, location is None


def _map_personal_info(
    payload: ExtractedResume, local_pii: LocalPIIExtraction | None
) -> tuple[dict[str, object], list[IntakeGap]]:
    """Names from the model, contact details and address from the local scan."""
    gaps: list[IntakeGap] = []
    personal: dict[str, object] = {}
    for name in ("first_name", "middle_name", "last_name"):
        if name in payload.model_fields_set:
            value: str | None = getattr(payload, name)
            personal[name] = (value.strip() or None) if value else None
    location: dict[str, str] = {}
    if local_pii is not None:
        for name in ("email", "phone_number"):
            if contact := getattr(local_pii, name):
                personal[name] = contact
        location = {
            name: value
            for name in ("street", "unit", "city", "region", "postal_code", "country")
            if (value := getattr(local_pii, name)) is not None
        }
    local_country = location.get("country")
    model_country = recognize_country_name(payload.location_country) if payload.location_country else None
    if local_country is not None and model_country is not None:
        if local_country.casefold() != model_country.casefold():
            gaps.append(
                intake_gap(
                    "personal_info.location.country",
                    "location_country_conflict",
                    detail=f"local={local_country}; model={model_country}",
                )
            )
    effective_country = local_country or model_country
    if effective_country is not None:
        location["country"] = effective_country
    if location:
        personal["location"] = location
    return personal, gaps


class _SkillCollector:
    """One skill per identity key, with references to the entries that name it."""

    def __init__(self, names: SkillNames, make_id: Callable[[str], str], source_text: str | None) -> None:
        self.names = names
        self.make_id = make_id
        self.source_text = source_text
        self.lines = partition_planned_lines(source_text) if source_text is not None else ((), ())
        self.skills: dict[str, dict[str, object]] = {}
        self.listed: frozenset[str] = frozenset()  # names from the skills list itself

    def _row(self, key: str, name: str) -> dict[str, object]:
        return self.skills.setdefault(key, {"candidate_skill_id": self.make_id("csk"), "name": name.strip()})

    def add_listed(self, skills: Sequence[ExtractedSkill]) -> None:
        listed = clean_skills(skills, names=self.names, source_text=self.source_text)
        self.listed = frozenset(match_text(skill.name) for skill in listed)
        for skill in listed:
            target = self._row(self.names.key(skill.name), skill.name)
            if skill.source_category is not None:
                target.setdefault("source_category", skill.source_category)

    def add(
        self, skill_names: list[str] | None, relation: str, row_id: str, *, planned_entry: Mapping[str, object],
    ) -> None:
        verified, unverified = self.lines
        from_planned_entry = _is_planned_entry_dict(planned_entry)
        for name in skill_names or []:
            if self.source_text is not None and is_planned_skill(
                name, None, verified_lines=verified, unverified_lines=unverified,
                from_planned_entry=from_planned_entry,
            ):
                continue
            if not (key := self.names.key(name)):
                continue
            refs = cast(list[str], self._row(key, name).setdefault(relation, []))
            if row_id not in refs:
                refs.append(row_id)


def _map_position(role: ExtractedExperience, position_id: str, gaps: list[IntakeGap]) -> Position:
    employment_type = role.employment_type
    highlights = list(role.highlights or [])
    if employment_type is not None and is_prose_employment_type(employment_type):
        highlights.append(employment_type.strip())
        employment_type = None
    current = _is_current(role.end_date)
    location, unparsed = normalize_position_location(role.location)
    if unparsed and role.location:
        field_key = f"position:{position_id}.location"
        gaps.append(intake_gap(field_key, "location_unparsed", detail=role.location.strip()[:200]))
    return Position(
        position_id=position_id,
        title=role.title,
        employment_type=employment_type,
        location=location,
        start_date=_iso_date(role.start_date),
        end_date=None if current else _iso_date(role.end_date),
        is_current=current,
        highlights=highlights,
    )


def _map_employment(
    roles: Sequence[ExtractedExperience], skills: _SkillCollector, gaps: list[IntakeGap]
) -> tuple[list[dict[str, object]], tuple[str, ...]]:
    """Positions grouped by employer, and the position ids in the order the roles were given."""
    employments: dict[str, dict[str, object]] = {}
    position_ids: list[str] = []
    for role in roles:
        position_id = skills.make_id("pos")
        position_ids.append(position_id)
        position = _map_position(role, position_id, gaps)
        employer = employments.setdefault(
            match_text(role.company),
            {"employment_id": skills.make_id("emp"), "company": role.company, "positions": []},
        )
        cast(list[Position], employer["positions"]).append(position)
        skills.add(role.skills, "position_ids", position_id, planned_entry={})
    return list(employments.values()), tuple(position_ids)


def _map_projects(
    entries: Sequence[ExtractedProject], skills: _SkillCollector, tech_stacks: Mapping[str, str]
) -> list[Project]:
    projects: list[Project] = []
    for entry in entries:
        project_id = skills.make_id("proj")
        projects.append(
            Project(
                project_id=project_id,
                name=entry.name,
                description=entry.description,
                highlights=list(entry.highlights or []),
                tech_stack=tech_stacks.get(match_text(entry.name)),
                links=_map_links([link.model_dump(exclude_unset=True) for link in entry.links or []], skills.make_id),
            )
        )
        skills.add(
            entry.skills, "project_ids", project_id,
            planned_entry={"name": entry.name, "description": entry.description},
        )
    return projects


def _map_education(rows: Sequence[ExtractedEducation], skills: _SkillCollector) -> list[Education]:
    education: list[Education] = []
    for row in rows:
        education_id = skills.make_id("edu")
        end_iso, detected = _education_end(row.end_date)
        education.append(
            Education(
                education_id=education_id,
                institution=row.institution,
                program=row.program,
                credential=row.credential,
                location=row.location,
                start_date=_iso_date(row.start_date),
                end_date=end_iso,
                end_date_status=_resolve_education_end_status(end_iso, detected, row.end_date_status),
                coursework=list(row.coursework or []),
            )
        )
        planned_entry = {"program": row.program}
        skills.add(row.skills, "education_ids", education_id, planned_entry=planned_entry)
        if row.coursework:  # D4: a course title is a skill only when also named in the skills section
            taught = [
                n for n in coursework_skill_names(row.coursework)
                if match_text(n) in skills.listed or skills.names.known(n)
            ]
            skills.add(taught, "education_ids", education_id, planned_entry=planned_entry)
    return education


def _map_credentials(entries: Sequence[ExtractedCredential], skills: _SkillCollector) -> list[dict[str, object]]:
    credentials: list[dict[str, object]] = []
    for entry in entries:
        credential_id = skills.make_id("cred")
        credentials.append(
            {
                "credential_id": credential_id,
                "name": entry.name,
                "issuer": entry.issuer,
                "date": _iso_date(entry.date),
                "description": entry.description,
            }
        )
        skills.add(
            entry.skills, "credential_ids", credential_id,
            planned_entry={"name": entry.name, "description": entry.description},
        )
    return credentials


def _without_placeholders(payload: ExtractedResume) -> ExtractedResume:
    """The payload with redaction placeholders removed from every value."""
    raw: dict[str, object] = payload.model_dump(exclude_unset=True)
    scrubbed = sanitize_redacted_values(raw)
    if scrubbed == raw:
        return payload
    try:
        return ExtractedResume.model_validate(scrubbed)
    except ValidationError:
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None


def _map_stated_fields(payload: ExtractedResume, make_id: Callable[[str], str]) -> dict[str, object]:
    """The fields that need no more than renaming; only what the model stated."""
    data: dict[str, object] = {}
    if "professional_summary" in payload.model_fields_set:
        data["professional_summary"] = payload.professional_summary
    if payload.interests is not None:
        data["interests"] = [value.strip() for value in payload.interests if value.strip()]
    if payload.languages is not None:
        data["languages"] = [
            {"language_id": make_id("lang"), "name": row.name, "proficiency": row.proficiency}
            for row in payload.languages
        ]
    if payload.links is not None:
        data["links"] = _map_links([link.model_dump(exclude_unset=True) for link in payload.links], make_id)
    return data


def map_extracted_resume_indexed(
    payload: ExtractedResume,
    local_pii: LocalPIIExtraction | None = None,
    *,
    candidate_id: str | None = None,
    id_factory: Callable[[str], str] | None = None,
    names: SkillNames = _PLAIN_NAMES,
    tech_stacks: Mapping[str, str] = _NO_STACKS,
    source_text: str | None = None,
) -> tuple[Candidate, tuple[str, ...], tuple[IntakeGap, ...]]:
    payload = _without_placeholders(payload)
    make_id = id_factory or (lambda prefix: f"{prefix}-{uuid4().hex}")
    data: dict[str, object] = {"candidate_id": candidate_id or make_id("cand")}
    personal, gaps = _map_personal_info(payload, local_pii)
    if personal:
        data["personal_info"] = personal

    skills = _SkillCollector(names, make_id, source_text)
    skills.add_listed(payload.skills or [])
    employment, position_ids = _map_employment(payload.experience or [], skills, gaps)
    sections = (
        ("employment", payload.experience, employment),
        ("projects", payload.projects, _map_projects(payload.projects or [], skills, tech_stacks)),
        ("education", payload.education, _map_education(payload.education or [], skills)),
        ("credentials", payload.credentials, _map_credentials(payload.credentials or [], skills)),
    )
    data.update({field: rows for field, stated, rows in sections if stated is not None})
    data.update(_map_stated_fields(payload, make_id))
    if payload.skills is not None or skills.skills:
        data["skills"] = list(skills.skills.values())
    try:
        return Candidate.model_validate(data), position_ids, tuple(gaps)
    except (ValidationError, CandidateInvariantError):
        raise CandidateInvariantError("candidate:invalid_extracted_field") from None


def bind_extraction_notices(
    candidate: Candidate,
    notices: tuple[ExtractionNotice, ...] | list[ExtractionNotice],
    *,
    position_ids: Sequence[str] | None = None,
) -> tuple[IntakeGap, ...]:
    """Attach each notice to the stable entity ID allocated during mapping."""
    ordered_positions = (
        list(position_ids)
        if position_ids is not None
        else [position.position_id for employer in candidate.employment for position in employer.positions]
    )
    ids_by_kind: dict[str, list[str]] = {
        "position": ordered_positions,
        "project": [project.project_id for project in candidate.projects],
        "education": [entry.education_id for entry in candidate.education],
    }
    gaps: dict[str, IntakeGap] = {}
    for notice in notices:
        if notice.entity_kind == "resume":
            field_key = notice.field_name
        else:
            ids = ids_by_kind[notice.entity_kind]
            if not 0 <= notice.item_index < len(ids):
                continue
            field_key = f"{notice.entity_kind}:{ids[notice.item_index]}.{notice.field_name}"
        gap = intake_gap(field_key, notice.reason, blocking=notice.blocking, detail=notice.detail)
        gaps.setdefault(gap.gap_id, gap)
    return tuple(gaps.values())


_NAME_PREFIX = re.compile(r"^(?:curriculum vitae|résumé|resume|cv)\s*[-–—:|]\s*", re.IGNORECASE)
_NAME_END = re.compile(r"[|·•,;]|\s[-–—]\s")
_NOT_A_NAME = frozenset({
    "analyst", "consultant", "contact", "curriculum", "data", "designer", "developer", "education", "engineer",
    "experience", "intern", "junior", "manager", "profile", "projects", "resume", "résumé", "scientist", "senior",
    "skills", "software", "student", "summary", "vitae",
})  # fmt: skip


def _name_words(line: str) -> tuple[str, ...] | None:
    """The words of a line that opens with a short capitalised name, else None."""
    if resume_heading(line):
        return None
    words = _NAME_END.split(_NAME_PREFIX.sub("", line).strip())[0].split()
    named = 2 <= len(words) <= 4 and words[0][0].isupper() and words[-1][0].isupper()
    if not named or any(not plausible_person_name(w) or w.casefold() in _NOT_A_NAME for w in words):
        return None
    return tuple(words)


def _content_lines(text: str) -> list[str]:
    return [line for raw in text.splitlines() if (line := raw.strip().lstrip("#*_ ").strip("*_ "))]


def name_line(text: str) -> tuple[str, ...] | None:
    """The name on the first line that has content, the only place trusted enough to mask it everywhere."""
    lines = [x for x in _content_lines(text) if x.casefold() not in _NOT_A_NAME]
    return _name_words(lines[0]) if lines else None
