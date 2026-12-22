"""Jobs the run set aside, in plain words, and what the owner can do about them.

Used by `auto` (to ask about a submit nobody confirmed, and about a repost) and by the local page.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from job_automation.entrypoints.bootstrap import build_posting_history
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.domain.fill import question_text
from job_automation.infrastructure.storage.outcome_repo import REOPENED, SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.domain.models import Job
from job_automation.jobs.domain.policies import PostingPrint, place_of, posting_print, same_application
from job_automation.orchestration.run_edges import OutcomeRecord, SeenRecord

UNCONFIRMED: Final = "SUBMIT_UNCONFIRMED"
_ASK_SUBMITTED: Final = (UNCONFIRMED, "NOT_SUBMITTED")
_WHY: Final = {
    UNCONFIRMED: "It was handed to you, and it is not known whether you submitted it.",
    "NOT_SUBMITTED": "You said you did not submit it.",
    "OWNER_SKIPPED": "You skipped it.",
    "CLOSED": "You closed it.",
    "CAPTCHA_TIMEOUT": "A CAPTCHA was not completed.",
    "RETRY_LIMIT": "It failed several times.",
    "REVIEW_LIMIT": "It was rewritten as many times as is allowed.",
    "REPEAT_APPLICATION": "It looks like a job you already applied to.",
}


@dataclass(frozen=True, slots=True)
class SetAside:
    id: str
    title: str
    company: str
    url: str
    why: str
    ask_submitted: bool  # it may have been submitted: "I submitted it" is offered as well


Known = tuple[PostingPrint, str]  # what the posting was, and its link


def _open(settings: AppSettings) -> tuple[SQLiteOutcomeStore, Callable[[str], Known | None]]:
    database = SQLiteDatabase(settings.app_data_root / "application.db")
    database.apply_migrations()
    store = SQLiteOutcomeStore(database, applied_identity=lambda _: False)
    prints = store.prints()
    folders = build_posting_history(database, settings.app_data_root / "output")

    def known(key: str) -> Known | None:
        if key in prints:
            return prints[key]
        facts = folders(key)  # recorded before the database kept this: read the run folder, if it is still there
        if not facts:
            return None
        company, title, location, text = (facts.get(name, "") for name in ("company", "title", "location", "text"))
        return posting_print(company, title, location, text), facts.get("url", "")

    return store, known


def _named(found: Known | None) -> Mapping[str, str]:
    if found is None:
        return {}
    seen, url = found
    return {"company": seen.company, "title": seen.title, "location": seen.location, "url": url}


def _id(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def _why(reason: str) -> str:
    if reason.startswith("MISSING:"):  # a question may hold commas of its own
        label = question_text(reason.removeprefix("MISSING:").split(",MISSING:")[0])
        return f"The form needs an answer only you can give: {label}"
    first = reason.split(",")[0]
    if first.startswith("DOCS:"):
        return "The documents did not pass their checks."
    return _WHY.get(first, f"The form could not be completed ({first or 'no reason recorded'}).")


def _listed(seen: SeenRecord) -> bool:
    return seen.outcome == "parked" or (seen.outcome == "skipped" and seen.reason in ("OWNER_SKIPPED", "CLOSED"))


def set_aside(settings: AppSettings) -> list[SetAside]:
    store, history = _open(settings)
    entries = []
    for key, seen in store.latest().items():
        if _listed(seen):
            facts, reason = _named(history(key)), seen.reason or ""
            entries.append(SetAside(
                _id(key), facts.get("title") or "A job", facts.get("company", ""), facts.get("url", ""),
                _why(reason), reason.startswith(_ASK_SUBMITTED),
            ))  # fmt: skip
    return entries


def _write(settings: AppSettings, key: str, outcome: Literal["applied", "failed"], reason: str) -> None:
    store, _ = _open(settings)
    run = f"owner-{datetime.now(UTC).isoformat()}"
    store.record(run, key, OutcomeRecord(outcome, reason, None, None, (), None))


def record_submitted(settings: AppSettings, key: str) -> None:
    """The owner says this application was sent: it is never offered again."""
    _write(settings, key, "applied", "OWNER_CONFIRMED")


def reopen(settings: AppSettings, key: str) -> None:
    """Offer the posting again on the next search, with a fresh review and form."""
    _write(settings, key, "failed", REOPENED)


def act(settings: AppSettings, entry_id: str, action: str) -> None:
    """``again`` or ``submitted`` on one listed job; anything else, or an unlisted job, raises ``KeyError``."""
    store, _ = _open(settings)
    keys = {_id(key): key for key, seen in store.latest().items() if _listed(seen)}
    {"again": reopen, "submitted": record_submitted}[action](settings, keys[entry_id])


def unconfirmed(settings: AppSettings) -> list[tuple[str, Mapping[str, str]]]:
    """Postings handed to the owner with no answer recorded."""
    store, history = _open(settings)
    return [
        (key, _named(history(key))) for key, seen in store.latest().items()
        if seen.outcome == "parked" and (seen.reason or "").startswith(UNCONFIRMED)
    ]  # fmt: skip


def repeat_of(settings: AppSettings, job: Job) -> Mapping[str, str] | None:
    """An earlier application (sent, or possibly sent) to what looks like the same job under another id."""
    if job.description is None:
        return None
    store, history = _open(settings)
    new = posting_print(job.posting.company, job.posting.title, place_of(job.posting), job.description.text)
    for key, seen in store.latest().items():
        if seen.outcome != "applied" and not (seen.reason or "").startswith(UNCONFIRMED):
            continue
        earlier = history(key)
        if earlier is not None and same_application(new, earlier[0]):
            return _named(earlier)
    return None


__all__ = ["SetAside", "act", "reopen", "record_submitted", "repeat_of", "set_aside", "unconfirmed"]
