"""Deterministic repair of writer text. Code writes the letter's opening and closing, keeps each fact once and
drops what a gate rule rejects. A sentence saying something no confirmed fact says is replaced by the fact it
restates, or dropped. Nothing is invented: the only text added is the courtesy sentences, "You ask for X:" before
the matching fact and, for a short letter, confirmed facts in the candidate's own words. The check reads words,
so a false sentence built wholly from profile words is not caught."""

from __future__ import annotations

import re
import zlib
from collections.abc import Iterable
from typing import Final

from job_automation.tailoring.domain.documents import (
    Grounding,
    TailoringFacts,
    covers,
    has_word,
    sentence_flags,
    separate_thousands,
    stems,
    trim_unsupported_tail,
    unconfirmed_words,
)

_BODY_FLOOR: Final = 40  # fewer words of its own and the model did not write a letter: leave it for the gate
_BUDGET: Final = 320  # words a recruiter will read; the gate's ceiling is higher
_FILL: Final = 100  # confirmed facts are added up to here; fewer is fine when the profile holds no more
_PARAGRAPHS: Final = re.compile(r"\n\s*\n")
_SENTENCES: Final = re.compile(r"(?<=[.!?])\s+")
_APPLYING: Final = re.compile(
    r"^(?:i am|i'm|i’m) (?:applying|writing|excited to apply|pleased to apply)\b|^i (?:wish|would like) to apply\b",
    re.IGNORECASE,
)
_INVITING: Final = re.compile(
    r"\b(?:i (?:would )?(?:welcome|look forward|am eager|am keen|would love|would be (?:glad|happy))|"
    r"look forward to|thank you for|(?:happy|available) to discuss)\b",
    re.IGNORECASE,
)
# Talk about the advert rather than the work.
_POSTING_TALK: Final = re.compile(
    r"\b(?:posting|job description|job advert|your requirements?|of this role|(?:the|this) role['’]s)\b",
    re.IGNORECASE,
)
# Right to work, visas and citizenship are legal answers: only the user and the confirmed profile state them.
_LEGAL: Final = re.compile(
    r"\b(?:authori[sz]ed to work|work authori[sz]ation|right to work|work permit|visa|sponsorship|citizen(?:ship)?|"
    r"permanent resident|legally (?:entitled|eligible|able))\b",
    re.IGNORECASE,
)
# ", demonstrating my ability to ..." says nothing a reader can check. A tail with a number in it is kept.
_TAIL: Final = re.compile(
    r",\s*(?:and\s+)?(?:(?:which|thereby|further|directly)\s+)*(?:demonstrat|showcas|highlight|reflect|underscor|"
    r"align|show|satisf|match|ensur|support)(?:es|s|ing|ed)?\b[^.!?\d]*(?=[.!?]$)",
    re.IGNORECASE,
)
# Sentences that only comment on or recite what was said. Dropped while the letter stays long enough.
_PUFFERY: Final = re.compile(
    r"^(?:(?:this|these|that|such)\b|i am (?:experienced|skilled|proficient|comfortable)\b|"
    r"i have (?:strong|hands-on|proven|solid)\b|i bring\b|my (?:background|work|technical|experience|skills)\b)",
    re.IGNORECASE,
)
# Where and how the candidate will work is for the form and the user, not the letter.
_ARRANGEMENT: Final = re.compile(
    r"\b(?:hybrid|on-?site|relocat\w*|commut\w*|(?:comfortable|willing|open|happy|ready|available) "
    r"(?:to work|working))\b",
    re.IGNORECASE,
)
_FIRST_PERSON: Final = re.compile(r"^I(?: have|['’]ve| also)? (?!am\b|will\b|can\b|would\b|bring\b)(?=\w)")
_I_AM: Final = re.compile(r"^(?:I am|I['’]m) (?:an? )?(?=\w)")
_ADDRESSED: Final = re.compile(r"\bI\b|\b(?i:my|me|you|your)\b")  # letter voice, not a résumé summary
_PAST: Final = re.compile(r"^(?:[A-Z][a-z]+ed|Built|Grew|Wrote|Ran|Led|Cut|Made|Set|Took|Drove|Won|Taught)\b")
_DATED: Final = re.compile(r"^(?P<name>.*?)\s*\(\d{4}(?:-\d{2}){0,2}\)$")  # a finished, not "expected", credential
_ASKED: Final = re.compile(r"^You (?:also )?ask for [^:]{1,60}: ")
_CLOSINGS: Final = (
    "I would welcome a conversation about how this experience could be useful at {company}.",
    "I would be glad to talk through any of this work with the team at {company}.",
    "I would be happy to answer questions about this experience and to hear what {company} needs.",
    "Thank you for reading. I would welcome the chance to discuss the role at {company}.",
)
_UNWANTED: Final = (_POSTING_TALK, _LEGAL, _ARRANGEMENT)


