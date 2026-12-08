"""The submission gate: checked in Python at the click, fails closed, never visible to a model."""

from __future__ import annotations

from typing import Protocol

AUTOMATIC_NOTICE = (
    "Final submission review is OFF: applications are submitted automatically with no confirmation. "
    "Turn it back on to require approval for each posting."
)


class AttemptStore(Protocol):
    def final_review(self) -> bool: ...
    def set_final_review(self, enabled: bool) -> None: ...
    def begin_attempt(self, job_id: str) -> bool: ...
    def confirm_attempt(self, job_id: str) -> None: ...
    def attempt(self, job_id: str) -> str | None: ...


class SubmissionGate:
    def __init__(self, store: AttemptStore) -> None:
        self._store = store
        self._granted: set[str] = set()

    def reviewing(self) -> bool:
        return self._store.final_review()

    def set_review(self, enabled: bool) -> str:
        """Persist the choice. Off explains the consequence; on revokes automatic authorization at once."""
        self._store.set_final_review(enabled)
        return "" if enabled else AUTOMATIC_NOTICE

    def notice(self) -> str | None:
        """Shown at every search start while automatic authorization stands."""
        return None if self._store.final_review() else AUTOMATIC_NOTICE

    def grant(self, job_id: str) -> None:
        """ "Yes, submit": authorizes exactly one click for this posting."""
        self._granted.add(job_id)

    def dispatch(self, job_id: str) -> bool:
        """True only when authorized now and no attempt exists; the attempt is persisted before the caller clicks."""
        if self._store.final_review() and job_id not in self._granted:
            return False
        self._granted.discard(job_id)
        return self._store.begin_attempt(job_id)

    def confirm(self, job_id: str) -> None:
        self._store.confirm_attempt(job_id)

    def applied(self, job_id: str) -> bool:
        return self._store.attempt(job_id) == "applied"
