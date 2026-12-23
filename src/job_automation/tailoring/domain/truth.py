"""The truth check. A sentence from the model stays only when one confirmed entry of the profile says all of it: its
words, numbers and tools. An unsupported ending is cut off; otherwise the whole sentence goes. Nothing is put in its
place. The check reads words, so a false sentence built wholly from the words of one entry is not caught."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache, partial
from typing import Final

from job_automation.shared.egress import has_placeholder
from job_automation.tailoring.domain.documents import MAX_BULLETS, ResumeParts, TailoringFacts, plain
from job_automation.tailoring.domain.evidence import CredentialStatus, Fact

_TOOLS: Final = frozenset(
    "python java javascript typescript c# c++ .net node.js ruby rust kotlin swift php scala sql react angular vue "
    "django flask fastapi spring docker kubernetes terraform ansible jenkins aws azure gcp postgresql mysql mongodb "
    "redis kafka rabbitmq elasticsearch microsoft graphql git linux spark hadoop airflow pandas numpy tensorflow "
    "pytorch snowflake tableau excel salesforce jira grafana prometheus nginx go ml ai".split()
)
_COUNTS: Final = "two three four five six seven eight nine ten eleven twelve".split()
_ALIASES: Final = tuple(
    (re.compile(pattern, re.IGNORECASE), name)
    for pattern, name in (
        (r"\bk8s\b", "Kubernetes"), (r"(?<![\w.+#-])JS(?!\w)", "JavaScript"),
        (r"(?<![\w.+#-])TS(?![\w/])", "TypeScript"), (r"\bpostgres\b", "PostgreSQL"), (r"\bgolang\b", "Go"),
        (r"(?<=\d)\s*(?:percent|per cent|pct)\b", "%"),
        (r"(?<=\d),(?=\d{3}\b)", ""),
        *((rf"\b{word}\b", str(n)) for n, word in enumerate(_COUNTS, 2)),
        (r"(?<=\d)\s*(?:seconds|secs?)\b", " s"),
    )
)  # fmt: skip
# Words that hold a sentence together and claim nothing. Anything else has to be in the profile.
_GLUE: Final = frozenset(
    "a an and are as at be by for from in into is it its of on or our that the their them they this to was were "
    "with i my me we you your used using use uses across over per have has had am also experience experienced "
    "role work worked working current currently both where which while project own named called include includes "
    "including skills skill education year years now additionally background during each then there these those "
    "how so because when before after since later earlier previous who hold holds earned".split()
)
# Irregular forms, and words for one and the same act of making something or changing a number.
_SAME: Final = {
    **dict.fromkeys(("built", "building", "developed", "created", "added", "wrote", "written", "writing"), "build"),
    "ran": "run", "grew": "grow", "grown": "grow", "led": "lead", "made": "make", "reduced": "cut", "reducing": "cut",
    "cutting": "cut", "increased": "raise", "increasing": "raise", "approximately": "about", "around": "about",
}  # fmt: skip
_MADE: Final = re.compile(
    r"\b(?:built|created|developed|designed|added|wrote|authored|constructed|implemented|architected)\b", re.IGNORECASE
)
_OBJECT_END: Final = re.compile(
    r"\b(?:of|in|at|by|for|on|from|with|through|using|used|that|which|to|and|or|into|via|as|across|serving)\b|[.,;:!?]",
    re.IGNORECASE,
)
# Where a sentence can be cut so that what is left still reads as one.
_ENDING: Final = re.compile(
    r",? (?=(?:which|that|thereby|while|so|to (?:reduce|improve|boost|streamline|find|resolve|answer|support|drive))\b)"
    r"|, (?=(?:and )?[a-z]+ing\b)"
)
_RESULT: Final = re.compile(r", (?:thereby |thus )?[a-z]+ing\b")
_SENTENCES: Final = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
# Opening, thanks and goodbye: code writes these.
_COURTESY: Final = re.compile(
    r"^(?:dear|hello|hi|sincerely|regards|best|kind|yours)\b|\b(?:appl(?:y|ying) (?:for|to)|writing to|"
    r"look(?:ing)? forward|would (?:welcome|love|be (?:glad|happy))|to discuss|thank you)\b",
    re.IGNORECASE,
)
# Legal answers, work arrangements and admissions of a gap are never the model's to write, whatever the profile says.
_NOT_FOR_THE_MODEL: Final = re.compile(
    r"\b(?:authori[sz](?:ed|ation)|right to work|work permit|visa|sponsorship|citizen(?:ship)?|permanent resident|"
    r"legally|hybrid|on-?site|relocat\w*|commut\w*|remote(?:ly)? (?:work|role|position|basis)|work(?:ing)? remotely|"
    r"not|never|lack\w*|although|rather than|limited (?:\w+ )?experience)\b|n['’]t\b",
    re.IGNORECASE,
)
_UNFINISHED: Final = re.compile(r"\b(?:expected|anticipated|in progress|pursuing|currently|candidate)\b", re.IGNORECASE)
_FINISHED: Final = re.compile(r"\b(?:completed|graduated|earned|obtained|received|holds?)\b", re.IGNORECASE)
_DEGREE: Final = frozenset("degree bachelor master msc bsc mba phd diploma certificate".split())
_PAST: Final = re.compile(r"^(?:[A-Z][a-z]+ed|Built|Grew|Wrote|Ran|Led|Cut|Made|Set|Took|Drove|Won|Taught)\b")
_REASONS_SHOWN: Final = 8


@dataclass(frozen=True, slots=True)
class Entry:
    """One thing the profile states: a job or project with its owner, or a line that belongs to neither."""

    owner: str
    header: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Grounding:
    entries: tuple[Entry, ...]
    terms: frozenset[str] = frozenset()
    """Skills the posting names: compared as whole names, like the known tools."""
    kin: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """Aliases and family names of the profile's skills."""
    unfinished: tuple[str, ...] = ()
    """Education that has not ended yet."""