def _words(paragraphs: Iterable[Iterable[str]]) -> int:
    return sum(len(s.split()) for p in paragraphs for s in p)


def _same(a: frozenset[str], b: frozenset[str]) -> bool:
    return bool(a | b) and len(a & b) >= 0.8 * len(a | b)


def _known_facts(evidence: TailoringFacts) -> tuple[str, ...]:
    positions = (h for p in evidence.positions for h in p.highlights)
    return (*positions, *(h for p in evidence.projects for h in p.highlights))


def _model_sentence(raw: str, grounding: Grounding) -> str | None:
    """A writer sentence trimmed and put in letter voice; None for greetings and courtesies, which code writes."""
    raw = _ASKED.sub("", raw)
    if not raw or _APPLYING.search(raw) or _INVITING.search(raw):
        return None
    trimmed = trim_unsupported_tail(_TAIL.sub("", raw), grounding.allowed)
    if _PAST.match(trimmed):  # résumé-bullet voice
        trimmed = f"I {trimmed[0].lower()}{trimmed[1:]}"
    return trimmed


class _Body:
    """The letter's paragraphs as they are repaired: each fact and each way of saying a thing appears once."""

    def __init__(self, grounding: Grounding, evidence: TailoringFacts) -> None:
        company = grounding.company
        self.grounding, self.evidence = grounding, evidence
        self.facts = _known_facts(evidence)
        # What may stand beside a restated fact: where and as what, nothing about another piece of work.
        self.places = [company, *(w for p in evidence.positions for w in (p.title, p.company))]
        self.places += [p.name for p in evidence.projects]
        kin = " ".join(w for names in grounding.kin.values() for w in names)
        self.source = f"{grounding.allowed}\n{company}\n{kin}"
        self.flags: list[str] = []
        self.seen: list[frozenset[str]] = []
        self.said: set[int] = set()  # indexes of facts already stated
        self.paragraphs: list[list[str]] = []

    def add_paragraph(self, text: str) -> None:
        kept: list[str] = []
        for raw in _SENTENCES.split(text.strip()):
            if (sentence := _model_sentence(raw, self.grounding)) is None:
                continue
            for candidate in self._supported(sentence):
                self._keep(candidate, kept)
        if kept:
            self.paragraphs.append(kept)

    def _supported(self, sentence: str) -> tuple[str, ...]:
        """The sentence itself, the confirmed facts it was rewording, or nothing."""
        claims, rejected = sentence_flags(sentence, self.grounding)
        self.flags.extend(claims)
        fragment = len(sentence.split()) < 6 and sentence.startswith("My ")  # no verb: "My inventory app, Shelfwise."
        if fragment or any(p.search(sentence) for p in _UNWANTED):
            return ()
        told = {i for i, fact in enumerate(self.facts) if covers(sentence, fact)}
        own = " ".join((*(self.facts[i] for i in told), *self.places))
        stitched = bool(told) and bool(unconfirmed_words(sentence, own))  # another claim joined to a fact
        half_old = bool(told & self.said) and bool(told - self.said)  # keep only the new half
        if stitched or unconfirmed_words(sentence, self.source) or half_old:  # say what the profile says, or nothing
            return _restated(sentence, self.facts, self.evidence, self.said)
        return () if rejected else (sentence,)

    def _keep(self, sentence: str, kept: list[str]) -> None:
        key = stems(sentence)
        about = {i for i, fact in enumerate(self.facts) if covers(sentence, fact)}
        if any(_same(key, other) for other in self.seen) or (about and about <= self.said):
            return
        if sentence_flags(sentence, self.grounding)[1]:
            return
        self.seen.append(key)
        self.said |= about
        kept.append(sentence)

    def fill(self, room: int) -> None:
        """A short letter gets one more paragraph of confirmed facts; ``room`` is the framing's word count."""
        extra: list[str] = []  # read by _other_facts as it grows, so nothing is listed twice

        def short() -> bool:
            return room + _words(self.paragraphs) + _words([extra]) < _FILL

        for index, line in self._unsaid_work():
            if not short():
                break
            if not sentence_flags(line, self.grounding)[1]:
                self.said.add(index)
                extra.append(line)
        others = _other_facts(
            self.evidence, self.said, self.facts, [*self.paragraphs, extra], self.grounding.asks
        )  # fmt: skip
        for line in others:
            if not short():
                break
            if not sentence_flags(line, self.grounding)[1]:
                extra.append(line)
        if extra:
            self.paragraphs.append(extra)

    def _unsaid_work(self) -> Iterable[tuple[int, str]]:
        for position in self.evidence.positions:
            for highlight in position.highlights:
                index = self.facts.index(highlight)
                if index not in self.said and _PAST.match(highlight):
                    yield index, f"At {position.company}, I also {highlight[0].lower()}{highlight[1:].rstrip('.')}."


