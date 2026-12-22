"""Run graph state and pure routing edges (D1, D4, D11, D12).

Stdlib plus the jobs domain types only: no langgraph, no LLM adapter, no I/O.
Every edge reads the state and returns a node name; it never mutates the state.
Unknown or missing values fail closed: they route to ``report`` or ``record``, never to a submit.
"""

from __future__ import annotations

import operator
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Final, Literal, NamedTuple, NotRequired, TypedDict

from job_automation.jobs.domain.models import SkipReason

GRAPH_VERSION: Final[int] = 5  # S35 D14: form_sites and no_submit in RunState (P3: resolve phase, D12, D21)
LABEL_MAX: Final[int] = 200
MAX_REVISIONS: Final[int] = 3  # doc revise cap and final-review changes cap (D26); then parked REVIEW_LIMIT

Route = Literal["proceed", "duplicate", "applied", "parked", "retry", "reevaluate"] | SkipReason


class DocRef(TypedDict):
    job_key: str
    kind: Literal["resume", "letter", "writer_raw"]
    revision: int
    sha256: str
    relpath: str


class ArtifactRef(TypedDict):
    relpath: str
    sha256: str


class FormCursorState(TypedDict):
    page_index: int
    filled_pages: list[int]
    phase: Literal["open", "filling", "captcha", "review", "submitting"]
    captcha_deadline: str | None  # UTC Z


class PostingState(TypedDict):
    job_key: str
    identity: str
    employer: str
    route: Route
    reason: str | None
    detail: str | None
    score: list[float] | None
    artifacts: dict[str, ArtifactRef]


class OutcomeRow(TypedDict):
    job_key: str
    outcome: Literal["applied", "parked", "failed", "skipped", "cancelled", "outranked", "site_filtered"]
    reasons: list[str]
    original_reason: str | None
    step: str
    form_site: NotRequired[str]  # FormSite.label() at screening; absent = ""
    form_site_landed: NotRequired[str]  # FormSite.label() of the opened page; absent = ""


LoopStop = Literal["quota_met", "requests_exhausted", "no_more_results", "error"]


@dataclass(frozen=True)
class VersionStamp:
    """Versions a recorded outcome was decided with (D18); a changed stamp makes a skip re-evaluable (D17)."""

    extractor: str
    matcher: str
    catalog_rev: str
    profile_rev: str


@dataclass(frozen=True)
class SeenRecord:
    """Latest known outcome of one posting key, as read by precheck."""

    outcome: str
    reason: str | None
    stamp: VersionStamp | None
    retries: int
    docs: tuple[DocRef, ...]


# Skip reasons that depend on versions (D17); JD-availability skips never re-evaluate.
REEVALUABLE: Final[frozenset[str]] = frozenset(
    {
        "extraction_invalid", "hard_country", "hard_visa", "hard_clearance",
        "hard_years", "hard_degree", "skills_below_60", "no_required_skills",
    }
)


def is_reevaluable(reason: str | None) -> bool:
    return reason is not None and (reason in REEVALUABLE or reason.startswith("form:"))


def stamp_differs(old: VersionStamp | None, new: VersionStamp | None) -> bool:
    """Recorded stamp differs from current or is missing (legacy); unknown current versions never differ."""
    if new is None:
        return False
    return old is None or old != new


class PrecheckResult(NamedTuple):
    route: Route
    original_reason: str | None  # the recorded skip reason, shown for ``duplicate``


@dataclass(frozen=True)
class OutcomeRecord:
    """One outcome row to append for a posting in a run."""

    outcome: str
    reason: str | None
    detail: str | None
    stamp: VersionStamp | None
    documents: tuple[DocRef, ...]
    artifact_dir: str | None


@dataclass(frozen=True)
class ParkedRecord:
    """A parked posting offered to resolve; resumable only when its documents are recorded."""

    job_key: str
    reason: str | None
    resumable: bool
    documents: tuple[DocRef, ...]
    employer: str = ""


