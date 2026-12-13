"""Plain text from untrusted HTML or markup: hidden blocks dropped, tags and control characters removed."""

from __future__ import annotations

import html
import re

CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_HIDDEN_OPEN = re.compile(r"<\s*(script|style)\b[^<>]*>", re.IGNORECASE)
_HIDDEN_CLOSE = {
    "script": re.compile(r"<\s*/\s*script\s*>", re.IGNORECASE),
    "style": re.compile(r"<\s*/\s*style\s*>", re.IGNORECASE),
}
_BREAK_TAG = re.compile(r"<\s*/?\s*(?:br|p|div|tr|h[1-6]|ul|ol)\b[^<>]*>", re.IGNORECASE)
_LIST_TAG = re.compile(r"<\s*li\b[^<>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^<>]+>")
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]{0,512})\]\(([^()\s]{0,2048})\)")


def _strip_hidden_blocks(raw: str) -> str:
    """Remove script/style blocks in O(n) time, failing closed on unclosed tags."""
    pieces: list[str] = []
    pos = 0
    while pos < len(raw):
        opening = _HIDDEN_OPEN.search(raw, pos)
        if opening is None:
            pieces.append(raw[pos:])
            break
        pieces.append(raw[pos : opening.start()])
        pieces.append(" ")
        tag = opening.group(1).casefold()
        closing = _HIDDEN_CLOSE[tag].search(raw, opening.end())
        if closing is None:
            break
        pos = closing.end()
    return "".join(pieces)


def plain_text(raw: str) -> str:
    value = _strip_hidden_blocks(raw)
    if _HTML_TAG.search(value):
        value = " ".join(value.split())
    value = _LIST_TAG.sub("\n- ", value)
    value = _BREAK_TAG.sub("\n", value)
    value = _MARKDOWN_LINK.sub(lambda match: match.group(1), value)
    value = _HTML_TAG.sub(" ", value)
    value = html.unescape(value).replace("\r\n", "\n").replace("\r", "\n")
    value = CONTROL_CHARS.sub("", value)
    return "\n".join(" ".join(line.split()) for line in value.split("\n")).strip()
