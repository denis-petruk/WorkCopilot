"""Prompt text helpers shared by the model adapters."""

from __future__ import annotations

import re

_TAGS = re.compile(r"<\s*/?\s*(untrusted_posting|facts|context|feedback|current|fields|gaps)\b[^<>]*>", re.IGNORECASE)


def tag(name: str, text: str) -> str:
    """Wrap text in a delimiter tag; tag lookalikes inside it are defused so it cannot close its own block."""
    return f"<{name}>\n{_TAGS.sub(lambda m: f'[{m.group(1)}]', text)}\n</{name}>"