@dataclass(frozen=True, slots=True)
class Checked:
    """What is left of a model text, and why each removed line went, for the one rewrite."""

    lines: tuple[tuple[str, ...], ...]
    removed: tuple[str, ...]


def grounding(
    evidence: TailoringFacts, terms: Iterable[str], kin: Callable[[Iterable[str]], Mapping[str, frozenset[str]]],
    credentials: Sequence[CredentialStatus],
) -> Grounding:  # fmt: skip
    entries = [Entry(p.company, f"{p.title} at {p.company} ({p.dates})", p.highlights) for p in evidence.positions]
    entries += [
        Entry(p.name, f"Project {p.name}", tuple(x for x in (*p.highlights, p.tagline, p.tech_stack) if x))
        for p in evidence.projects
    ]
    other = (*sentences(evidence.summary), *evidence.certifications, *evidence.education, *evidence.coursework)
    entries.append(Entry("", "", (*other, ", ".join(evidence.skills))))
    said = "\n".join(line for e in entries for line in (e.header, *e.lines))
    names = (*evidence.skills, *terms, *_tools(said, frozenset(terms)))
    unfinished = tuple(c.name for c in credentials if c.expected)
    return Grounding(tuple(entries), frozenset(terms), kin(names), unfinished)


def sentences(text: str) -> list[str]:
    return [s for s in _SENTENCES.split(" ".join(text.split())) if s]


@lru_cache(4096)
def _canonical(text: str) -> str:
    """One spelling per tool alias, number and percentage, so a fact and its rewrite compare equal."""
    for pattern, name in _ALIASES:
        text = pattern.sub(name, text)
    return text


def has_word(term: str, text: str) -> bool:
    """``text`` names ``term`` as a whole word. "Go" is the language only with its capital: not "go to market"."""
    term, text = _canonical(term), _canonical(text)
    if term.casefold() == "go":
        return re.search(r"(?<![\w+#.])Go(?![\w+#-]|\.\w)", text) is not None
    return re.search(rf"(?<![\w+#.]){re.escape(term.casefold())}(?![\w+#]|\.\w)", text.casefold()) is not None


def _tools(text: str, terms: frozenset[str]) -> frozenset[str]:
    return frozenset(t.casefold() for t in _TOOLS | terms if has_word(t, text))


def _numbers(text: str) -> frozenset[str]:
    return frozenset(n.rstrip(".") for n in re.findall(r"\d[\d.]*%?", _canonical(text)))


def _root(word: str) -> str:
    word = _SAME.get(word, word)
    if len(word) > 4:
        word = re.sub(r"(?:ing|ed|es|s)$", "", word)
        word = word[:-1] if len(word) > 2 and word[-1] == word[-2] else word
    elif len(word) == 4 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return (word[:-1] if len(word) > 3 and word.endswith("e") else word)[:6]


def _content(text: str) -> dict[str, str]:
    """Each content word of a text with its crude root."""
    found = re.findall(r"[a-z0-9+#%]+", _canonical(text).casefold())
    return {word: _root(word) for word in found if word not in _GLUE}


def _made(text: str) -> set[str]:
    """What a text says was made: the last word of the thing right after "built", "wrote" and the like."""
    things = (_OBJECT_END.split(text[m.end() : m.end() + 100], maxsplit=1)[0].split() for m in _MADE.finditer(text))
    return {_root(words[-1].casefold()) for words in things if words}


def excess(text: str, source: str, known: Grounding) -> frozenset[str]:
    """What ``text`` says and ``source`` does not: words, tools, numbers, a bigger count or a bigger part in it."""
    kin = {word for name, words in known.kin.items() if has_word(name, source) for word in (name, *words)}
    said, backed = _content(text), _content(" ".join((source, *kin)))
    roots = set(backed.values())
    out = {word for word, root in said.items() if root not in roots}
    out |= {w for w in said if w.endswith("s") and w not in backed and w[:-1] in backed}  # "teams" from one team
    out |= _tools(text, known.terms) - _tools(source, known.terms) - {word.casefold() for word in kin}
    out |= _numbers(text) - _numbers(source)
    return frozenset(out | {f"having made: {thing}" for thing in _made(text) - _made(source)})


