"""Option matching for a form's choices. Pure functions: no I/O."""

from __future__ import annotations

from collections.abc import Sequence


def _normal(text: str) -> str:
    return " ".join(text.split()).casefold()


def match_option(value: str, options: Sequence[str]) -> str | None:
    """Normalized exact match, else a unique normalized prefix. Never fuzzy."""
    wanted = _normal(value)
    if not wanted:
        return None
    for option in options:
        if _normal(option) == wanted:
            return option
    hits = [option for option in options if _normal(option).startswith(wanted)]
    return hits[0] if len(hits) == 1 else None