def _within_budget(body: list[list[str]], room: int) -> None:
    """Drop sentences from the end until the letter is short enough to be read."""
    while room + _words(body) > _BUDGET and _words(body) > len(body[-1][-1].split()):
        body[-1].pop()
        if not body[-1]:
            body.pop()


def assemble_letter(
    text: str, grounding: Grounding, evidence: TailoringFacts, *, title: str
) -> tuple[str, tuple[str, ...]]:
    """The letter as sent, and the claim flags of the sentences removed from it."""
    company = grounding.company
    body = _Body(grounding, evidence)
    for paragraph in _PARAGRAPHS.split(text):
        body.add_paragraph(paragraph)
    flags = tuple(dict.fromkeys(body.flags))
    drafted = body.paragraphs
    if not drafted or (not body.said and _words(drafted) < _BODY_FLOOR):  # no letter to frame: leave it to the gate
        return separate_thousands("\n\n".join(" ".join(p) for p in drafted)), flags

    opening = f"I am applying for the {title} role at {company}."
    form = zlib.crc32(f"{company}|{title}".encode()) % len(_CLOSINGS)  # same posting, same letter
    closing = _CLOSINGS[form].format(company=company)
    room = len(opening.split()) + len(closing.split())
    body.paragraphs = _without_puffery(body.paragraphs, _BODY_FLOOR)
    body.fill(room)
    _within_budget(body.paragraphs, room)
    named = _name_asks(_three(body.paragraphs), grounding.asks)
    paragraphs = [separate_thousands(" ".join(p)) for p in named]
    paragraphs[0] = f"{opening} {paragraphs[0]}"
    return "\n\n".join((*paragraphs, closing)), flags


def _restated(
    sentence: str, facts: tuple[str, ...], evidence: TailoringFacts, said: set[int]
) -> tuple[str, ...]:
    """The not yet told facts a sentence was rewording, in the candidate's own words."""
    out: list[str] = []
    for index, fact in enumerate(facts):
        if index in said or not covers(sentence, fact):
            continue
        if _PAST.match(fact):
            out.append(f"I {fact[0].lower()}{fact[1:].rstrip('.')}.")
        else:
            out.extend(
                _own_project(p.name, fact) for p in evidence.projects
                if fact in p.highlights and fact.startswith(("A ", "An "))
            )  # fmt: skip
    return tuple(out)


def _own_project(name: str, highlight: str) -> str:
    return f"My own project, {name}, is {highlight[0].lower()}{highlight[1:].rstrip('.')}."


def _name_asks(body: list[list[str]], asks: tuple[str, ...]) -> list[list[str]]:
    """Put "You ask for X:" before the first "I ..." sentence that shows X, for two requirements at most."""
    found: dict[tuple[int, int], str] = {}  # (paragraph, sentence) -> requirement it shows
    for ask in asks:
        if len(found) == 2:
            break
        spot = next(
            ((p, i) for p, paragraph in enumerate(body) for i, s in enumerate(paragraph)
             if (p, i) not in found and s.startswith(("I ", "At ", "In ")) and has_word(ask, s)), None
        )  # fmt: skip
        if spot is not None:
            found[spot] = ask
    for order, ((p, i), ask) in enumerate(sorted(found.items())):
        sentence = body[p][i]
        sentence = sentence if sentence.startswith("I ") else sentence[0].lower() + sentence[1:]
        body[p][i] = f"You {'also ' if order else ''}ask for {ask}: {sentence}"
    return body


