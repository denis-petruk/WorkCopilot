"""The letter gate accepts a full four-paragraph letter up to 400 words and still flags anything outside 90-400.

Regression: a grounded 4-paragraph letter of 369 words parked the posting before the form (``DOCS:letter_length``)
while a 198-word single-paragraph letter passed; the owner prefers the fuller letter.
"""

from __future__ import annotations

import io
from datetime import date

import pytest
from pypdf import PdfReader

from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf
from job_automation.infrastructure.llm.tailoring import _LETTER_RULES
from job_automation.tailoring.domain.documents import Grounding, check

_COMPANY = "Harbor"
_GROUNDING = Grounding("", frozenset(), (), (), _COMPANY)
_RESUME = "# Pat Doe\npat@example.com | 555-0100 | Harbor City, HC\n\n## Summary\nSynthetic engineer."


def _letter(words: int) -> str:
    """Four paragraphs of plain synthetic prose, exactly ``words`` words, the company in the first and last."""
    base, extra = divmod(words, 4)
    paragraphs = []
    for index in range(4):
        size = base + (1 if index < extra else 0)
        head = [_COMPANY] if index in (0, 3) else []
        body = ["steady"] * (size - len(head) - 1)
        paragraphs.append(" ".join([*head, *body, "work."]))
    text = "\n\n".join(paragraphs)
    assert len(text.split()) == words
    return text


@pytest.mark.parametrize(
    ("words", "flagged"),
    [(89, True), (90, False), (369, False), (400, False), (401, True)],
)
def test_letter_length_flag_uses_the_90_to_400_range(words: int, flagged: bool) -> None:
    flags = check(_letter(words), kind="letter", grounding=_GROUNDING)
    assert ("letter_length" in flags) is flagged
    assert "letter_shape" not in flags


def test_writer_prompt_asks_for_the_body_only_within_the_same_range() -> None:
    assert "3 short paragraphs" in _LETTER_RULES and "90-400 words" in _LETTER_RULES
    assert "write neither" in _LETTER_RULES  # code writes the opening and closing lines


def test_a_400_word_letter_still_renders_on_one_page() -> None:
    data = render_letter_pdf(_letter(400), _RESUME, company=_COMPANY, role="Engineer", today=date(2026, 12, 18))
    assert len(PdfReader(io.BytesIO(data)).pages) == 1
