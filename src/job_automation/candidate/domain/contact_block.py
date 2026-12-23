"""Which résumé lines may be sent, decided by code before any model call. The default is to withhold.

A line is sent only when it is work content (a work heading or a line under one, a bullet, a dated line, a sentence,
or a line naming a role or a school) and holds nothing that looks personal. The owner checks the result, may hold
back more, and may release a withheld line, but never a contact, an identifier or a name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from job_automation.candidate.domain.privacy import HEADING_KEYS, redact_hard_pii, resume_heading
from job_automation.shared.egress import EMAIL, GOVERNMENT_ID, PHONE, Identifiers, blank_references, mask, phone_spans


def _names(*lists: str) -> frozenset[str]:
    return frozenset(item for text in lists for item in text.split("|"))


# What follows a contact heading is withheld until a work heading, or until a line that is clearly a job.
_CONTACT_SECTIONS = _names(
    "contact|contact information|contact & profile|links|kontakt|kontaktdaten|coordonnées|contacto|contato|"
    "контакты|контактная информация|байланыс"
)
# What follows these is withheld until a work heading.
_PRIVATE_SECTIONS = _names(
    "references|referees|personal details|personal information|personal data|declaration|family",
    "références|informations personnelles|état civil|referenzen|persönliche daten|persönliche angaben|erklärung",
    "familie|referencias|datos personales|información personal|declaración|familia|referências|dados pessoais",
    "informações pessoais|declaração|família|рекомендации|личные данные|личная информация|семья",
)
# What follows these is sent only when a line is work content on its own.
_OPEN_SECTIONS = _names(
    "interests|hobbies|hobbies and interests|interests and hobbies|hobbies & interests|additional information|other",
    "miscellaneous|centres d'intérêt|loisirs|informations complémentaires|divers|interessen|hobbys|sonstiges",
    "intereses|aficiones|información adicional|interesses|informações adicionais|интересы|хобби|увлечения",
    "дополнительная информация",
)
_OTHER_LANGUAGE_SECTIONS = _names(
    "expérience|expériences|expérience professionnelle|expériences professionnelles|formation|formations",
    "compétences|compétences techniques|projets|langues|profil|certifications|berufserfahrung|berufliche erfahrung",
    "ausbildung|bildung|kenntnisse|fachkenntnisse|fähigkeiten|projekte|sprachen|zertifikate|experiencia",
    "experiencia laboral|experiencia profesional|educación|formación|habilidades|competencias|idiomas|proyectos",
    "perfil|resumen|certificaciones|cursos|experiência|experiência profissional|formação|formação acadêmica",
    "educação|competências|projetos|resumo|certificações|опыт|опыт работы|образование|навыки|ключевые навыки",
    "о себе|проекты|языки|сертификаты|жұмыс тәжірибесі|тәжірибе|білім|білімі|дағдылар|тілдер",
)
_OPENERS = frozenset({"summary", "professional summary", "profile", "about me", "objective"})
_SUBHEADING = re.compile(r"\b(?:technolog|stack|tools|responsib|achievement|project|skill|highlight|dutie)", re.I)
_PLACE = (
    r"street|st\.|road|rd\.|avenue|ave|boulevard|blvd|lane|quay|drive|close|court|crescent|terrace|square|gardens|"
    r"mews|grove|walk|highway|rue|via|viale|calle|avenida|rua|nagar|marg|ulitsa|prospekt|house|flat|block|"
    r"улица|ул|проспект|пр-т|пр|мкр|микрорайон|переулок|шоссе|дом|квартира|көшесі|даңғылы"
)
_SUFFIXED = r"\w*(?:straße|strasse|gasse|weg|platz)"
# Ordinary words too, so they are a street only when written with a capital.
_SOFT_PLACE = r"way|parkway|place|parade|wharf|esplanade|embankment|promenade|chemin|paseo|alameda|travessa|praça"
_WORD = r"[^\W\d_][\w'’.-]*"
_STREET = re.compile(
    rf"\b\d{{1,5}}[A-Za-z]?(?:[-/]\d+)?,?\s+(?:{_WORD}\s+){{0,4}}?(?:{_PLACE}|{_SOFT_PLACE}|{_SUFFIXED})(?![\w-])"
    rf"|(?<!\w)(?:{_PLACE}|{_SOFT_PLACE}|{_SUFFIXED})(?![\w-])\.?,?\s+(?:{_WORD},?\s+){{0,3}}?(?:д\.?\s*|№\s*)?\d{{1,5}}\b",
    re.IGNORECASE,
)
_PLACE_WORD = re.compile(rf"(?<!\w)(?:{_PLACE}|{_SOFT_PLACE}|{_SUFFIXED})(?![\w-])", re.IGNORECASE)
_NOT_IN_A_STREET = re.compile(r"\b(?:years?|months?|of|the|for|in|to|an?|and|with)\b", re.IGNORECASE)
_LIVES = re.compile(r"\b(?:live|living|reside|residing|address|based at)\b", re.IGNORECASE)
_UNIT = re.compile(
    r"(?<!\w)(?:apt|apartment|unit|suite|flat|кв|квартира|офис|пәтер)\.?\s*#?\s*\d+[A-Za-z]?\b|"
    r"\bP\.?\s?O\.?\s*Box\s+\d+",
    re.IGNORECASE,
)
_POSTAL = re.compile(
    r"\b[A-Z]\d[A-Z][ -]?\d[A-Z]\d\b|\b[A-Z]{1,2}\d[A-Z\d]?\s*(?!\d[GTMK]B\b)\d[A-Z]{2}\b|"
    r"(?<=\b[A-Z]{2} )\d{5}(?:-\d{4})?\b|\b\d{5}-\d{3}\b|\b(?!19|20)\d{4}\s?[A-Z]{2}(?=\s+[A-Z][a-z])"
    r"|(?<![\w.-])\d{2}-\d{3}(?![\w.-])|"
    r"\b(?:[AC-FHKNPRTV-Y]\d{2}|D6W) ?(?=[0-9AC-FHKNPRTV-Y]{0,3}\d)[0-9AC-FHKNPRTV-Y]{4}\b"
)
# Weaker signs, trusted only on a short part of a line that is not a bullet or a sentence.
_POSTAL_WEAK = re.compile(
    r"(?<![\d.,$€£#-])\d{5,6}(?![\d%+])(?!\s*[a-zа-я])|(?<![\w.-])(?!19|20)\d{4}(?=\s+[A-ZÀ-Þ][a-zà-ÿ]+\s*$)"
)
_STANDARD = re.compile(r"\b(?:ISO|IEC|RFC|DIN|ГОСТ)(?:[ /-]{1,2}IEC)?[ -]?\d+")
_SEGMENTS = re.compile(r"[|·•;]")
_CELLS = re.compile(r"(?<=\S)(?:\s{4,}|\t)\s*(?=\S)")  # two columns that share a line
_HANDLE = re.compile(r"(?<![\w.@/])@(?=[\w.]*[A-Za-z])([A-Za-z0-9_.]{3,})(?![\w/])")
_APP = (
    r"(?:telegram|whats\s?app|wechat|weixin|skype|signal|discord|viber|instagram|insta|ig|twitter|facebook|fb|"
    r"snapchat|tiktok|mastodon|reddit|github|gitlab|linkedin|website|portfolio|телеграм|ватсап|вотсап)"
)
_ACCOUNT = re.compile(
    rf"(?<![\w.]){_APP}\b(?:\s+(?:id|handle))?\s*(?:[:=]|\s[-–]\s)\s*@?([^\s,|·;]{{3,}})\s*(?=$|[|·;])|"
    rf"^\W*{_APP}\s+(?=\S*[\d_.@])@?([^\s,|·;]{{3,}})\s*$",
    re.IGNORECASE,
)
_SOCIAL = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:www\.)?(?:(?:t\.me|wa\.me|telegram\.me|m\.me|vk\.com|fb\.com|facebook\.com|"
    r"instagram\.com|twitter\.com|x\.com|linkedin\.com|discord\.gg|discord\.com)(?![\w-])(?:/[^\s|·,;]*)?|"
    r"(?:github|gitlab)\.com/[\w.-]+/?(?![\w./-]))|\b(?:skype:|tg://)\S+",
    re.IGNORECASE,
)
_SPELLED_EMAIL = re.compile(
    r"\b[\w.+-]+(?:\s+dot\s+[\w-]+)*\s*(?:[\[({<]\s*(?:at|arroba|собака)\s*[\])}>]\s*[\w-]+(?:\.[\w-]+)+|"
    r"\s+at\s+[\w-]+(?:\s*[\[(]?\s*\bdot\b\s*[\])]?\s*[a-z]{2,})+)",
    re.IGNORECASE,
)
_LABEL = re.compile(
    r"^\W*(?:address|адрес|мекенжай|мекен-жай|adresse|anschrift|dirección|endereço)\b\s*[:\-–]|"
    r"^\W*(?:phone|tel|tél|telefon|teléfono|telefone|телефон|mobile|cell|handy|portable|móvil|celular)\b\.?"
    r"\s*[:\-–]\s*[+(]?\d|^\W*(?:city|province|country|postal code|zip(?: code)?)\s*:",
    re.IGNORECASE,
)
# Personal attributes, in English, French, German, Spanish, Portuguese and Russian.
_ATTRIBUTE = re.compile(
    r"\b(?:born|birth\w*|dob|age\s*:|years old|married|marital|divorced|widow\w*|spouse|wife|husband|children|kids|"
    r"daughters?|family status|religio\w+|christian|muslim|hindu\w*|jewish|catholic|protestant|buddhis\w+|sikh|"
    r"disabilit\w+|disabled|pregnan\w+|maternity|paternity|medical (?:condition|history)|health (?:condition|status)|"
    r"blood (?:type|group)|(?:trade|labou?r) union|union member\w*|member of [^,]{0,30}union|citizen\w*|nationality|"
    r"passport|visa (?:status|type|sponsorship)|work (?:visa|permit)|permanent residen\w+|salary\s*:|"
    r"(?:expected|current|desired) salary|salary (?:expectations?|requirements?|[^,]{0,15}\d)|"
    r"(?:expected|current) (?:ctc|compensation)|"
    r"né\(?e?\)? (?:le|à|en)|naissance|marié\w*|célibataire|divorcé\w*|enfants?|handicap\w*|syndicat\w*|nationalité|"
    r"salaire|rémunération|état de santé|situation familiale|"
    r"geboren|geburts\w*|ledig|verheiratet|geschieden|kinder|konfession|behinder\w+|gewerkschaft\w*|"
    r"staatsangehörigkeit|gehalts?\w*|gesundheitszustand|familienstand|"
    r"nacimiento|nacid[oa]|casad[oa]|solter[oa]|divorciad[oa]|hijos?|religión|discapacidad|sindica\w+|nacionalidad|"
    r"salario|sueldo|estado civil|estado de salud|"
    r"nascimento|nascid[oa]|solteir[oa]|filhos?|religião|deficiência|nacionalidade|salário|estado de saúde|"
    r"рожд[её]\w*|женат|замужем|холост\w*|разведен\w*|дети|детей|религи\w+|инвалид\w*|профсоюз\w*|гражданств\w*|"
    r"зарплат\w*|оклад|здоровь\w*|семейное положение)\b",
    re.IGNORECASE,
)
_REFEREE = re.compile(
    r"\b(?i:referees?|references? available)\b|\b(?i:reference)\s*:|"
    r"\b(?:Mr|Mrs|Ms|Mme|Dr|Prof|Herr|Frau|Sra|Dra)\.?\s+[A-ZÀ-Þ][\w'’-]+\s+[A-ZÀ-Þ][\w'’-]+"
)
_HOUSE = re.compile(
    r"\b(?:cottage|house|manor|lodge|villa|farm|rectory|vicarage|mill|barn|cabin|residence|mansions?|court|haus|"
    r"résidence|layout|nagar|colony|enclave|дача)\b(?=\s*(?:,|$)|\s+(?-i:[A-ZÀ-Þ]))",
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
    released: tuple[str, ...]  # withheld by code, sent because the owner said so
    releasable: tuple[str, ...]  # of the withheld ones, those the owner may let go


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
    bullet = _BULLET.match(line)
    start = bullet.end() if bullet else 0
    work_text = bool(bullet) or _prose(line)
    for found in _STREET.finditer(line):
        words = _PLACE_WORD.findall(found[0])
        if _NOT_IN_A_STREET.search(found[0]) or (
            words and all(w.islower() and re.fullmatch(_SOFT_PLACE, w) for w in words)
        ):
            continue
        inside = line[start : found.start()].strip(" \t#*_")  # text before it
        followed = re.match(r"\s+[a-zа-я]", line[found.end() :])  # "12 Wall Street trading feeds"
        if (work_text and inside and not _LIVES.search(line)) or (inside and followed):
            continue
        return True
    return False


def _weak_postal(line: str) -> str | None:
    if bullet := _BULLET.match(line):
        line = line[bullet.end() :]
        if len(line.split()) > 4:  # a longer bullet is work text
            return None
    if _prose(line):
        return None
    for part in _SEGMENTS.split(blank_references(_STANDARD.sub("", line))):
        if len(part.split()) <= 8 and (found := _POSTAL_WEAK.search(part.rstrip())):
            return found[0]
    return None


def _account_like(value: str) -> bool:
    """A handle, not a word: "zq_dev", "john.doe", "astone"; not "Actions" or "Processing"."""
    return not value[:1].isupper() or any(c.isdigit() or c in "._-#@" for c in value)


def _accounts(line: str) -> list[str]:
    """Social and messaging account names on the line, with or without "@"."""
    found = [v for m in _ACCOUNT.finditer(line) for v in m.groups() if v and _account_like(v)]
    for part in _SEGMENTS.split(line):
        for match in _HANDLE.finditer(part):
            alone = part.strip(" \t-*").rpartition(":")[2].strip() == match[0]
            if alone or any(c.isdigit() or c == "_" for c in match[1]):
                found.append(match[1])
    return found


def _identifies(line: str, words: frozenset[str]) -> bool:
    """A contact, an address, an account or an identity number."""
    signs = (EMAIL, _UNIT, _POSTAL, _SOCIAL, _SPELLED_EMAIL, _LABEL)
    return bool(
        any(sign.search(line) for sign in signs)
        or PHONE.search(blank_references(line)) or GOVERNMENT_ID.search(line)
        or phone_spans(line) or _street(line) or _accounts(line) or _weak_postal(line)
        or any(part in m[1].casefold() for m in _HANDLE.finditer(line) for part in words)
    )  # fmt: skip


def _personal(line: str, words: frozenset[str]) -> bool:
    if _identifies(line, words):
        return True
    short = len(line.split()) <= 6
    if _BULLET.match(line):
        return short and bool(_ATTRIBUTE.search(line))
    if _ATTRIBUTE.search(line):
        return True
    if _prose(line):
        return False
    if _REFEREE.search(line):
        return True
    return short and not _DATES.search(line) and not _ROLE.search(line) and bool(_HOUSE.search(line))


def _contact_sign(line: str) -> bool:
    """An address or a way to reach someone: the short lines around it belong to the same block."""
    return bool(
        EMAIL.search(line) or phone_spans(line) or _street(line) or _UNIT.search(line) or _POSTAL.search(line)
        or _SPELLED_EMAIL.search(line) or _weak_postal(line)
    )


def _evidence(line: str) -> bool:
    """Work content on its own: a bullet, dates, a sentence, or a line naming a role or a school."""
    if _BULLET.match(line) or _DATES.search(line) or _prose(line):
        return True
    return len(line.split()) <= 12 and bool(_ROLE.search(line)) and not _PLACE_WORD.search(line)


def _job_line(line: str) -> bool:
    """Clearly a job, so a contact sidebar has ended."""
    return bool(_DATES.search(line)) or _prose(line) or bool(_BULLET.match(line) and len(line.split()) >= 6)


def _unknown_heading(line: str) -> bool:
    """A title we do not know: all capitals, or a short line that ends with a colon."""
    text = line.strip(" \t#*_")
    if len(text.split()) > 5 or any(c.isdigit() or c in ",|()" for c in text):
        return False
    if _evidence(text) or _SUBHEADING.search(text):
        return False
    letters = [c for c in text if c.isalpha()]
    shouted = len(text.split()) >= 2 and len(letters) >= 6 and all(c.isupper() for c in letters)
    return shouted or text.endswith(":")


def _section(line: str) -> str | None:
    """The kind of section this line opens: "work", "contact", "private", "open" or None."""
    heading = resume_heading(line)
    label = " ".join((heading["label"] if heading else line.strip().strip(":#*_ ")).lower().split())
    for kind, names in (("contact", _CONTACT_SECTIONS), ("private", _PRIVATE_SECTIONS), ("open", _OPEN_SECTIONS)):
        if label in names:
            return kind
    if label in _OTHER_LANGUAGE_SECTIONS:
        return "work"
    if heading:
        section = HEADING_KEYS.get(label) not in (None, "languages")
        return "work" if label in _OPENERS or section or not heading["inline"].strip() else None
    return "open" if _unknown_heading(line) else None


@dataclass(frozen=True, slots=True)
class _Name:
    words: frozenset[str]
    parts: frozenset[str]  # long enough to look for inside a handle
    given: str
    family: str

    @classmethod
    def of(cls, name: tuple[str, ...]) -> _Name:
        words = frozenset(w.casefold() for n in name for w in n.split("-") if len(w) > 1)
        given, family = (name[0].casefold(), name[-1].casefold()) if len(name) > 1 else ("", "")
        return cls(words, frozenset(w for w in words if len(w) > 2), given, family)

    def alone(self, line: str) -> bool:
        found = re.findall(r"[^\W\d_]+", line.casefold())
        return bool(found) and set(found) <= self.words

    def in_full(self, line: str) -> bool:
        folded = line.casefold()
        return bool(self.family) and self.given in folded and self.family in folded


def _never_sent(line: str, name: _Name, section: str | None) -> bool:
    """The owner cannot release this line: it holds a contact, an identifier or somebody's name."""
    return (
        section in ("contact", "private") or _identifies(line, name.parts) or bool(_REFEREE.search(line))
        or redact_hard_pii(line)[0].strip() != line.strip()
        or mask(line, Identifiers(names=tuple(name.words)))[0] != line
    )  # fmt: skip


