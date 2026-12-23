"""The truth check. A sentence from the model stays only when one confirmed line of the profile, with the name of its
job or project, says all of it: its words, numbers and tools. Two clauses joined by "and I" may rest on a line each.
Otherwise the whole sentence goes and nothing is put in its place. The check reads words, so a false sentence built
from the words of one line can still pass."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from job_automation.shared.egress import has_placeholder
from job_automation.tailoring.domain.documents import MAX_BULLETS, ResumeParts, TailoringFacts, plain, printable
from job_automation.tailoring.domain.evidence import MONTHS, CredentialStatus, Fact, negated, sentences

_COUNTS: Final = "two three four five six seven eight nine ten eleven twelve".split()
# One spelling for one thing, so a fact and its rewrite compare equal. "Go" with its capital is the language.
_ALIASES: Final = (
    (r"(?<![\w+#.])Go(?![\w+#-])", "golang"), (r"(?i)\bk8s\b", "Kubernetes"), (r"(?<![\w.+#-])JS(?!\w)", "JavaScript"),
    (r"(?<=\d)\s*(?:percent\b|per cent\b)", "%"), (r"(?<=\d),(?=\d{3}\b)", ""),
    *((rf"(?i)\b{word}\b", str(n)) for n, word in enumerate(_COUNTS, 2)),
    *((rf"(?i)\b{month}[a-z]*\.?(?= \d)", month) for month in MONTHS),
)  # fmt: skip
# Words that hold a sentence together and claim nothing. Anything else has to be in the profile.
_GLUE: Final = frozenset(
    "a an and are as at be by for from in into is it its of on or our that the their them they this to was were "
    "with i my me we you your used using use uses across per have has had am also experience experienced "
    "role work worked working current currently both where which while project own named called include includes "
    "including skills skill education now additionally background during each then there these those "
    "how so been because when before after later earlier previous who hold holds earned".split()
)
_SAME: Final = {
    **dict.fromkeys(("built", "building", "developed", "created", "made"), "build"),
    **dict.fromkeys(("helped", "helping", "assisted", "assisting", "supported", "supporting"), "help"),
    "ran": "run", "grew": "grow", "grown": "grow", "led": "lead", "reduced": "cut", "cutting": "cut",
    "approximately": "about", "around": "about", "certificate": "certified", "certification": "certified",
}  # fmt: skip
_WORD: Final = re.compile(r"\d[\d.]*%?|[a-z0-9+#]+")
_HELPED: Final = re.compile(r"\b(?:helped|helping|assisted|assisting|supported|supporting)\b", re.IGNORECASE)
_NOW: Final = re.compile(r"\b(?:current|currently|now)\b", re.IGNORECASE)
_ROLE: Final = re.compile(
    r"(?:(?:^|, |\bI |\bwork(?:ed|ing)? )as|\bI(?: \w+)? (?:am|was|been)|\bI['’]m) (?:an?|the|your) "
    r"([^,.;]+?)(?= (?:at|with|who|building|working|in|of|for|and|on|since|from|until)\b|[,.;]|$)",
    re.IGNORECASE,
)
_CLAUSES: Final = re.compile(r",? and (?=I\b)")
_WORKED_AT: Final = re.compile(r"\bwork\w* (?:for|at) (?:the )?((?:[A-Z][\w&.-]*\w ?)+)")
# A sentence that points back at another one, which may be gone or about somebody else's work.
_LEANING: Final = re.compile(
    r"^(?:it|this|that|these|those|they)\b|\bthere\b(?! (?:is|are|was|were)\b)", re.IGNORECASE
)
# Legal answers, work arrangements and admissions of a gap are never the model's to write, whatever the profile says.
_NOT_FOR_THE_MODEL: Final = re.compile(
    r"\b(?:authori[sz](?:ed|ation)|right to work|work permit|visa|sponsorship|citizen(?:ship)?|permanent resident|"
    r"legally|hybrid|on-?site|relocat\w*|commut\w*|remote(?:ly)? (?:work|role|position|basis)|work(?:ing)? remotely|"
    r"lack\w*|although|rather than|limited (?:\w+ )?experience)\b",
    re.IGNORECASE,
)
_MARKS: Final = frozenset("<>[]_$")
_UNFINISHED: Final = re.compile(
    r"\b(?:expected|anticipated|in progress|pursuing|studying|completing|finishing|working (?:on|towards?)|enrolled|"
    r"student|candidate)\b", re.IGNORECASE,
)  # fmt: skip
_FINISHED: Final = re.compile(
    r"\b(?:completed|finished|graduated?|earned|obtained|received|awarded|holds?|holding|had)\b", re.IGNORECASE
)
_STUDY_WORDS: Final = frozenset("studying completing finishing pursuing towards toward enrolled student".split())
_SCHOOLING: Final = frozenset(
    "degree diploma bachelor master msc bsc mba phd graduate graduated studied studies studying qualified".split()
)
_PAST: Final = re.compile(r"^(?:[A-Z][a-z]+ed|Built|Grew|Wrote|Ran|Led|Cut|Made|Set|Took|Drove|Won|Taught)\b")
_REASONS_SHOWN: Final = 8


@dataclass(frozen=True, slots=True)
class Entry:
    """One thing the profile states: a job or project with its owner, or a line that belongs to neither."""

    owner: str
    header: str
    lines: tuple[str, ...]
    title: str = ""
    """What the person may call themselves on the strength of this entry."""
    present: bool = False
    """A job held today."""


@dataclass(frozen=True, slots=True)
class Grounding:
    entries: tuple[Entry, ...]
    credentials: tuple[CredentialStatus, ...] = ()

    def unfinished_in(self, text: str) -> bool:
        """``text`` speaks of an education that has not ended: its school, its programme or a degree."""
        expected = [c for c in self.credentials if c.expected]
        said = set(re.findall(r"[a-z]+", text.casefold().replace(".", "").replace("'s", "").replace("’s", "")))
        named = any(" " in part and has_word(part, text) for c in expected for part in c.parts)
        return bool(expected) and (named or bool(said & _SCHOOLING))


@dataclass(frozen=True, slots=True)
class Checked:
    """What is left of a model text, and why each removed line went, for the one rewrite."""

    lines: tuple[tuple[str, ...], ...]
    removed: tuple[str, ...]
    backed: int = 0
    """Sentences that retell a fact of a job or project."""
    named: bool = False
    """One of those names the employer or project."""


def grounding(evidence: TailoringFacts, credentials: Sequence[CredentialStatus]) -> Grounding:
    entries = [
        Entry(p.company, f"{p.title} at {p.company} ({p.dates})", _usable(p.highlights), p.title, "Present" in p.dates)
        for p in evidence.positions
    ]
    for p in evidence.projects:
        what = f". Built {p.highlights[0]}" if p.highlights and re.match(r"(?:An?|The) ", p.highlights[0]) else ""
        lines = _usable((*p.highlights, p.tech_stack))
        entries.append(Entry(p.name, f"Built the project {p.name}{what}", lines))  # the person's own work
    about = (*_usable(sentences(evidence.summary)), *evidence.certifications)
    other = (*about, *evidence.education, *evidence.coursework, ", ".join(evidence.skills))
    entries.append(Entry("", "", other, "\n".join(about)))
    return Grounding(tuple(entries), tuple(credentials))


def _usable(lines: Iterable[str]) -> tuple[str, ...]:
    return tuple(line for line in lines if line and not negated(line))


def _canonical(text: str) -> str:
    for pattern, name in _ALIASES:
        text = re.sub(pattern, name, text)
    return text


def has_word(term: str, text: str) -> bool:
    """``text`` names ``term`` as a whole word."""
    term, text = _canonical(term).casefold(), _canonical(text).casefold()
    return re.search(rf"(?<![\w+#.]){re.escape(term)}(?![\w+#]|\.\w)", text) is not None


def _words(text: str) -> list[str]:
    return [word.rstrip(".") for word in _WORD.findall(_canonical(text).casefold())]


def _root(word: str) -> str:
    word = _SAME.get(word, word)
    return re.sub(r"(?:ing|ed|es|s|e)$", "", word) if len(word) > 3 else word


def _content(text: str) -> dict[str, str]:
    """Each content word and number of a text with its crude root."""
    return {word: _root(word) for word in _words(text) if word not in _GLUE}


def excess(text: str, source: str) -> frozenset[str]:
    """The words, tools and numbers ``text`` has and ``source`` does not, a plural of one thing included."""
    said, backed = _content(text), _content(source)
    roots = set(backed.values())
    out = {word for word, root in said.items() if root not in roots}
    return frozenset(out | {w for w in said if w.endswith("s") and w not in backed and w[:-1] in backed})


def _numbers(text: str) -> set[tuple[str, str]]:
    """Each number with what it counts, and with the "from", "to", "by" or "of" in front of it."""
    words, out = _words(text), set()
    for i, word in enumerate(words):
        if not word[0].isdigit() or re.fullmatch(r"(?:19|20)\d\d", word):
            continue
        if i and words[i - 1] in {"from", "to", "by", "of"}:
            out.add((f"{words[i - 1]} {word}", ""))
        counted = next((w for w in words[i + 1 :] if w not in _GLUE | {"about", "every"}), "")
        if counted:
            out.add((word, _root(counted)))
    return out


def _problems(text: str, entry: Entry, line: str, known: Grounding) -> frozenset[str]:
    """Everything ``text`` says that this line of this entry does not."""
    source = f"{entry.header}\n{line}"
    out = set(excess(text, source))
    if known.unfinished_in(text):
        out -= _STUDY_WORDS
    out |= {f"what {number} counts" for number, _ in _numbers(text) - _numbers(source)}
    out |= {f"the character {c}" for c in _MARKS & set(text) - set(source)}
    if _HELPED.search(line) and not _HELPED.search(text):
        out.add("having done what the fact says you helped with")
    if (now := _NOW.search(text)) and not (entry.present or known.unfinished_in(text)):
        out.add(f'"{now[0]}" for something that has ended')
    out |= {f"being {role}" for role in _ROLE.findall(text) if not has_word(role, entry.title)}
    return frozenset(out | {f"working at {n}" for n in _WORKED_AT.findall(text) if not has_word(n.strip(), source)})


def _forbidden(text: str, known: Grounding) -> bool:
    """Not the model's to say, not printable, or an unfinished education that is not told as unfinished."""
    if has_placeholder(text) or _NOT_FOR_THE_MODEL.search(text) or negated(text) or not printable(text):
        return True
    return known.unfinished_in(text) and (not _UNFINISHED.search(text) or _FINISHED.search(text) is not None)