class RunState(TypedDict):
    graph_version: int
    run_id: str
    page_offset: int
    requests_used: int
    batch_ref: ArtifactRef | None
    batch: list[str]
    batch_index: int
    postings: dict[str, PostingState]
    ranked: list[str]
    tailored_count: int
    current: str | None
    gate: Literal["passed", "revised", "parked"] | None
    hard_flags: list[str]
    docs: dict[str, list[DocRef]]
    cursor: FormCursorState | None
    review_rounds: int
    doc_revisions: int
    last_decision: str | None
    resolve_queue: list[str]
    resolve_mode: Literal["off", "select", "ask_current", "done"]
    outcomes: Annotated[list[OutcomeRow], operator.add]
    calls: int
    stopped: str | None
    error: str | None
    interactive: bool  # an interrupt handler and the form step API are configured (P2); absent = False
    run_max_postings: int  # tailored postings per run (P3, D19); absent = 1
    resolve_rounds: int  # question rounds of the posting being resolved (P3, D21); absent = 0
    form_sites: NotRequired[list[str] | None]  # S35 D1/D4: site kinds to keep; absent or None = no filter
    no_submit: NotRequired[bool]  # S35 D14: short-circuit before SubmitLedger.reserve; absent = False
    requests_left: NotRequired[int]  # S41 D1: page requests left after the last record; absent = 0 (fail closed)


def loop_continues(filled: int, cap: int, requests_left: int, eof: bool) -> bool:
    """S41 D1: the loop pages on while the quota is open, the request budget is left and results remain.

    A park still uses a slot (the record node counts it, S35 D5), so ``filled`` includes parked postings.
    """
    return filled < cap and requests_left > 0 and not eof


def loop_stop_reason(*, filled: int, cap: int, requests_left: int, eof: bool, error: bool) -> LoopStop | None:
    """S41 D6: the cause the ranked loop ended, checked as quota_met, requests_exhausted, no_more_results, error.

    ``None`` means the loop continues.
    """
    if filled >= cap:
        return "quota_met"
    if requests_left <= 0:
        return "requests_exhausted"
    if eof:
        return "no_more_results"
    if error:
        return "error"
    return None


def route_after_fetch(state: RunState) -> Literal["score_posting", "report", "resolve"]:
    if state["stopped"] is None and state["resolve_mode"] == "select":  # S41: the pages are spent, resolve opens
        return "resolve"
    if state["stopped"] is not None or state["batch_index"] >= len(state["batch"]):
        return "report"
    return "score_posting"


def route_after_score(state: RunState) -> Literal["score_posting", "fetch_page", "rank", "report"]:
    if state["stopped"] is not None:
        return "report"
    if state["batch_index"] < len(state["batch"]):
        return "score_posting"
    if state["ranked"]:
        return "rank"
    # No posting of this batch passed: the next page is fetched. The fetch node itself
    # stops the run when the request budget is spent.
    return "fetch_page"


def route_after_tailor(state: RunState) -> Literal["form", "doc_review", "record", "report"]:
    """Proceed -> the interrupt flow when the run has interactive interrupts, else the legacy ``form`` callback.

    A gate-parked posting goes to ``record`` (D15, D19: the next ranked posting follows); anything else unknown stops.
    """
    current = state["current"]
    if state["stopped"] is not None or current is None:
        return "report"
    posting = state["postings"].get(current)
    if posting is not None and posting["route"] == "parked":
        return "record"
    if posting is None or posting["route"] != "proceed":
        return "report"
    return "doc_review" if state.get("interactive", False) else "form"


def route_after_form(state: RunState) -> Literal["report", "record"]:
    if state["last_decision"] == "cancelled":
        return "report"
    return "record"


def route_after_record(state: RunState) -> Literal["tailor", "fetch_page", "resolve", "report"]:
    """Next ranked posting while the tailored count is under the cap (D19); an empty ranked list pages on (S41 D1).

    EOF or a stop ends the run (D20).

    The record node opens the resolve phase (``select``) once the ranked loop is over, and a resolved
    posting returns to ``resolve`` for the next queued one (D21).
    """
    if state["stopped"] is not None or state["last_decision"] == "eof":
        return "report"
    if state["resolve_mode"] in ("select", "ask_current"):
        return "resolve"
    # S41 D1: queued postings of the fetched pages need no request; only a further page does
    cap, filled = state.get("run_max_postings", 1), state["tailored_count"]
    if state["current"] is not None and filled < cap:
        return "tailor"
    if loop_continues(filled, cap, state.get("requests_left", 0), eof=False):  # absent = 0: fail closed
        return "fetch_page"
    return "report"