def _about_the_owner(line: str, name: _Name) -> bool:
    if not line.strip():
        return False
    signed = name.in_full(line) and not _BULLET.match(line) and not _prose(line)
    return _personal(line, name.parts) or name.alone(line) or signed


@dataclass(frozen=True, slots=True)
class _Verdict:
    private: bool
    seed: bool  # the short lines around it belong to the same block
    evidence: bool  # work content on its own
    work: bool  # evidence, or a work heading
    sendable: bool
    fixed: bool  # not even the owner can release it


def _judge(
    line: str, name: _Name, *, personal: bool, section: str | None, opened: str | None, wrapped: bool
) -> _Verdict:
    hidden = section in ("contact", "private")
    evidence = not personal and not hidden and (_evidence(line) or wrapped)
    page = bool(_PAGE.search(line)) and not evidence
    return _Verdict(
        private=personal or page or (hidden and bool(line.strip())),
        seed=page or name.alone(line) or (personal and _contact_sign(line)),
        evidence=evidence,
        work=evidence or opened == "work",
        sendable=evidence or section == "work",
        fixed=_never_sent(line, name, section),
    )


def _read(lines: list[str], name: _Name) -> list[_Verdict]:
    verdicts: list[_Verdict] = []
    section: str | None = None
    continues = False
    for line in lines:
        opened = _section(line) if line.strip() else None
        section = opened or section
        personal = _about_the_owner(line, name)
        if section == "contact" and not opened and not personal and _job_line(line):
            section = None  # a contact sidebar also ends at a line that is clearly a job
        wrapped = continues and line.lstrip()[:1].islower()
        verdict = _judge(line, name, personal=personal, section=section, opened=opened, wrapped=wrapped)
        verdicts.append(verdict)
        if line.strip():
            continues = verdict.evidence and not line.rstrip().endswith((".", "!", "?"))
    return verdicts


