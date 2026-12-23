"""Keep only what the résumé states about each entry the model returned: the one check on a model's reading.

One rule: a value stays when the lines of its own entry support it, else it is emptied. Spelling, case, accents,
dashes, line wraps, province and state codes, degree and month forms do not count as differences.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import cast

from pydantic import ValidationError

from job_automation.candidate.domain.dates import PartialDate, format_partial_date, parse_partial_date
from job_automation.candidate.domain.privacy import HEADING_KEYS, recognize_country_name, resume_heading
from job_automation.candidate.domain.skill_names import SkillNames, strip_control_glyphs
from job_automation.shared.errors import CandidateInvariantError

_CA = (
    "ab:alberta,bc:british columbia,mb:manitoba,nb:new brunswick,nl:newfoundland and labrador,ns:nova scotia,"
    "nt:northwest territories,nu:nunavut,on:ontario,pe:prince edward island,qc:quebec,sk:saskatchewan,yt:yukon"
)
_US = (
    "al:alabama,ak:alaska,az:arizona,ar:arkansas,ca:california,co:colorado,ct:connecticut,de:delaware,"
    "dc:district of columbia,fl:florida,ga:georgia,hi:hawaii,id:idaho,il:illinois,in:indiana,ia:iowa,ks:kansas,"
    "ky:kentucky,la:louisiana,me:maine,md:maryland,ma:massachusetts,mi:michigan,mn:minnesota,ms:mississippi,"
    "mo:missouri,mt:montana,ne:nebraska,nv:nevada,nh:new hampshire,nj:new jersey,nm:new mexico,ny:new york,"
    "nc:north carolina,nd:north dakota,oh:ohio,ok:oklahoma,or:oregon,pa:pennsylvania,ri:rhode island,"
    "sc:south carolina,sd:south dakota,tn:tennessee,tx:texas,ut:utah,vt:vermont,va:virginia,wa:washington,"
    "wv:west virginia,wi:wisconsin,wy:wyoming"
)
_REGIONS: dict[str, tuple[str, str]] = {  # code -> (name, country)
    code: (name, country)
    for country, table in (("United States", _US), ("Canada", _CA))
    for code, name in (pair.split(":") for pair in table.split(","))
}
_DEGREES = (
    r"\b(bachelor|b\.?sc|b\.?s\b|b\.?a\b|b\.?eng|b\.?tech|bba)",
    r"\b(master|m\.?sc|m\.?s\b|m\.?a\b|m\.?eng|mba)",
    r"\b(doctor|ph\.?\s?d|d\.phil)",
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_ONGOING = re.compile(r"\b(?:present|current(?:ly)?|now|ongoing|today|since)\b|\d{4}\s*[-–—]\s*$", re.I | re.M)
_EXPECTED = re.compile(r"\b(?:expected|anticipated|candidate|pursuing|in progress)\b", re.I)
_REMOTE = re.compile(r"\b(?:remote(?:ly)?|wfh|work(?:ing)? from home)\b", re.I)
_BULLET = re.compile(r"^\s*[-•*–·◦▪●‣\ue000-\uf8ff]")
_PLANNED_BLOCK = re.compile(
    r"\b(?:not yet verified|unverified|"
    r"planned\s+(?:portfolio|projects?|work|skills?|development|learning|study|roadmap)|"
    r"(?:learning|study)\s+(?:plan|roadmap)|(?:future|upcoming)\s+(?:projects?|skills?|learning|study))\b",
    re.IGNORECASE,
)
_PLANNED_LINE = re.compile(
    r"^(?:(?:current(?:ly)?|active|ongoing|in[- ]progress|planned|future|self)[- ]*"
    r"(?:study|studying|learning|exploring|preparing)\b|studying for\b|preparing for\b|planned\s*:|"
    r"status\s*:\s*planned\b|not yet verified\b|unverified\b)|"
    r"\bno (?:completed )?hands-on (?:[\w-]+ ){0,3}(?:implementation|experience)\b|"
    r"(?:[—–(]|\s-)\s*current(?:ly)? (?:study|studying|learning)\b|"
    r"\((?:planned|unverified|not yet verified|studying|current study)\)",
    re.IGNORECASE,
)


def _planned(line: str) -> tuple[bool, bool]:
    """(this line states no fact, it also opens a planned block)."""
    bare = re.sub(r"\*+|`", "", line.strip().lstrip("-•*#").strip()).strip()
    bullet = bool(_BULLET.match(line))
    if found := _PLANNED_BLOCK.search(bare):
        prefix, rest = bare[: found.start()].rstrip(), bare[found.end() :].lstrip()
        label = not rest or rest.startswith(("—", "–", ":", "(", "|"))
        opens = not prefix or (len(prefix) <= 40 and prefix.endswith(("—", "–", "-", ":", "(", "|")))
        if opens and (not bullet or label or bool(prefix)):
            return True, not bullet
    return bool(_PLANNED_LINE.search(bare)), False


def stated_lines(source_text: str) -> list[str]:
    """The résumé without planned work and current study."""
    kept, planned = [], False
    for raw in source_text.splitlines():
        line = strip_control_glyphs(raw).strip()
        if not line:
            continue
        if heading := resume_heading(line):
            planned = False
            kept.append(line if not _planned(line)[0] else heading["label"])
            continue
        skip, opens = _planned(line)
        planned = planned or opens
        if not (planned or skip):
            kept.append(line)
    return kept


def _words(text: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+[+#]*", re.sub(r"\bco-op\b", "coop", plain.casefold()))


def _stem(word: str) -> str:
    for suffix in ("ship", "ing", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


class _Text:
    """A stretch of the résumé that values are looked up in."""

    def __init__(self, lines: Iterable[str]) -> None:
        self.raw = "\n".join(lines)
        words = _words(self.raw)
        self.bag = {_stem(w) for w in words}
        self.joined = "".join(words)

    def has(self, value: str) -> bool:
        words = _words(value)
        joined = "".join(words)
        stated = all(_stem(w) in self.bag for w in words)
        return bool(words) and (stated or (len(joined) >= 5 and joined in self.joined))

    def mostly(self, value: str) -> bool:
        """Prose: every number, and at least four in five of the longer words (a model may reword a little)."""
        words = _words(value)
        long = [w for w in words if len(w) > 3 and w.isalpha()]
        return (
            all(w in self.bag for w in words if w.isdigit())
            and 5 * sum(_stem(w) in self.bag for w in long) >= 4 * len(long)
        )

    def skill(self, value: str, names: SkillNames) -> bool:
        if self.has(value):
            return True
        key, words = names.key(value), _words(self.raw)
        return any(names.key(" ".join(words[i : i + n])) == key for n in (1, 2, 3, 4) for i in range(len(words)))

    def date(self, value: str) -> str | None:
        """``value`` at the precision the text states; None when the text does not give it at all."""
        stated = re.sub(r"(?i)^expected\b[\s:,-]*", "", value.strip())
        try:
            parsed = parse_partial_date(stated)
        except (ValidationError, CandidateInvariantError):
            return value  # not a calendar date: the date check rejects it with a notice
        if parsed.kind == "ongoing":
            return value if _ONGOING.search(self.raw) else None
        if parsed.year is None:
            return value
        if not re.search(rf"(?<!\d){parsed.year}(?!\d)|['’]{parsed.year % 100:02d}\b", self.raw):
            return None
        if parsed.month is None:
            return value
        month, year = parsed.month, parsed.year
        named = rf"\b{_MONTHS[month - 1]}[a-z]*\b\.?,?\s*(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s*)?(?:['’]?\d|[-–—]|to\b)"
        numeric = rf"(?<!\d){year}[-/.]0?{month}(?!\d)|(?<!\d)0?{month}[/.](?:\d{{1,2}}[/.])?{year}"
        if not re.search(f"{named}|{numeric}", self.raw, re.I):
            return str(year)
        if parsed.day is None or re.search(rf"(?<!\d)0?{parsed.day}(?!\d)", self.raw):
            return value
        return format_partial_date(PartialDate(kind="year_month", year=year, month=month))

    def place(self, value: str) -> str | None:
        """A location with every part the text does not state taken out; no city or country left is no location."""
        if _REMOTE.search(value):
            return value if _REMOTE.search(self.raw) else None
        parts = [p.strip() for p in value.split(",") if p.strip()]
        kept = [p for i, p in enumerate(parts) if self._place_part(p, first=i == 0)]
        if not kept or kept[0] != parts[0]:
            return None
        return value if kept == parts else ", ".join(kept)

    def _place_part(self, part: str, *, first: bool) -> bool:
        bare = re.sub(r"\([^)]*\)", "", part).strip()
        if self.has(bare):
            return True
        code = bare.casefold()
        if not first and code in _REGIONS and self.has(_REGIONS[code][0]):
            return True
        if not first and any(name == code and re.search(rf"\b{c.upper()}\b", self.raw)
                             for c, (name, _) in _REGIONS.items()):
            return True
        country = recognize_country_name(bare)
        return country is not None and self.names_country(country)

    def names_country(self, country: str) -> bool:
        """The text names it, or writes a 'City, XX' of one of its provinces or states."""
        words = self.raw.replace("\n", " | ").split()
        phrases = (" ".join(words[i : i + n]).strip(" .,|()") for n in (1, 2, 3) for i in range(len(words)))
        return any(recognize_country_name(p) == country for p in phrases) or any(
            _REGIONS.get(code.casefold(), ("", ""))[1] == country
            for code in re.findall(r",[ \t]*([A-Z]{2})\b", self.raw)
        )

    def degree(self, value: str) -> bool:
        return self.has(value) or any(
            re.search(level, value, re.I) and re.search(level, self.raw, re.I) for level in _DEGREES
        )


@dataclass(frozen=True, slots=True)
class _Line:
    text: str
    bullet: bool
    heading: bool

    @property
    def prose(self) -> bool:
        return self.bullet or len(self.text) > 120 or self.text.endswith(".")


def _lines(source: str) -> list[_Line]:
    out = []
    for raw in source.splitlines():
        text = strip_control_glyphs(raw).replace("**", "").strip().lstrip("#").strip()
        if text:
            out.append(_Line(text, bool(_BULLET.match(raw)), resume_heading(text) is not None))
    return out


def _mentions(lines: list[_Line], key: str) -> list[int]:
    """Lines that name ``key``, one of them wrapped onto the next if need be; headers before bullets."""
    single = [i for i, x in enumerate(lines) if not x.heading and _Text([x.text]).has(key)]
    if not single:
        pairs = enumerate(zip(lines, lines[1:], strict=False))
        single = [i for i, (a, b) in pairs if not (a.heading or b.heading) and _Text([a.text, b.text]).has(key)]
    return [i for i in single if not lines[i].bullet] or single


def _title_pairs(lines: list[_Line], first: list[int], second: list[int], others: set[int]) -> set[tuple[int, int]]:
    """(title line, employer line) side by side, else the employer above with no heading or other entry between."""
    if near := {(s, p) for s in second for p in first if abs(s - p) <= 2}:
        return near
    grouped = set()
    for start in second:
        above = [p for p in first if p < start and not any(x.heading for x in lines[p:start])]
        if above and not others & set(range(above[-1] + 1, start + 1)):
            grouped.add((start, above[-1]))
    return grouped


def _anchors(
    lines: list[_Line], primary: str, secondary: str, others: set[int], longer: list[str]
) -> tuple[set[int], set[int]]:
    """(where the entry starts, the employer line above it when several titles share one)."""
    first = _mentions(lines, primary) if primary else []
    second = _mentions(lines, secondary) if secondary else []
    # "Developer" is not headed by the "Senior Developer" line another entry has.
    second = [i for i in second if not any(_Text([lines[i].text]).has(title) for title in longer)] or second
    if both := set(first) & set(second):
        return both, set()
    if pairs := _title_pairs(lines, first, second, others):
        return {s for s, _ in pairs}, {p for _, p in pairs}
    return set(first or second), set()


def _block(lines: list[_Line], start: int, others: set[int]) -> tuple[list[int], list[int]]:
    """(header lines, all lines) of the entry that starts at ``start``."""
    above: list[int] = []
    index = start - 1
    while index >= 0 and not (lines[index].heading or lines[index].prose or index in others):
        above.append(index)
        index -= 1
    if index >= 0 and index in others:  # those lines belong to the entry above
        above = []
    header, body = [*above[:2], start], [*above[:2], start]
    in_header = True
    for index in range(start + 1, len(lines)):
        if lines[index].heading or index in others:
            break
        in_header = in_header and not lines[index].prose and index - start <= 3
        body.append(index)
        if in_header:
            header.append(index)
    return header, body


def rows_of(data: Mapping[str, object], field: str) -> list[dict[str, object]]:
    value = data.get(field)
    items = cast(list[object], value) if isinstance(value, list) else []
    return [cast(dict[str, object], item) for item in items if isinstance(item, dict)]


def _keep(row: dict[str, object], field: str, found: _Text, check: str = "has") -> None:
    """Empty ``row[field]``, or drop its items, when ``found`` does not support it."""
    value, test = row.get(field), getattr(found, check)
    if isinstance(value, str) and value.strip():
        result = test(value)
        row[field] = result if isinstance(result, str) else value if result else None
    elif isinstance(value, list):
        row[field] = [v for v in cast(list[object], value) if isinstance(v, str) and test(v)]


_IDENTITY = {
    "experience": ("company", "title"), "projects": ("name", ""),
    "education": ("institution", "program"), "credentials": ("name", ""),
}  # fmt: skip


def _ground_entry(row: dict[str, object], head: _Text, body: _Text, names: SkillNames) -> None:
    title = str(row.get("title") or "")
    for name in ("company", "title", "name", "institution"):
        _keep(row, name, body)
    for name in ("start_date", "end_date", "date"):
        _keep(row, name, body, "date")
    _keep(row, "location", head, "place")
    kind = row.get("employment_type")
    if isinstance(kind, str):  # prose is moved to the highlights later, so it may come from anywhere in the entry
        found = body if len(kind) > 40 else _Text([head.raw, title])
        _keep(row, "employment_type", found)
    _keep(row, "program", body)
    _keep(row, "credential", body, "degree")
    _keep(row, "issuer", body)
    _keep(row, "description", body, "mostly")
    _keep(row, "highlights", body, "mostly")
    _keep(row, "coursework", body, "mostly")
    if row.get("end_date_status") == "expected" and not _EXPECTED.search(body.raw):
        row["end_date_status"] = None
    skills = row.get("skills")
    if isinstance(skills, list):
        row["skills"] = [s for s in cast(list[object], skills) if isinstance(s, str) and body.skill(s, names)]


def _section(lines: list[_Line], index: int) -> str | None:
    for line in reversed(lines[:index]):
        if heading := resume_heading(line.text):
            return HEADING_KEYS.get(heading["label"].lower())
    return None


def _as_project(data: dict[str, object], role: dict[str, object]) -> None:
    """A leadership or community entry is never a job: it would count towards years of experience."""
    data["experience"] = [row for row in rows_of(data, "experience") if row is not role]
    title, projects = str(role.get("title") or ""), rows_of(data, "projects")
    if not any(_Text([str(row.get("name") or "")]).has(title) for row in projects):
        dates = " – ".join(str(role[k]) for k in ("start_date", "end_date") if role.get(k))
        about = " · ".join(str(part) for part in (role.get("company"), role.get("location"), dates) if part)
        data["projects"] = [*projects, {
            "name": title, "description": about, "highlights": role.get("highlights"), "skills": role.get("skills"),
        }]  # fmt: skip


def _locate(lines: list[_Line], entries: list[tuple[str, dict[str, object]]]) -> list[tuple[set[int], set[int]]]:
    keys = [
        tuple(str(row.get(name) or "").split(" — ")[0] if name else "" for name in _IDENTITY[field])
        for field, row in entries
    ]
    primaries = [set(_mentions(lines, key[0])) if key[0] else set[int]() for key in keys]
    anchors = []
    for key in keys:
        others = set().union(*(p for k, p in zip(keys, primaries, strict=True) if k != key))
        longer = [k[1] for k in keys if k[0] == key[0] and set(_words(k[1])) > set(_words(key[1]))] if key[1] else []
        anchors.append(_anchors(lines, key[0], key[1], others, longer))
    return anchors


def _stretch(lines: list[_Line], starts: set[int], employers: set[int], others: set[int]) -> tuple[_Text, _Text]:
    head: set[int] = set()
    body: set[int] = set()
    for start in starts:
        top, whole = _block(lines, start, others)
        head.update(top)
        body.update(whole)
    for above in employers:
        below = above + 1
        alone = below >= len(lines) or lines[below].prose or below in others
        shared = [above] if alone else [above, below]
        head.update(shared)
        body.update(shared)
    return _Text(lines[i].text for i in sorted(head)), _Text(lines[i].text for i in sorted(body))


def _ground_lists(data: dict[str, object], lines: list[_Line], everything: _Text, names: SkillNames) -> None:
    """The values that belong to no entry: any line of the résumé may support them."""
    if "skills" in data:
        data["skills"] = [r for r in rows_of(data, "skills") if everything.skill(str(r.get("name") or ""), names)]
    for row in rows_of(data, "skills"):
        _keep(row, "source_category", everything)
    for row in rows_of(data, "languages"):
        _keep(row, "name", everything)
        said = _Text(x.text for x in lines if _Text([x.text]).has(str(row.get("name") or "")))
        _keep(row, "proficiency", said)
    _keep(data, "interests", everything, "mostly")
    _keep(data, "professional_summary", everything, "mostly")
    country = data.get("location_country")
    if isinstance(country, str) and not everything.names_country(recognize_country_name(country) or country):
        data["location_country"] = None


def ground(data: dict[str, object], source_text: str, names: SkillNames) -> None:
    """Empty every value in ``data`` the résumé does not support."""
    lines = _lines(source_text)
    entries = [(field, row) for field in _IDENTITY for row in rows_of(data, field)]
    anchors = _locate(lines, entries)
    for (field, row), (starts, employers) in zip(entries, anchors, strict=True):
        others = set().union(*(s | e for s, e in anchors)) - (starts | employers)
        head, body = _stretch(lines, starts, employers, others)
        _ground_entry(row, head, body, names)
        if field == "experience" and starts and _section(lines, min(starts)) == "leadership":
            _as_project(data, row)
    _ground_lists(data, lines, _Text([source_text]), names)
