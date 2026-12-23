"""What a run records about a posting, and which step follows which.

Pure: no LangGraph, no model adapter, no I/O. An edge reads the state and names the next node.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal, NamedTuple, TypedDict

from job_automation.jobs.domain.models import SkipReason
from job_automation.jobs.domain.policies import PostingPrint

GRAPH_VERSION: Final[int] = 6
MAX_REWRITES: Final[int] = 3  # rewrites the owner can ask for per job
UNCONFIRMED: Final = "SUBMIT_UNCONFIRMED"  # the owner had the form at Submit, and nobody knows whether it went

Route = Literal["proceed", "duplicate", "applied", "parked", "retry", "reevaluate"] | SkipReason


LoopStop = Literal["quota_met", "requests_exhausted", "no_more_results", "error"]


class DocRef(TypedDict):
    job_key: str
    kind: Literal["resume", "letter", "writer_raw"]
    revision: int
    sha256: str
    relpath: str


@dataclass(frozen=True)
class VersionStamp:
    """Versions a recorded outcome was decided with; a changed stamp makes some skips worth another look."""

    extractor: str
    matcher: str
    catalog_rev: str
    profile_rev: str


@dataclass(frozen=True)
class SeenRecord:
    """Latest known outcome of one posting key."""

    outcome: str
    reason: str | None
    stamp: VersionStamp | None
    retries: int
    docs: tuple[DocRef, ...]


# Skip reasons that depend on the profile or on this version of the app. "form:" and "docs:" ones do as well.
REEVALUABLE: Final[frozenset[str]] = frozenset(
    {
        "extraction_invalid", "hard_country", "hard_visa", "hard_clearance",
        "hard_years", "hard_degree", "skills_below_60", "no_required_skills",
    }
)


def is_reevaluable(reason: str | None) -> bool:
    return reason is not None and (reason in REEVALUABLE or reason.startswith(("form:", "docs:")))


def stamp_differs(old: VersionStamp | None, new: VersionStamp | None) -> bool:
    """Recorded stamp differs from current or is missing (legacy); unknown current versions never differ."""
    return new is not None and old != new


class PrecheckResult(NamedTuple):
    route: Route
    original_reason: str | None  # the recorded reason, for ``duplicate`` and ``parked``


def maybe_sent(seen: SeenRecord) -> bool:
    """The application went out, or it may have: neither it nor a repost of it is ever offered again."""
    return seen.outcome == "applied" or (seen.reason or "").startswith(UNCONFIRMED)


@dataclass(frozen=True)
class OutcomeRecord:
    """One outcome row to append for a posting in a run."""

    outcome: str
    reason: str | None
    detail: str | None
    stamp: VersionStamp | None
    documents: tuple[DocRef, ...]
    artifact_dir: str | None
    seen_as: PostingPrint | None = None  # kept so a repost is recognised after the run folders are gone
    url: str = ""


@dataclass(frozen=True)
class ParkedRecord:
    """A posting an earlier run left with the owner."""

    job_key: str
    reason: str | None
    resumable: bool
    documents: tuple[DocRef, ...]
    employer: str = ""


OutcomeStatus = Literal["applied", "parked", "failed", "skipped"]


class RunState(TypedDict):
    """Keys and small values only. Postings, documents and the open page stay in ``RunContext``."""

    queue: list[str]  # found, still to be matched
    ranked: list[str]  # matched, best first; the first one is being worked on
    answer: str | None  # what the owner said about the documents
    rewrites: int
    still_empty: list[str]  # fields of the open form only the owner can complete
    outcome: tuple[OutcomeStatus, str] | None  # set by the step that ends this job


def after_search(state: RunState) -> Literal["match", "__end__"]:
    return "match" if state["queue"] else "__end__"


def after_match(state: RunState) -> Literal["match", "write", "__end__"]:
    if state["queue"]:
        return "match"
    return "write" if state["ranked"] else "__end__"


def after_write(state: RunState) -> Literal["approve", "record"]:
    return "record" if state["outcome"] else "approve"


def after_approve(state: RunState) -> Literal["write", "fill", "record"]:
    if state["outcome"]:
        return "record"
    return "fill" if state["answer"] == "approve" else "write"


def after_fill(state: RunState) -> Literal["hand_over", "record"]:
    return "record" if state["outcome"] else "hand_over"


def after_record(state: RunState) -> Literal["write", "__end__"]:
    return "write" if state["ranked"] else "__end__"