def _covers(text: str, fact: str) -> bool:
    """``text`` already says at least half of what ``fact`` says."""
    wanted = set(_content(fact).values())
    return bool(wanted) and 2 * len(wanted & set(_content(text).values())) >= len(wanted)


def _forbidden(text: str, known: Grounding) -> bool:
    """Not the model's to say, or an unfinished education told as finished."""
    if has_placeholder(text) or _NOT_FOR_THE_MODEL.search(text):
        return True
    if not _FINISHED.search(text) or _UNFINISHED.search(text):
        return False
    said = set(re.findall(r"[a-z]+", text.casefold().replace(".", "").replace("'s", "").replace("’s", "")))
    names = " ".join(known.unfinished).casefold().replace(".", "")
    return bool(names) and any(w in _DEGREE and (w in names or w == "degree") for w in said)


def _sources(sentence: str, known: Grounding) -> list[str]:
    """What a free sentence may rest on. One that names an employer or project rests on that entry alone, so nobody's
    work moves to another employer; one that names none may join facts, each told at least by half. "X, cutting Y" says
    X caused Y, so one fact has to say both."""
    owned = [e for e in known.entries if e.owner and has_word(e.owner, sentence)]
    joined: list[str] = []
    single: list[str] = []
    for entry in owned or known.entries:
        told = [line for line in entry.lines if _covers(sentence, line)]
        joined += ["\n".join((entry.header, *told))] if told else []
        single += [f"{entry.header}\n{line}" for line in entry.lines]
    if not joined or _RESULT.search(sentence):
        return single
    return joined if owned else ["\n".join(joined)]


def _keep(sentence: str, sources: Sequence[str], known: Grounding) -> tuple[str, str]:
    """The sentence, or its longest supported beginning, and what was wrong with it."""
    if _forbidden(sentence, known):
        return "", "not yours to state"
    found = min((excess(sentence, source, known) for source in sources), key=len, default=frozenset({"no fact"}))
    if not found:
        return sentence, ""
    for cut in reversed(list(_ENDING.finditer(sentence))):
        start = sentence[: cut.start()].rstrip(",")
        if len(start.split()) > 4 and any(not excess(start, source, known) for source in sources):
            return start + ("." if sentence.endswith(".") else ""), ""
    return "", f"not in the facts: {', '.join(sorted(found))}"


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
        text, problem = _keep(plain(bullet.text), [fact.text], known)
        if problem:
            removed.append(f"[P{fact.position + 1}] {fact.fact_id}: {problem}")
        elif len(lines[fact.position]) < MAX_BULLETS:
            used.add(fact.fact_id)
            lines[fact.position].append(text)
    return Checked(tuple(map(tuple, lines)), tuple(removed[:_REASONS_SHOWN]))


def check_prose(text: str, known: Grounding, *, voice: Callable[[str], str] | None = None) -> Checked:
    """The supported sentences of a summary or letter, by paragraph; nothing is said twice."""
    paragraphs: list[tuple[str, ...]] = []
    removed: list[str] = []
    seen: set[frozenset[str]] = set()
    said: set[str] = set()
    facts = [line for entry in known.entries for line in entry.lines]
    for paragraph in re.split(r"\n\s*\n", text):
        kept: list[str] = []
        for raw in sentences(plain(paragraph)):
            if _COURTESY.search(raw):
                continue
            sentence, problem = _keep(voice(raw) if voice else raw, _sources(raw, known), known)
            if problem:
                removed.append(f'"{raw[:160]}": {problem}')
                continue
            told = set(filter(partial(_covers, sentence), facts))
            key = frozenset(_content(sentence).values())
            if key in seen or (told and told <= said):
                continue
            seen.add(key)
            said |= told
            kept.append(sentence)
        if kept:
            paragraphs.append(tuple(kept))
    return Checked(tuple(paragraphs), tuple(removed[:_REASONS_SHOWN]))


def first_person(sentence: str) -> str:
    """A letter speaks as "I"; a sentence written like a résumé line gets its subject."""
    return f"I {sentence[0].lower()}{sentence[1:]}" if _PAST.match(sentence) else sentence


def letter_text(body: Checked, *, title: str, company: str) -> str:
    """The checked paragraphs between the opening and closing that code writes."""
    opening = f"I am applying for the {plain(title)} role at {plain(company)}."
    closing = f"I would welcome the chance to talk about the role and what the team at {plain(company)} needs."
    return "\n\n".join((opening, *(" ".join(paragraph) for paragraph in body.lines), closing))
