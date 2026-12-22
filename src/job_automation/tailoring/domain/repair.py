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


def assemble_letter(
    text: str, grounding: Grounding, evidence: TailoringFacts, *, title: str
) -> tuple[str, tuple[str, ...]]:
    """The letter as sent, and the claim flags of the sentences removed from it."""
    company = grounding.company
    facts = _known_facts(evidence) if evidence is not None else ()
    # What may stand beside a restated fact: where and as what, nothing about another piece of work.
    places = [company, *(w for p in evidence.positions for w in (p.title, p.company))] if evidence is not None else []
    places += [p.name for p in evidence.projects] if evidence is not None else []
    source = f"{grounding.allowed}\n{company}\n{' '.join(w for names in grounding.kin.values() for w in names)}"
    flags: list[str] = []
    seen: list[frozenset[str]] = []
    said: set[int] = set()  # indexes of facts already stated
    body: list[list[str]] = []
    for paragraph in _PARAGRAPHS.split(text):
        kept: list[str] = []
        for raw in _SENTENCES.split(paragraph.strip()):
            raw = _ASKED.sub("", raw)
            if not raw or _APPLYING.search(raw) or _INVITING.search(raw):
                continue
            trimmed = trim_unsupported_tail(_TAIL.sub("", raw), grounding.allowed)
            if _PAST.match(trimmed):  # résumé-bullet voice
                trimmed = f"I {trimmed[0].lower()}{trimmed[1:]}"
            claims, rejected = sentence_flags(trimmed, grounding)
            flags.extend(claims)
            if any(p.search(trimmed) for p in _UNWANTED) or (len(trimmed.split()) < 6 and trimmed.startswith("My ")):
                continue  # the second is a fragment with no verb: "My inventory app, Shelfwise."
            told = {i for i, fact in enumerate(facts) if covers(trimmed, fact)}
            own = " ".join((*(facts[i] for i in told), *places))
            stitched = bool(told) and bool(unconfirmed_words(trimmed, own))  # another claim joined to a fact
            if stitched or unconfirmed_words(trimmed, source):  # say what the profile says instead, or nothing
                candidates = _restated(trimmed, facts, evidence, said)
            elif told & said and told - said:  # half old news: keep only the new half
                candidates = _restated(trimmed, facts, evidence, said)
            else:
                candidates = () if rejected else (trimmed,)
            for sentence in candidates:
                key = stems(sentence)
                about = {i for i, fact in enumerate(facts) if covers(sentence, fact)}
                if any(_same(key, other) for other in seen) or (about and about <= said):
                    continue
                if sentence_flags(sentence, grounding)[1]:
                    continue
                seen.append(key)
                said |= about
                kept.append(sentence)
        if kept:
            body.append(kept)
    if not body or (not said and _words(body) < _BODY_FLOOR):  # no letter to frame: leave it to the gate
        return separate_thousands("\n\n".join(" ".join(p) for p in body)), tuple(dict.fromkeys(flags))

    opening = f"I am applying for the {title} role at {company}."
    form = zlib.crc32(f"{company}|{title}".encode()) % len(_CLOSINGS)  # same posting, same letter
    closing = _CLOSINGS[form].format(company=company)
    room = len(opening.split()) + len(closing.split())
    body = _without_puffery(body, _BODY_FLOOR)
    extra: list[str] = []  # read by _other_facts as it grows, so nothing is listed twice
    for position in evidence.positions:
        for highlight in position.highlights:
            if room + _words(body) + _words([extra]) >= _FILL:
                break
            index = facts.index(highlight)
            if index in said or not _PAST.match(highlight):
                continue
            line = f"At {position.company}, I also {highlight[0].lower()}{highlight[1:].rstrip('.')}."
            if not sentence_flags(line, grounding)[1]:
                said.add(index)
                extra.append(line)
    for line in _other_facts(evidence, said, facts, [*body, extra], grounding.asks):
        if room + _words(body) + _words([extra]) >= _FILL:
            break
        if not sentence_flags(line, grounding)[1]:
            extra.append(line)
    if extra:
        body.append(extra)
    while room + _words(body) > _BUDGET and _words(body) > len(body[-1][-1].split()):
        body[-1].pop()
        if not body[-1]:
            body.pop()
    body = _name_asks(_three(body), grounding.asks)
    paragraphs = [separate_thousands(" ".join(p)) for p in body]
    paragraphs[0] = f"{opening} {paragraphs[0]}"
    return "\n\n".join((*paragraphs, closing)), tuple(dict.fromkeys(flags))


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


def repair_summary(summary: str, grounding: Grounding, *, fallback: str, bullets: Iterable[str] = ()) -> str:
    """Résumé voice, supported sentences that do not repeat a bullet. ``fallback`` is the confirmed profile
    summary."""
    bullets = tuple(bullets)
    printed = [stems(b) for b in bullets]
    source = f"{grounding.allowed}\n{fallback}"
    for text in (summary, fallback):
        kept: list[str] = []
        for raw in _SENTENCES.split(" ".join(text.split())):
            if not raw or _APPLYING.search(raw) or _INVITING.search(raw):
                continue
            sentence = _FIRST_PERSON.sub("", trim_unsupported_tail(_TAIL.sub("", raw), grounding.allowed))
            sentence = _I_AM.sub("", sentence)
            sentence = sentence[:1].upper() + sentence[1:]
            rejected = sentence_flags(sentence, grounding)[1]
            if text is summary:  # the writer's text; the confirmed profile summary is the candidate's own voice
                company = grounding.company
                rejected = rejected or bool(_ADDRESSED.search(sentence) or (company and has_word(company, sentence)))
            if rejected or unconfirmed_words(sentence, source) or any(p.search(sentence) for p in _UNWANTED):
                continue
            words = stems(sentence)
            said = any(10 * len(words & b) >= 7 * len(words) for b in printed) or any(
                covers(sentence, b) for b in bullets  # two bullets joined are still bullets
            )
            if sentence not in kept and not said:
                kept.append(sentence)
        if kept:
            return separate_thousands(" ".join(kept[:3]))
    return ""