def _other_facts(
    evidence: TailoringFacts, said: set[int], facts: tuple[str, ...], body: list[list[str]], asks: tuple[str, ...]
) -> Iterable[str]:
    """Confirmed projects and asked-for skills not yet mentioned, for a letter whose job facts are all on the page."""
    for project in evidence.projects:
        for highlight in project.highlights:
            if facts.index(highlight) not in said and highlight.startswith(("A ", "An ")):
                yield _own_project(project.name, highlight)
    # Only what the posting asks for adds anything; a word of the candidate's own job title reads oddly listed.
    written = stems(" ".join((*(s for p in body for s in p), *(p.title for p in evidence.positions))))
    asked = {a.casefold() for a in asks}
    other = [s for s in evidence.skills if s.casefold() in asked and not stems(s) <= written][:4]
    if other:
        listed = " and ".join(filter(None, (", ".join(other[:-1]), other[-1])))
        yield f"My skills also include {listed}."
    for row in evidence.education:
        if (done := _DATED.match(row)) and "expected" not in row:
            name = done["name"]
            yield f"My education includes {'an' if name[0] in 'AEIOU' else 'a'} {name}."


def _without_puffery(body: list[list[str]], floor: int) -> list[list[str]]:
    """Drop "This experience shows ..." sentences, shortest first, while the rest is still a letter."""
    empty = sorted(
        (s for p in body for s in p if _PUFFERY.match(s) and not any(c.isdigit() for c in s)), key=len
    )  # fmt: skip
    for sentence in empty:
        lean = [kept for p in body if (kept := [s for s in p if s != sentence])]
        if _words(lean) >= floor:
            body = lean
    return body


def _three(body: list[list[str]]) -> list[list[str]]:
    """Three body paragraphs when there are sentences enough for them."""
    if len(body) > 3:
        body = [*body[:2], [s for p in body[2:] for s in p]]
    while len(body) < 3:
        at = max(range(len(body)), key=lambda i: len(body[i]))
        if len(body[at]) < 2:
            break
        half = (len(body[at]) + 1) // 2
        body[at : at + 1] = [body[at][:half], body[at][half:]]
    return body


def _summary_voice(raw: str, grounding: Grounding) -> str:
    """Résumé voice: no first person and no unsupported tail."""
    sentence = _FIRST_PERSON.sub("", trim_unsupported_tail(_TAIL.sub("", raw), grounding.allowed))
    sentence = _I_AM.sub("", sentence)
    return sentence[:1].upper() + sentence[1:]


def _summary_sentences(
    text: str, grounding: Grounding, source: str, *, writer: bool
) -> Iterable[str]:
    """The supported sentences of ``text``. The writer's own text may not address the reader or name the company;
    the confirmed profile summary is the candidate's own voice."""
    company = grounding.company
    for raw in _SENTENCES.split(" ".join(text.split())):
        if not raw or _APPLYING.search(raw) or _INVITING.search(raw):
            continue
        sentence = _summary_voice(raw, grounding)
        if sentence_flags(sentence, grounding)[1]:
            continue
        if writer and (_ADDRESSED.search(sentence) or (company and has_word(company, sentence))):
            continue
        if not unconfirmed_words(sentence, source) and not any(p.search(sentence) for p in _UNWANTED):
            yield sentence


def _in_bullets(sentence: str, bullets: tuple[str, ...]) -> bool:
    words = stems(sentence)
    if any(10 * len(words & stems(b)) >= 7 * len(words) for b in bullets):
        return True
    return any(covers(sentence, b) for b in bullets)  # two bullets joined are still bullets


def repair_summary(summary: str, grounding: Grounding, *, fallback: str, bullets: Iterable[str] = ()) -> str:
    """Résumé voice, supported sentences that do not repeat a bullet. ``fallback`` is the confirmed profile
    summary."""
    bullets = tuple(bullets)
    source = f"{grounding.allowed}\n{fallback}"
    for text in (summary, fallback):
        kept: list[str] = []
        for sentence in _summary_sentences(text, grounding, source, writer=text is summary):
            if sentence not in kept and not _in_bullets(sentence, bullets):
                kept.append(sentence)
        if kept:
            return separate_thousands(" ".join(kept[:3]))
    return ""