def _closest(text: str, entries: Sequence[Entry], known: Grounding) -> tuple[frozenset[str], Entry | None]:
    """The line that lacks the least of ``text``: what it lacks, and whose it is."""
    tries = ((_problems(text, entry, line, known), entry) for entry in entries for line in entry.lines)
    return min(tries, key=lambda found: len(found[0]), default=(frozenset({"no fact"}), None))


def check_bullets(parts: ResumeParts, facts: Sequence[Fact], positions: int, known: Grounding) -> Checked:
    """The writer's lines per position. A line belongs to the job of the fact it cites and may say no more than it."""
    cited = {fact.fact_id: fact for fact in facts}
    lines: list[list[str]] = [[] for _ in range(positions)]
    used: set[str] = set()
    removed: list[str] = []
    for bullet in (b for p in parts.positions for b in p.bullets):
        fact = cited.get(bullet.fact_id)
        if fact is None or fact.position is None or fact.fact_id in used:
            continue
        job, text = known.entries[fact.position], plain(bullet.text)
        alone = Entry("", "", (), job.title, job.present)
        if _forbidden(text, known) or _problems(text, alone, fact.text, known):
            found = sorted(_problems(text, alone, fact.text, known)) or ["not yours to state"]
            removed.append(f"[P{fact.position + 1}] {fact.fact_id}: not in the fact: {', '.join(found)}")
        elif len(lines[fact.position]) < MAX_BULLETS:
            used.add(fact.fact_id)
            lines[fact.position].append(text)
    return Checked(tuple(map(tuple, lines)), tuple(removed[:_REASONS_SHOWN]))


