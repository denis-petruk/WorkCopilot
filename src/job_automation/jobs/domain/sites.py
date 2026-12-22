"""Form site classification from the apply URL (stage-35 S1, D1/D12, Threat 1).

Pure and stdlib only. Matches exact host or "." + suffix on the URL hostname only,
never on path or query, so a spoofed host cannot pick an ATS kind.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final, Literal, NamedTuple, get_args
from urllib.parse import urlsplit

SiteKind = Literal[
    "greenhouse",
    "lever",
    "ashby",
    "workday",
    "smartrecruiters",
    "indeed",
    "ats",
    "external",
    "unknown",
]

SITE_SUFFIXES: Final[Mapping[str, SiteKind]] = MappingProxyType(
    {
        "greenhouse.io": "greenhouse",
        "grnh.se": "greenhouse",
        "lever.co": "lever",
        "ashbyhq.com": "ashby",
        "myworkdayjobs.com": "workday",
        "smartrecruiters.com": "smartrecruiters",
        "indeed.com": "indeed",
        "icims.com": "ats",
        "bamboohr.com": "ats",
        "dayforcehcm.com": "ats",
        "workable.com": "ats",
        "sapsf.eu": "ats",
        "oraclecloud.com": "ats",
        "applytojobs.ca": "ats",
        "recruiterbox.com": "ats",
    }
)

# Kinds a site filter may name (external, unknown and ats are not filter targets).
_FILTERABLE: Final[frozenset[str]] = frozenset(SITE_SUFFIXES.values()) - {"ats"}


class FormSiteConfigError(ValueError):
    code: Literal["config:form_site_invalid"] = "config:form_site_invalid"


class FormSite(NamedTuple):
    kind: SiteKind
    host: str  # lowercased hostname, "" when unknown

    def label(self) -> str:
        if self.kind == "external":
            return f"external:{self.host}"
        return self.kind


_UNKNOWN: Final[FormSite] = FormSite(kind="unknown", host="")


def _hostname(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def form_site(url: str | None) -> FormSite:
    if not url:
        return _UNKNOWN
    host = _hostname(url)
    if not host:
        return _UNKNOWN
    for suffix, kind in SITE_SUFFIXES.items():
        if host == suffix or host.endswith("." + suffix):
            return FormSite(kind=kind, host=host)
    return FormSite(kind="external", host=host)


def parse_form_sites(raw: str | Sequence[str] | None) -> frozenset[SiteKind] | None:
    """Parse a site filter. None or empty means no filter. Unknown kinds raise."""
    if raw is None:
        return None
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    kinds = {item.strip().lower() for item in items if item.strip()}
    if not kinds:
        return None
    invalid = sorted(kinds - _FILTERABLE)
    if invalid:
        raise FormSiteConfigError(
            f"unknown form site kind(s): {', '.join(invalid)}"
        )
    return frozenset(kind for kind in get_args(SiteKind) if kind in kinds)
