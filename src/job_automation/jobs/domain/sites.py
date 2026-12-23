"""Where an apply URL leads. Matches the exact host or a "." suffix of the hostname only, never the path or
query, so a spoofed host cannot pass for Greenhouse."""

from __future__ import annotations

from typing import Final, Literal, NamedTuple
from urllib.parse import urlsplit

SiteKind = Literal["greenhouse", "external", "unknown"]
_GREENHOUSE: Final = ("greenhouse.io", "grnh.se")


class FormSite(NamedTuple):
    kind: SiteKind
    host: str  # lowercased hostname, "" when unknown

    def label(self) -> str:
        return f"external:{self.host}" if self.kind == "external" else self.kind


def form_site(url: str | None) -> FormSite:
    try:
        host = (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        host = ""
    if not host:
        return FormSite("unknown", "")
    greenhouse = any(host == suffix or host.endswith("." + suffix) for suffix in _GREENHOUSE)
    return FormSite("greenhouse" if greenhouse else "external", host)
