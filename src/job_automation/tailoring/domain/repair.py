"""Deterministic repair of writer text. Code writes the letter's opening and closing, keeps each fact once and
drops what a gate rule rejects. Nothing is invented: the only text added is those two courtesy sentences and,
for a letter that is real but short, confirmed facts in the candidate's own words."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Final

from job_automation.tailoring.domain.documents import (
    LETTER_WORDS,
    Grounding,
    TailoringFacts,
    covers,
    drop_unsupported,
    sentence_flags,
    stems,
    trim_unsupported_tail,
)

_BODY_FLOOR: Final = 40  # fewer words of its own and the model did not write a letter: leave it for the gate
_BUDGET: Final = 320  # words a recruiter will read; the gate's ceiling is higher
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
_PAST: Final = re.compile(r"^(?:[A-Z][a-z]+ed|Built|Grew|Wrote|Ran|Led|Cut|Made|Set|Took|Drove|Won|Taught)\b")
_DATED: Final = re.compile(r"^(?P<name>.*?)\s*\(\d{4}(?:-\d{2}){0,2}\)$")  # a finished, not "expected", credential


_BOAST: Final = re.compile(r"\bproven\b|\btrack record\b", re.IGNORECASE)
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
    flags: list[str] = []
    seen: list[frozenset[str]] = []
    said: set[int] = set()  # indexes of facts already stated
    body: list[list[str]] = []
    for paragraph in _PARAGRAPHS.split(text):
        kept: list[str] = []
        for raw in _SENTENCES.split(paragraph.strip()):
            if not raw or _APPLYING.search(raw) or _INVITING.search(raw):
                continue
            sentence = trim_unsupported_tail(_TAIL.sub("", raw), grounding.allowed)
            if _PAST.match(sentence):  # résumé-bullet voice
                sentence = f"I {sentence[0].lower()}{sentence[1:]}"
            claims, rejected = sentence_flags(sentence, grounding)
            flags.extend(claims)
            if rejected or any(p.search(sentence) for p in _UNWANTED):
                continue
            key = stems(sentence)
            about = {i for i, fact in enumerate(facts) if covers(sentence, fact)}
            if any(_same(key, other) for other in seen) or (about and about <= said):
                continue
            seen.append(key)
            said |= about
            kept.append(sentence)
        if kept:
            body.append(kept)
    if _words(body) < _BODY_FLOOR:
        return drop_unsupported(text, grounding)

    opening = f"I am applying for the {title} role at {company}."
    closing = f"I would welcome a conversation about how this experience could be useful at {company}."
    room = len(opening.split()) + len(closing.split())
    body = _without_puffery(body, _BODY_FLOOR)
    extra: list[str] = []
    for position in evidence.positions:
        for highlight in position.highlights:
            if room + _words(body) + _words([extra]) >= LETTER_WORDS[0]:
                break
            index = facts.index(highlight)
            if index in said or not _PAST.match(highlight):
                continue
            line = f"At {position.company}, I also {highlight[0].lower()}{highlight[1:].rstrip('.')}."
            if not sentence_flags(line, grounding)[1]:
                said.add(index)
                extra.append(line)
    for line in _other_facts(evidence, said, facts, body):
        if room + _words(body) + _words([extra]) >= LETTER_WORDS[0]:
            break
        if not sentence_flags(line, grounding)[1]:
            extra.append(line)
    if extra:
        body.append(extra)
    while room + _words(body) > _BUDGET and _words(body) > len(body[-1][-1].split()):
        body[-1].pop()
        if not body[-1]:
            body.pop()
    body = _three(body)
    paragraphs = [" ".join(p) for p in body]
    paragraphs[0] = f"{opening} {paragraphs[0]}"
    return "\n\n".join((*paragraphs, closing)), tuple(dict.fromkeys(flags))


def _other_facts(
    evidence: TailoringFacts, said: set[int], facts: tuple[str, ...], body: list[list[str]]
) -> Iterable[str]:
    """Confirmed projects and skills not yet mentioned, for a letter whose job facts are all on the page."""
    for project in evidence.projects:
        for highlight in project.highlights:
            if facts.index(highlight) not in said and highlight.startswith(("A ", "An ")):
                line = f"{highlight[0].lower()}{highlight[1:].rstrip('.')}"
                yield f"My own project, {project.name}, is {line}."
    # A word of the candidate's own job title ("Marketing") reads oddly listed as a skill.
    written = stems(" ".join((*(s for p in body for s in p), *(p.title for p in evidence.positions))))
    other = [skill for skill in evidence.skills if not stems(skill) <= written][:4]
    if other:
        listed = " and ".join(filter(None, (", ".join(other[:-1]), other[-1])))
        yield f"My other skills include {listed}."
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
    printed = [stems(b) for b in bullets]
    for text in (summary, fallback):
        kept: list[str] = []
        for raw in _SENTENCES.split(" ".join(text.split())):
            if not raw or _APPLYING.search(raw) or _INVITING.search(raw):
                continue
            sentence = _FIRST_PERSON.sub("", trim_unsupported_tail(_TAIL.sub("", raw), grounding.allowed))
            sentence = sentence[:1].upper() + sentence[1:]
            rejected = sentence_flags(sentence, grounding)[1] or _BOAST.search(sentence)
            if rejected or any(p.search(sentence) for p in _UNWANTED):
                continue
            words = stems(sentence)
            if sentence not in kept and not any(10 * len(words & b) >= 7 * len(words) for b in printed):
                kept.append(sentence)
        if kept:
            return " ".join(kept[:3])
    return ""
