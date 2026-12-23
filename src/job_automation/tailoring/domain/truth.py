"""The truth check. A sentence from the model stays only when one confirmed entry of the profile says all of it: its
words, numbers and tools. An unsupported ending is cut off; otherwise the whole sentence goes. Nothing is put in its
place. The check reads words and a few patterns, so a false sentence built wholly from the words of one entry can
still pass."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Final

from job_automation.shared.egress import has_placeholder
from job_automation.tailoring.domain.documents import MAX_BULLETS, ResumeParts, TailoringFacts, plain, printable
from job_automation.tailoring.domain.evidence import MONTHS, CredentialStatus, Fact, negated, sentences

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
        *((rf"\b{month}[a-z]*\.?(?= \d)", month) for month in MONTHS),
    )
)  # fmt: skip
# Words that hold a sentence together and claim nothing. Anything else has to be in the profile.
_GLUE: Final = frozenset(
    "a an and are as at be by for from in into is it its of on or our that the their them they this to was were "
    "with i my me we you your used using use uses across over per have has had am also experience experienced "
    "role work worked working current currently both where which while project own named called include includes "
    "including skills skill education now additionally background during each then there these those "
    "how so been because when before after since later earlier previous who hold holds earned".split()
)
# Irregular forms, and words for one and the same act of making something or changing a number.
_SAME: Final = {
    **dict.fromkeys(("built", "building", "developed", "created", "added", "wrote", "written", "writing", "made"),
        "build"),
    **dict.fromkeys(("helped", "helping", "assisted", "assisting", "supported", "supporting"), "help"),
    "ran": "run", "grew": "grow", "grown": "grow", "led": "lead", "reduced": "cut", "reducing": "cut",
    "cutting": "cut", "increased": "raise", "increasing": "raise", "approximately": "about", "around": "about",
}  # fmt: skip
_MADE: Final = re.compile(
    r"\b(?:built|created|developed|designed|added|wrote|authored|constructed|implemented|architected)\b", re.IGNORECASE
)
_OBJECT_END: Final = re.compile(
    r"\b(?:of|in|at|by|for|on|from|with|through|using|used|that|which|to|and|or|into|via|as|across|serving|covering|"
    r"saving|cutting|reducing|running|showing|letting|allowing|helping)\b|[.,;:!?]",
    re.IGNORECASE,
)
# Where a sentence can be cut so that what is left still reads as one.
_ENDING: Final = re.compile(
    r",? (?=(?:which|that|thereby|while|so|to (?:reduce|improve|boost|streamline|find|resolve|answer|support|drive))\b)"
    r"|, (?=(?:and )?[a-z]+ing\b)"
)
_LOOSE_END: Final = re.compile(
    r"(?:,|\s+(?:and|or|but|so|then|also|while|which|that|to|of|in|on|at|by|for|from|with|as|an?|the|is|was|are))+$",
    re.IGNORECASE,
)
_HALF: Final = re.compile(r"(?:while|when|because|since|after|before|as|if)\b[^,]*$", re.IGNORECASE)
_LEANING: Final = re.compile(r"(?:it|there|this|that|these|those|they)\b", re.IGNORECASE)
_OPENING: Final = re.compile(r"^(Earlier, |Before that, |Previously, |Additionally, )?(I|My)\b")
_THERE: Final = re.compile(r"\bthere\b(?! (?:is|are|was|were)\b)", re.IGNORECASE)
_NOW: Final = re.compile(r"\b(?:current|currently|since|now)\b", re.IGNORECASE)
_SINCE: Final = re.compile(r"\b(?:since|until|from) (?:[A-Z]\w+ )?(?:19|20)\d\d\b")
_YEARS: Final = re.compile(r"\byears?\b", re.IGNORECASE)
_HELPED: Final = re.compile(r"\b(?:helped|supported|assisted)\b(?! desk)", re.IGNORECASE)
_ROLE: Final = re.compile(
    r"(?:(?:^|, |\bI |\bwork(?:ed|ing)? )as|\bI(?: \w+)? (?:am|was|been)|\bI['’]m) (?:an?|the|your) "
    r"([^,.;]+?)(?= (?:at|with|who|building|working|in|of|for|and|on|since|from|until)\b|[,.;]|$)",
    re.IGNORECASE,
)
_WORKED_AT: Final = re.compile(r"\bwork\w* (?:for|at) (?:the )?((?:[A-Z][\w&.-]*\w ?)+)")
_NUMBER: Final = re.compile(r"\d[\d.]*%?")
_BOUND: Final = re.compile(
    r"\b(?:(?:over|above|more than|at least|nearly|almost|up to|under|below|less than|fewer than|every one of|all) \d"
    r"|(?:team|group|staff|crew) of \d|(?<!used )by (?:about )?\d)[\d.]*%?", re.IGNORECASE,
)  # fmt: skip
_RANGE: Final = re.compile(r"\bfrom (?:about )?(\d[\d.]*%?)[^.,;]{0,30}? to (?:about )?(\d[\d.]*%?)", re.IGNORECASE)
_PASSED_OVER: Final = _GLUE | {"per", "each", "every", "about"}
_RESULT: Final = re.compile(r", (?:thereby |thus )?[a-z]+ing\b")
# "an API that cut costs": the thing and what it did, as one clause.
_EFFECT: Final = re.compile(
    r"(?:(?!,? and |, ).)+ (?:that|which) (?:cut|reduced|saved|raised|increased|improved|doubled|halved)\b[^,;]*"
)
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
_DEGREE: Final = frozenset("degree bachelor master msc bsc mba phd diploma certificate".split())
_SCHOOLING: Final = frozenset("degree diploma graduate graduated studied studies studying qualified".split())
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

    def source(self, lines: tuple[str, ...]) -> Source:
        """These lines as what a sentence may rest on, with what is known of the job or project itself."""
        return Source(lines, (self.header,) if self.header else (), (self.title,), self.present)


@dataclass(frozen=True, slots=True)
class Source:
    """What one sentence may rest on: some lines of an entry, or of several."""

    lines: tuple[str, ...]
    headers: tuple[str, ...] = ()
    titles: tuple[str, ...] = ()
    present: bool = False

    @property
    def text(self) -> str:
        return "\n".join((*self.headers, *self.lines))


@dataclass(frozen=True, slots=True)
class Grounding:
    entries: tuple[Entry, ...]
    terms: frozenset[str] = frozenset()
    """Skills the posting names: compared as whole names, like the known tools."""
    kin: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """Other names of the profile's skills, and the broader skills they show. Never a narrower or sibling one."""
    credentials: tuple[CredentialStatus, ...] = ()

    def unfinished_in(self, text: str) -> bool:
        """``text`` speaks of an education that has not ended: its school, its programme or the degree itself."""
        said = set(re.findall(r"[a-z]+", text.casefold().replace(".", "").replace("'s", "").replace("’s", "")))
        ended = [c for c in self.credentials if not c.expected]
        past = {part.casefold() for c in ended for part in c.parts}
        schooling = said & _SCHOOLING
        for credential in (c for c in self.credentials if c.expected):
            parts = [p for p in credential.parts if p.casefold() not in past]
            words = {w for p in parts for w in re.findall(r"[a-z]+", p.casefold().replace(".", ""))}
            named = any(has_word(p, text) and (" " in p or schooling) for p in parts)
            if named or said & _DEGREE & words or (schooling and not ended):
                return True
        return False