def route_after_resolve(state: RunState) -> Literal["doc_review", "form_fill", "report"]:
    """A gate-parked posting goes back through its document review, a form-parked one reopens; else the run ends."""
    if state["stopped"] is not None or state["resolve_mode"] != "ask_current" or state["current"] is None:
        return "report"
    if state["last_decision"] == "answered":
        return "form_fill"  # the user's answers are saved: refill
    return "doc_review" if state["gate"] == "parked" else "form_fill"


def recursion_limit(max_requests: int, run_max_postings: int, *, batch_size: int = 10) -> int:
    """D11: one fetch and one score per posting in each batch, plus review and resolve steps."""
    return 4 + max_requests * (batch_size + 1) + run_max_postings * (4 + 2 * 3 + 3) + 10


def route_after_doc_review(state: RunState) -> Literal["doc_review", "form_fill", "record"]:
    decision = state["last_decision"]
    if decision == "approve":
        return "form_fill"
    if decision == "revise":
        return "doc_review" if state["doc_revisions"] < MAX_REVISIONS else "record"
    # cancel, eof, missing or unknown decisions: the posting is not submitted
    return "record"


def route_after_form_fill(
    state: RunState,
) -> Literal["captcha", "final_review", "submit", "record", "resolve"]:
    decision = state["last_decision"]
    if decision == "captcha":
        return "captcha"
    if decision == "review":
        return "final_review"
    if decision == "auto_submit":
        return "submit"
    if decision == "missing_fact" and state["resolve_mode"] == "ask_current":
        return "resolve"
    # parked, skipped, blocked, missing or unknown fill statuses are recorded, never submitted
    return "record"


def _deadline_passed(deadline: str) -> bool:
    try:
        parsed = datetime.strptime(deadline, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return True  # unreadable deadline fails closed
    return datetime.now(UTC) >= parsed


def route_after_captcha(state: RunState) -> Literal["form_fill", "record"]:
    if state["last_decision"] != "done":
        return "record"  # timeout, eof, missing or unknown: parked CAPTCHA_TIMEOUT or stopped
    cursor = state["cursor"]
    deadline = cursor["captcha_deadline"] if cursor is not None else None
    if deadline is None or _deadline_passed(deadline):
        return "record"
    return "form_fill"


def route_after_final_review(state: RunState) -> Literal["submit", "form_fill", "record"]:
    decision = state["last_decision"]
    if decision == "submit":
        return "submit"
    if decision == "changes":
        return "form_fill" if state["review_rounds"] < MAX_REVISIONS else "record"
    return "record"


def sanitize_label(text: str) -> str:
    """Strip control characters and cap at LABEL_MAX so labels are safe to persist and display."""
    kept = "".join(ch for ch in text if unicodedata.category(ch) != "Cc")
    return kept[:LABEL_MAX]


# Interrupt payloads and resume values (D27): JSON primitives only; no page HTML, no answers.


class CaptchaPayload(TypedDict):
    kind: Literal["captcha"]
    job_key: str
    host: str
    page_index: int
    deadline: str


class DocReviewPayload(TypedDict):
    kind: Literal["doc_review"]
    job_key: str
    employer: str
    gate: str
    flags: list[str]
    hints: list[str]
    documents: list[DocRef]
    revisions_used: int


class FinalReviewPayload(TypedDict):
    kind: Literal["final_review"]
    job_key: str
    pages: int
    unresolved_labels: list[str]
    round: int


class ParkedItem(TypedDict):
    job_key: str
    employer: str
    reasons: list[str]
    resumable: bool


class QuestionItem(TypedDict):
    id: str
    scope: str
    label: str
    choices: list[str]


class ResolveSelectPayload(TypedDict):
    kind: Literal["resolve_select"]
    parked: list[ParkedItem]


class ResolveAskPayload(TypedDict):
    kind: Literal["resolve_ask"]
    questions: list[QuestionItem]


class SelectDecision(TypedDict):
    finish: list[str]
    close: list[str]


class AnsweredIds(TypedDict):
    answered: list[str]  # the answers themselves are saved by the driver, never in resume values


InterruptPayload = CaptchaPayload | DocReviewPayload | FinalReviewPayload | ResolveSelectPayload | ResolveAskPayload
ResumeValue = (
    Literal["done", "timeout", "approve", "revise", "skip", "cancel", "changes", "submit", "eof"]
    | SelectDecision
    | AnsweredIds
)
