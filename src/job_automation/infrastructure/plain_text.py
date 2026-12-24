"""Plain text from untrusted HTML or markup: hidden blocks dropped, tags and control characters removed."""

from __future__ import annotations

import html
import re

CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_HIDDEN = re.compile(  # with everything inside; an unclosed one hides the rest
    r"<\s*(script|style)\b[^<>]*>.*?(?:<\s*/\s*\1\s*>|\Z)", re.IGNORECASE | re.DOTALL
)
_BREAK_TAG = re.compile(r"<\s*/?\s*(?:br|p|div|tr|h[1-6]|ul|ol)\b[^<>]*>", re.IGNORECASE)
_LIST_TAG = re.compile(r"<\s*li\b[^<>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^<>]+>")
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]{0,512})\]\(([^()\s]{0,2048})\)")


def plain_text(raw: str) -> str:
    value = _HIDDEN.sub(" ", raw)
    if _HTML_TAG.search(value):
        value = " ".join(value.split())
    value = _LIST_TAG.sub("\n- ", value)
    value = _BREAK_TAG.sub("\n", value)
    value = _MARKDOWN_LINK.sub(lambda match: match.group(1), value)
    value = _HTML_TAG.sub(" ", value)
    value = html.unescape(value).replace("\r\n", "\n").replace("\r", "\n")
    value = CONTROL_CHARS.sub("", value)
    return "\n".join(" ".join(line.split()) for line in value.split("\n")).strip()