@dataclass(frozen=True, slots=True)
class Checked:
    """What is left of a model text, and why each removed line went, for the one rewrite."""

    lines: tuple[tuple[str, ...], ...]
    removed: tuple[str, ...]
    backed: int = 0
    """Sentences that retell a fact of a job or project."""
    named: bool = False
    """One of those names the employer or project."""


def grounding(
    evidence: TailoringFacts, terms: Iterable[str], kin: Callable[[Iterable[str]], Mapping[str, frozenset[str]]],
    credentials: Sequence[CredentialStatus],
) -> Grounding:  # fmt: skip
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
    said = "\n".join(line for e in entries for line in (e.header, *e.lines))
    names = (*evidence.skills, *terms, *_tools(said, frozenset(terms)))
    return Grounding(tuple(entries), frozenset(terms), kin(names), tuple(credentials))


def _usable(lines: Iterable[str]) -> tuple[str, ...]:
    return tuple(line for line in lines if line and not negated(line))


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
    if known.unfinished_in(text):
        out -= _STUDY_WORDS
    return frozenset(out | {f"having made: {thing}" for thing in _made(text) - _made(source)})


def _covers(text: str, fact: str) -> bool:
    """``text`` already says at least half of what ``fact`` says."""
    wanted = set(_content(fact).values())
    return bool(wanted) and 2 * len(wanted & set(_content(text).values())) >= len(wanted)


