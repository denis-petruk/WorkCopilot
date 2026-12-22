"""Which résumé lines may be sent, decided by code before any model call. The default is to withhold.

A line is sent only when it is work content (a work heading or a line under one, a bullet, a dated line, a sentence,
or a line naming a role or a school) and holds nothing that looks personal. The owner checks the result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from job_automation.candidate.domain.privacy import HEADING_KEYS, resume_heading
from job_automation.shared.egress import EMAIL, PHONE, phone_spans

_CONTACT_SECTIONS = frozenset({
    "contact", "contact information", "contact & profile", "links", "personal details", "personal information",
    "kontakt", "kontaktdaten", "persönliche daten", "coordonnées", "контакты", "контактная информация",
    "личные данные", "байланыс",
})  # fmt: skip
_OTHER_LANGUAGE_SECTIONS = frozenset({
    "expérience", "expériences", "expérience professionnelle", "expériences professionnelles", "formation",
    "compétences", "projets", "langues", "profil", "berufserfahrung", "ausbildung", "kenntnisse", "fähigkeiten",
    "projekte", "sprachen", "опыт", "опыт работы", "образование", "навыки", "ключевые навыки", "о себе", "проекты",
    "языки", "сертификаты", "жұмыс тәжірибесі", "тәжірибе", "білім", "білімі", "дағдылар", "тілдер",
})  # fmt: skip
_OPENERS = frozenset({"summary", "professional summary", "profile", "about me", "objective"})
_PLACE = (
    r"street|st\.|road|rd\.|avenue|ave|boulevard|blvd|lane|quay|drive|close|court|crescent|terrace|square|gardens|"
    r"mews|grove|walk|highway|rue|via|viale|calle|avenida|rua|nagar|marg|ulitsa|prospekt|house|flat|block|"
    r"улица|ул|проспект|пр-т|пр|мкр|микрорайон|переулок|шоссе|дом|квартира|көшесі|даңғылы"
)
_SUFFIXED = r"\w*(?:straße|strasse|gasse|weg|platz)"
_WORD = r"[^\W\d_][\w'’.-]*"
_STREET = re.compile(
    rf"\b\d{{1,5}}[A-Za-z]?(?:[-/]\d+)?,?\s+(?:{_WORD}\s+){{0,4}}?(?:{_PLACE}|{_SUFFIXED})(?![\w-])"
    rf"|(?<!\w)(?:{_PLACE}|{_SUFFIXED})(?![\w-])\.?,?\s+(?:{_WORD},?\s+){{0,3}}?(?:д\.?\s*|№\s*)?\d{{1,5}}\b",
    re.IGNORECASE,
)
_PLACE_WORD = re.compile(rf"(?<!\w)(?:{_PLACE}|{_SUFFIXED})(?![\w-])", re.IGNORECASE)
_NOT_IN_A_STREET = re.compile(r"\b(?:years?|months?|of|the|for|in|to|an?|and|with)\b", re.IGNORECASE)
_UNIT = re.compile(
    r"(?<!\w)(?:apt|apartment|unit|suite|flat|кв|квартира|офис|пәтер)\.?\s*#?\s*\d+[A-Za-z]?\b|"
    r"\bP\.?\s?O\.?\s*Box\s+\d+",
    re.IGNORECASE,
)
_POSTAL = re.compile(
    r"\b[A-Z]\d[A-Z][ -]?\d[A-Z]\d\b|\b[A-Z]{1,2}\d[A-Z\d]?\s*(?!\d[GTMK]B\b)\d[A-Z]{2}\b|"
    r"(?<=\b[A-Z]{2} )\d{5}(?:-\d{4})?\b|\b\d{5}-\d{3}\b|\b(?!19|20)\d{4}\s?[A-Z]{2}(?=\s+[A-Z][a-z])"
)
# Weaker signs, trusted only on a short part of a line that is not a bullet or a sentence.
_POSTAL_WEAK = re.compile(
    r"(?<![\d.,$€£#-])\d{5,6}(?![\d%+])(?!\s*[a-zа-я])|(?<![\w.-])(?!19|20)\d{4}(?=\s+[A-ZÀ-Þ][a-zà-ÿ]+\s*$)"
)
_STANDARD = re.compile(r"\b(?:ISO|IEC|RFC|DIN|ГОСТ)(?:[ /-]{1,2}IEC)?[ -]?\d+")
_NUMBER_FIRST = re.compile(r"^\W*\d{1,5}[A-Za-z]?(?:[-/]\d+)?,?\s+(?!(?i:years?)\b)[A-ZÀ-ÞА-ЯЁ][^\d]{2,40}$")
_SEGMENTS = re.compile(r"[|·•;]")
_HANDLE = re.compile(r"(?<![\w.@/])@(?=[\w.]*[A-Za-z])([A-Za-z0-9_.]{3,})(?![\w/])")
_APP = r"(?:telegram|whats\s?app|wechat|weixin|skype|signal|discord|viber|телеграм|ватсап|вотсап)"
_MESSAGING = re.compile(
    rf"\b{_APP}\b(?:\s+id)?\s*[:=]\s*@?([\w.+#-]{{3,}})|^\W*{_APP}\s+(?=\S*[\d_.@])@?([\w.+#-]{{3,}})\s*$",
    re.IGNORECASE,
)
_SOCIAL = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:www\.)?(?:(?:t\.me|wa\.me|telegram\.me|m\.me|vk\.com|fb\.com|facebook\.com|"
    r"instagram\.com|twitter\.com|x\.com|linkedin\.com|discord\.gg|discord\.com)(?![\w-])(?:/[^\s|·,;]*)?|"
    r"(?:github|gitlab)\.com/[\w.-]+/?(?![\w./-]))|\b(?:skype:|tg://)\S+",
    re.IGNORECASE,
)
_LABEL = re.compile(
    r"^\W*(?:address|адрес|мекенжай|мекен-жай|adresse|anschrift|phone|tel|tél|telefon|телефон|mobile|handy|"
    r"portable|e-?mail|nationality|nationalité|staatsangehörigkeit|гражданство|marital status|familienstand|"
    r"семейное положение|linkedin|github|website)\b\.?\s*[:\-–]|"
    r"\b(?:date of birth|dob|geburtsdatum|date de naissance|дата рождения|туған күні)\b|"
    r"^\W*(?:born|né\(?e?\)? le|geboren)\b",
    re.IGNORECASE,
)
_BULLET = re.compile(r"^\s*[•▪◦‣*\-–\x7f]\s+")
_MONTH = (
    r"(?:jan|feb|mar|apr|may|mai|jun|jui|jul|aug|aoû|sep|oct|okt|nov|dec|dez|déc|fév|avr|mär|"
    r"янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек|қаң|ақп|нау|сәу|мам|мау|шіл|там|қыр|қаз|қар|жел)"
)
_DATES = re.compile(
    r"\b(?:19|20)\d\d\s*(?:[-–—]|to|bis|à)\s*(?:(?:19|20)\d\d|present|current|now|heute|présent|aujourd|"
    r"настоящее|н\.?\s?в|қазір)|\b\d{1,2}[./](?:19|20)\d\d\s*[-–—]|\b(?:19|20)\d\d-(?:0[1-9]|1[0-2])\b|"
    rf"\b{_MONTH}[^\W\d_]*\.?\s+(?:19|20)\d\d\b",
    re.IGNORECASE,
)
_ROLE = re.compile(
    r"\b(?:developer|engineer|manager|analyst|designer|consultant|intern|director|architect|scientist|technician|"
    r"specialist|assistant|teacher|lecturer|officer|coordinator|administrator|lead|researcher|accountant|nurse|"
    r"university|college|school|institute|academy|bachelor|master|diploma|degree|certificate|certified|"
    r"développeu\w+|ingénieur\w*|université|école|licence|entwickler\w*|ingenieur\w*|universität|hochschule|"
    r"werkstudent\w*|praktik\w+|разработчик\w*|инженер\w*|аналитик\w*|менеджер\w*|университет\w*|институт\w*|"
    r"бакалавр\w*|магистр\w*|әзірлеуші\w*)\b",
    re.IGNORECASE,
)
_PAGE = re.compile(
    r"\b(?:page|seite|стр\.?|бет)\s*\d+|^\W*\d+\s*(?:/|of|sur|von|из)\s*\d+\W*$", re.IGNORECASE
)


@dataclass(frozen=True, slots=True, repr=False)
class Lines:
    kept: tuple[str, ...]  # may go to a model, after scrubbing and masking
    withheld: tuple[str, ...]  # read by code only


@dataclass(frozen=True, slots=True, repr=False)
class Private:
    """The identifying values found in withheld lines."""

    phones: tuple[str, ...]
    emails: tuple[str, ...]
    streets: tuple[str, ...]
    postal_codes: tuple[str, ...]
    links: tuple[str, ...]
    handles: tuple[str, ...]


def _prose(line: str) -> bool:
    return len(line.split()) >= 8 and line.rstrip().endswith(".")


def _street(line: str) -> bool:
    careful = bool(_BULLET.match(line)) or _prose(line)  # work text: "4 block volumes" is no address
    return any(
        not _NOT_IN_A_STREET.search(found[0])
        and (not careful or any(word[:1].isupper() for word in _PLACE_WORD.findall(found[0])))
        for found in _STREET.finditer(line)
    )


def _weak_postal(line: str) -> str | None:
    if bullet := _BULLET.match(line):
        line = line[bullet.end() :]
        if len(line.split()) > 4:  # a longer bullet is work text
            return None
    if _prose(line):
        return None
    for part in _SEGMENTS.split(_STANDARD.sub("", line)):
        if len(part.split()) <= 8 and (found := _POSTAL_WEAK.search(part.rstrip())):
            return found[0]
    return None


def _personal(line: str) -> bool:
    if (
        EMAIL.search(line) or PHONE.search(line) or phone_spans(line) or _street(line) or _UNIT.search(line)
        or _POSTAL.search(line) or _HANDLE.search(line) or _MESSAGING.search(line) or _SOCIAL.search(line)
        or _LABEL.search(line) or _weak_postal(line)
    ):  # fmt: skip
        return True
    if _BULLET.match(line) or _prose(line):
        return False
    return any(_NUMBER_FIRST.match(part.strip()) for part in _SEGMENTS.split(line))


def _evidence(line: str) -> bool:
    """Work content on its own: a bullet, dates, a sentence, or a line naming a role or a school."""
    if _BULLET.match(line) or _DATES.search(line) or _prose(line):
        return True
    return len(line.split()) <= 12 and bool(_ROLE.search(line)) and not _PLACE_WORD.search(line)


def _boundary(line: str) -> tuple[bool, bool]:
    """(starts a work section, starts a contact section)."""
    plain = " ".join(line.strip().strip(":#*_").lower().split())
    if plain in _CONTACT_SECTIONS:
        return False, True
    if plain in _OTHER_LANGUAGE_SECTIONS:
        return True, False
    if not (heading := resume_heading(line)):
        return False, False
    label = " ".join(heading["label"].lower().split())
    if label in _CONTACT_SECTIONS:
        return False, True
    section = HEADING_KEYS.get(label) not in (None, "languages")
    return label in _OPENERS or section or not heading["inline"].strip(), False


def classify(text: str, *, name: tuple[str, ...] = ()) -> Lines:
    lines = text.splitlines()
    marks = [_boundary(line) for line in lines]
    words = {w.casefold() for n in name for w in n.split("-") if len(w) > 1}
    given, family = (name[0].casefold(), name[-1].casefold()) if len(name) > 1 else ("", "")

    private: list[bool] = []
    work: list[bool] = []  # work content on its own evidence
    sendable: list[bool] = []
    in_section = contact = continues = False
    for line, (starts_work, starts_contact) in zip(lines, marks, strict=True):
        contact = starts_contact or (contact and not starts_work)
        in_section = (in_section or starts_work) and not contact
        found = re.findall(r"[^\W\d_]+", line.casefold())
        folded = line.casefold()
        personal = bool(line.strip()) and (
            contact or _personal(line)
            or bool(found and set(found) <= words)  # the name alone
            or bool(family) and given in folded and family in folded and not _BULLET.match(line) and not _prose(line)
        )
        wrapped = continues and line.lstrip()[:1].islower()
        evidence = not personal and (_evidence(line) or wrapped)
        page = bool(_PAGE.search(line)) and not evidence
        private.append(personal or page)
        work.append(evidence or starts_work)
        sendable.append(starts_work or evidence or in_section)
        if line.strip():
            continues = evidence and not line.rstrip().endswith((".", "!", "?"))

    # A short unclear line touching a personal line belongs to the same block ("Rosewood House").
    for start in [i for i, is_private in enumerate(private) if is_private]:
        for step in (-1, 1):
            for i in range(start + step, start + 4 * step, step):
                if not (0 <= i < len(lines)) or not lines[i].strip() or work[i] or len(lines[i].split()) > 6:
                    break
                sendable[i] = False

    kept: list[str] = []
    withheld: list[str] = []
    for line, is_private, may_go in zip(lines, private, sendable, strict=True):
        (kept if not line.strip() or (may_go and not is_private) else withheld).append(line)
    return Lines(tuple(kept), tuple(withheld))


def private_values(lines: tuple[str, ...]) -> Private:
    """What code reads from withheld lines, for the profile and for masking."""
    phones: list[str] = []
    emails: list[str] = []
    streets: list[str] = []
    codes: list[str] = []
    links: list[str] = []
    handles: list[str] = []
    for line in lines:
        phones += [line[start:end] for start, end in phone_spans(line)]
        emails += EMAIL.findall(line)
        links += [found[0].rstrip(".,)") for found in _SOCIAL.finditer(line)]
        handles += _HANDLE.findall(line)
        handles += [
            group for found in _MESSAGING.finditer(line) for group in found.groups()
            if group and any(c.isalpha() for c in group)
        ]
        for part in _SEGMENTS.split(line):
            part = _HANDLE.sub("", EMAIL.sub("", part)).strip(" \t#*_,")
            if _street(part):
                streets.append(part)
            if found_code := _POSTAL.search(part):
                codes.append(found_code[0])
            elif weak := _weak_postal(part):
                codes.append(weak)
    return Private(*(tuple(dict.fromkeys(v)) for v in (phones, emails, streets, codes, links, handles)))


__all__ = ["Lines", "Private", "classify", "private_values"]