def check_prose(text: str, known: Grounding, *, voice: Callable[[str], str] = str) -> Checked:
    """The supported sentences of a summary or letter, by paragraph; nothing is said twice. One that names a job or
    project rests on it alone; one that names none belongs, to a reader, to the one named before it."""
    printed: list[tuple[str, ...]] = []
    removed: list[str] = []
    seen: set[frozenset[str]] = set()
    place, backed, named = "", 0, False
    for paragraph in re.split(r"\n\s*\n", text):
        kept: list[str] = []
        for raw in sentences(plain(paragraph)):
            sentence = voice(raw)
            owners = [e.owner for e in known.entries if e.owner and has_word(e.owner, sentence)]
            entries = [e for e in known.entries if e.owner in (owners or [place, ""])] if owners or place else []
            clauses = [_closest(part, entries or known.entries, known) for part in _CLAUSES.split(sentence)]
            found = sorted(frozenset[str]().union(*(lacking for lacking, _ in clauses)))
            entry = clauses[0][1]
            if _forbidden(sentence, known) or _LEANING.search(sentence) or found or entry is None:
                removed.append(f'"{raw[:160]}": not in the facts: {", ".join(found)}')
                continue
            key = frozenset(_content(sentence).values())
            if key not in seen:
                seen.add(key)
                kept.append(sentence)
                place = owners[0] if owners else place
                backed += sum(bool(used and used.owner) for _, used in clauses)
                named = named or bool(entry.owner and owners)
        if kept:
            printed.append(tuple(kept))
    return Checked(tuple(printed), tuple(removed[:_REASONS_SHOWN]), backed, named)


def first_person(sentence: str) -> str:
    """A letter speaks as "I"; a sentence written like a résumé line gets its subject."""
    return f"I {sentence[0].lower()}{sentence[1:]}" if _PAST.match(sentence) else sentence


def letter_text(body: Checked, *, title: str, company: str) -> str:
    """The checked paragraphs between the opening and closing that code writes."""
    opening = f"I am applying for the {plain(title)} role at {plain(company)}."
    closing = f"I would welcome the chance to talk about the role and what the team at {plain(company)} needs."
    said = "\n\n".join(" ".join(paragraph) for paragraph in body.lines)
    return "\n\n".join(filter(None, (opening, said, closing)))