def _sendable(lines: list[str], verdicts: list[_Verdict]) -> tuple[list[bool], list[bool]]:
    """Which lines may go, and which never can. A short unclear line touching a personal line belongs to the same
    block ("Lesser Wapping")."""
    sendable, fixed = [verdict.sendable for verdict in verdicts], [verdict.fixed for verdict in verdicts]
    for start in (i for i, verdict in enumerate(verdicts) if verdict.seed):
        for step in (-1, 1):
            for i in range(start + step, start + 4 * step, step):
                if not (0 <= i < len(lines)) or not lines[i].strip() or verdicts[i].work or len(lines[i].split()) > 6:
                    break
                sendable[i] = False
                fixed[i] = fixed[i] or verdicts[start].fixed
    return sendable, fixed


def classify(text: str, *, name: tuple[str, ...] = (), released: frozenset[str] = frozenset()) -> Lines:
    """``released`` are stripped lines the owner lets go although code withheld them; a fixed one stays anyway."""
    lines = [cell for line in text.splitlines() for cell in _CELLS.split(line)]
    verdicts = _read(lines, _Name.of(name))
    kept: list[str] = []
    withheld: list[str] = []
    freed: list[str] = []
    releasable: list[str] = []
    for line, verdict, may_go, fixed in zip(lines, verdicts, *_sendable(lines, verdicts), strict=True):
        if not line.strip() or (may_go and not verdict.private):
            kept.append(line)
        elif line.strip() in released and not fixed:
            kept.append(line)
            freed.append(line)
        else:
            withheld.append(line)
            if not fixed:
                releasable.append(line)
    return Lines(tuple(kept), tuple(withheld), tuple(freed), tuple(releasable))


def private_values(lines: tuple[str, ...]) -> Private:
    """What code reads from withheld lines, for the profile and for masking."""
    phones: list[str] = []
    emails: list[str] = []
    streets: list[str] = []
    codes: list[str] = []
    links: list[str] = []
    handles: list[str] = []
    for line in lines:
        phones += [line[a:b] for a, b in phone_spans(line) if not _POSTAL.fullmatch(line[a:b].strip())]
        emails += EMAIL.findall(line) + [found[0] for found in _SPELLED_EMAIL.finditer(line)]
        links += [found[0].rstrip(".,)") for found in _SOCIAL.finditer(line)]
        handles += _accounts(line)
        codes += _POSTAL.findall(line)
        for part in _SEGMENTS.split(line):
            part = _HANDLE.sub("", EMAIL.sub("", part)).strip(" \t#*_,")
            if _street(part):
                streets.append(part)
            if not _POSTAL.search(part) and (weak := _weak_postal(part)):
                codes.append(weak)
    return Private(*(tuple(dict.fromkeys(v)) for v in (phones, emails, streets, codes, links, handles)))


__all__ = ["Lines", "Private", "classify", "private_values"]
