"""Where an apply URL leads. Matches the exact host or a "." suffix of the hostname only, never the path or
query, so a spoofed host cannot pass for Greenhouse."""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

_GREENHOUSE: Final = ("greenhouse.io", "grnh.se")


def form_site(url: str | None) -> str:
    """``greenhouse``, ``external:<host>`` or ``unknown``."""
    try:
        host = (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        host = ""
    if not host:
        return "unknown"
    greenhouse = any(host == suffix or host.endswith("." + suffix) for suffix in _GREENHOUSE)
    return "greenhouse" if greenhouse else f"external:{host}"