def _after_numbers(text: str, reach: int) -> list[tuple[str, list[str]]]:
    """Each number of a text with the roots of the words that follow it in the same sentence."""
    out = []
    for part in re.split(r"[;!?]|\.(?!\d)", _canonical(text)):
        for m in _NUMBER.finditer(part):
            words = [w for w in re.findall(r"[a-z0-9+#%]+", part[m.end():].casefold()) if w not in _PASSED_OVER]
            out.append((m[0].rstrip("."), [_root(w) for w in words[: reach * (2 if m[0].endswith("%") else 1)]]))
    return out


def _moved_numbers(text: str, source: Source) -> set[str]:
    """Numbers that count something else than they do in the profile, or got a new bound or order."""
    told: dict[str, list[list[str]]] = {}
    for line in (*source.headers, *source.lines):
        for number, after in _after_numbers(line, 3):
            told.setdefault(number, []).append(after)
    out = set()
    for number, after in _after_numbers(text, 2):
        year = re.fullmatch(r"(?:19|20)\d\d", number)
        if after and not year and not any(not own or set(after) & set(own) for own in told.get(number, [[]])):
            out.add(f"{number} counts something else")
    plainly, backing = _canonical(text), _canonical(source.text)
    out |= {m[0] for m in _BOUND.finditer(plainly) if m[0].casefold() not in backing.casefold()}
    reached = re.findall(r"\bto (\d[\d.]*%)", plainly)
    out |= {f"to {n}" for n in reached if f"by {n}" in backing and f"to {n}" not in backing}
    ranges = set(_RANGE.findall(backing))
    return out | {f"from {a} to {b}" for a, b in _RANGE.findall(plainly) if ranges and (a, b) not in ranges}


def _took_over(text: str, line: str) -> bool:
    """The fact says the person helped with something, and the sentence says they did it."""
    helped = _HELPED.search(line)
    if helped is None or not _covers(text, line[helped.start():]):
        return False
    theirs = set(_content(line[helped.end():]).values())
    aside = re.search(r"\b(?:that|which|who)$", line[: helped.start()].rstrip()) is not None
    for m in _HELPED.finditer(text):
        before = re.split(r"\bI\b", text[: m.start()])[-1]
        subject = aside or re.search(r"(?:^|\bI|\band|,|\balso)$", text[: m.start()].rstrip())
        if subject and not theirs & set(_content(before).values()):
            return False
    return True


def _wrong_times(text: str, source: Source, known: Grounding) -> set[str]:
    """Something ended that is told as current, or a "since" or "until" the retold lines do not give."""
    out = set()
    retold = [line for line in source.lines if _covers(text, line)]
    now, since = _NOW.search(text), _SINCE.search(text)
    if now and not (source.present or known.unfinished_in(text) or any(has_word(now[0], line) for line in retold)):
        out.add(f'"{now[0]}" for something that has ended')
    if since and (("until" in since[0] and source.present) or any(since[0][-4:] not in line for line in retold)):
        out.add(f'"{since[0]}"')
    return out


def _problems(text: str, source: Source, known: Grounding) -> frozenset[str]:
    """Everything ``text`` says that ``source`` does not."""
    out = excess(text, source.text, known) | _moved_numbers(text, source) | _wrong_times(text, source, known)
    alone = ["\n".join((*source.headers, line)) for line in source.lines]  # one line has to give the whole effect
    effects = [e for e in _EFFECT.findall(text) if all(excess(e, line, known) for line in alone)]
    out |= {f'the link in "{effect.strip()}"' for effect in effects}
    out |= {f"the character {c}" for c in _MARKS & set(text) - set(source.text)}
    if any(_took_over(text, line) for line in source.lines):
        out |= {"having done what the fact says you helped with"}
    roles, employers = [m[1] for m in _ROLE.finditer(text)], "\n".join(source.headers)
    out |= {f"being {role}" for role in roles if not any(has_word(role, title) for title in source.titles)}
    return out | {f"working at {name}" for name in _WORKED_AT.findall(text) if not has_word(name.strip(), employers)}


def _forbidden(text: str, known: Grounding) -> bool:
    """Not the model's to say, not printable, or an unfinished education that is not told as unfinished."""
    if has_placeholder(text) or _NOT_FOR_THE_MODEL.search(text) or negated(text) or not printable(text):
        return True
    return known.unfinished_in(text) and (not _UNFINISHED.search(text) or _FINISHED.search(text) is not None)


def _named_in(sentence: str, known: Grounding) -> list[Entry]:
    """The jobs and projects a sentence names."""
    return [entry for entry in known.entries if entry.owner and has_word(entry.owner, sentence)]


def _joined(sources: Sequence[Source]) -> Source:
    """Several sources as one. It is current only when every job in it is."""
    jobs = [source for source in sources if source.headers]
    return Source(
        tuple(line for source in sources for line in source.lines),
        tuple(header for source in sources for header in source.headers),
        tuple(title for source in sources for title in source.titles), bool(jobs) and all(s.present for s in jobs),
    )  # fmt: skip


def _sources(sentence: str, known: Grounding, there: Entry | None = None) -> list[Source]:
    """What a free sentence may rest on. One that names an employer or project, or says "there", rests on that entry
    alone, so nobody's work moves to another employer; one that names none may join facts, each told at least by half.
    "X, cutting Y" says X caused Y, and years belong to what they were spent on, so one fact has to say it all."""
    owned = [there] if there else _named_in(sentence, known)
    entries = owned or known.entries
    retold = [entry.source(tuple(line for line in entry.lines if _covers(sentence, line))) for entry in entries]
    retold = [source for source in retold if source.lines]
    if not retold or _RESULT.search(sentence) or _YEARS.search(sentence):
        return [entry.source((line,)) for entry in entries for line in entry.lines]
    return retold if owned else [_joined(retold)]


def _keep(sentence: str, sources: Sequence[Source], known: Grounding) -> tuple[str, str]:
    """The sentence, or its longest supported beginning, and what was wrong with it."""
    if _forbidden(sentence, known):
        return "", "not yours to state"
    found = min((_problems(sentence, source, known) for source in sources), key=len, default=frozenset({"no fact"}))
    if not found:
        return sentence, ""
    for cut in reversed(list(_ENDING.finditer(sentence))):
        start = _LOOSE_END.sub("", sentence[: cut.start()])
        reads_whole = len(start.split()) > 4 and not _HALF.match(start)
        if reads_whole and any(not _problems(start, source, known) for source in sources):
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
        job = known.entries[fact.position]
        text, problem = _keep(plain(bullet.text), [Source((fact.text,), (), (job.title,), job.present)], known)
        if problem:
            removed.append(f"[P{fact.position + 1}] {fact.fact_id}: {problem}")
        elif len(lines[fact.position]) < MAX_BULLETS:
            used.add(fact.fact_id)
            lines[fact.position].append(text)
    return Checked(tuple(map(tuple, lines)), tuple(removed[:_REASONS_SHOWN]))


@dataclass(slots=True)
class _Reading:
    """A text read sentence by sentence: what was kept so far, and what the next sentence can refer to."""

    known: Grounding
    voice: Callable[[str], str]
    removed: list[str] = field(default_factory=list)
    seen: set[frozenset[str]] = field(default_factory=set)
    said: set[str] = field(default_factory=set)
    place: Entry | None = None  # the one employer or project the last kept sentence was about
    shown: str = ""  # the one the reader takes the last printed sentence to be about
    follows: bool = True  # the sentence before this one is still there
    told: set[str] = field(default_factory=set)  # the facts it retold
    backed: int = 0
    named: bool = False

    def read(self, raw: str) -> str:
        """The sentence as it is printed, or nothing."""
        there, leans = _THERE.search(raw) is not None, _LEANING.match(raw) is not None
        if _COURTESY.search(raw) or (leans and not self.follows) or (there and self.place is None):
            return self._drop(raw, "it leans on a sentence that is gone" if leans or there else "")
        sources = _sources(raw, self.known, self.place if there else None)
        if leans and not there:  # "This cut costs" says the work just told did it, so that fact has to say so
            sources = [source for source in sources if self.told.issuperset(source.lines)]
        sentence, problem = _keep(self.voice(raw), sources, self.known)
        if problem:
            return self._drop(raw, problem)
        owned = _named_in(sentence, self.known)
        return self._print(sentence, owned) if self._follow(sentence, owned, there) else ""

    def _drop(self, raw: str, reason: str) -> str:
        if reason:
            self.removed.append(f'"{raw[:160]}": {reason}')
        self.place, self.follows = None, False
        return ""

    def _follow(self, sentence: str, owned: Sequence[Entry], there: bool) -> bool:
        """Note what the next sentence can lean on. True when this one says anything new."""
        if owned:
            self.place = owned[0] if len(owned) == 1 else None
        elif self.place and not there and not _backed_by(self.place, sentence, self.known):
            self.place = None
        self.told = {line for entry in self.known.entries for line in entry.lines if _covers(sentence, line)}
        key = frozenset(_content(sentence).values())
        if key in self.seen or (self.told and self.told <= self.said):
            return False
        self.seen.add(key)
        self.said |= self.told
        self.follows = True
        return True

    def _print(self, sentence: str, owned: Sequence[Entry]) -> str:
        """Count the sentence. A letter's gets its employer or project in front when it names none."""
        if self.voice is first_person and not owned and (owner := _owner(sentence, self.known)):
            owned, self.place = [owner], owner
            sentence = sentence if self.shown == owner.owner else _placed(sentence, owner)
        names = {entry.owner for entry in owned}
        self.shown = names.pop() if len(names) == 1 else self.shown
        if any(entry.owner and not self.told.isdisjoint(entry.lines) for entry in self.known.entries):
            self.backed += 1
            self.named = self.named or bool(owned)
        return sentence


def check_prose(text: str, known: Grounding, *, voice: Callable[[str], str] = str) -> Checked:
    """The supported sentences of a summary or letter, by paragraph; nothing is said twice."""
    reading = _Reading(known, voice)
    paragraphs = [sentences(plain(paragraph)) for paragraph in re.split(r"\n\s*\n", text)]
    printed = [tuple(filter(None, map(reading.read, paragraph))) for paragraph in paragraphs]
    return Checked(tuple(filter(None, printed)), tuple(reading.removed[:_REASONS_SHOWN]), reading.backed, reading.named)


def _backed_by(entry: Entry, sentence: str, known: Grounding) -> str:
    """As much of the sentence as this job or project says."""
    return _keep(sentence, _sources(sentence, known, entry), known)[0]


def _owner(sentence: str, known: Grounding) -> Entry | None:
    """The one employer or project whose facts say all of a sentence, when no other's do."""
    owned = (entry for entry in known.entries if entry.owner and _OPENING.match(sentence))
    owners = [entry for entry in owned if _backed_by(entry, sentence, known) == sentence]
    return owners[0] if len(owners) == 1 else None


def _placed(sentence: str, owner: Entry) -> str:
    if founded := re.match(r"I (?:co-)?founded (?=an? )", sentence):  # not "At Acme, I founded a startup"
        return f"{founded[0]}{owner.owner}, {sentence[founded.end() :]}"
    where = f"at {owner.owner}" if owner.title else f"in my project {owner.owner.split(' — ')[0]}"
    when, who = _OPENING.findall(sentence)[0]
    start = when + where if when and not owner.present else where[0].upper() + where[1:]
    return f"{start}, {'I' if who == 'I' else 'my'}{sentence[len(when + who) :]}"


def first_person(sentence: str) -> str:
    """A letter speaks as "I"; a sentence written like a résumé line gets its subject."""
    return f"I {sentence[0].lower()}{sentence[1:]}" if _PAST.match(sentence) else sentence


def letter_text(body: Checked, *, title: str, company: str) -> str:
    """The checked paragraphs between the opening and closing that code writes."""
    opening = f"I am applying for the {plain(title)} role at {plain(company)}."
    closing = f"I would welcome the chance to talk about the role and what the team at {plain(company)} needs."
    said = "\n\n".join(" ".join(paragraph) for paragraph in body.lines)
    said = re.sub(r"\A([^.]*\bI) also ", r"\1 ", said)  # nothing is said before the first sentence
    return "\n\n".join(filter(None, (opening, said, closing)))
