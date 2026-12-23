"""Private files for Stage 04: parked postings and the owner's saved answers."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from job_automation.forms.domain.fill import QUESTION_CUT, is_legal_fact, is_reusable
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.jobs.domain.policies import normalize_label
from job_automation.shared.errors import PathTraversalError, PersistenceError

_SAFE = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_SCOPE = "_scope"  # the file name is a hash, so the file says whose answers it holds


def _slug(scope: str) -> str:
    return hashlib.sha256(normalize_label(scope).encode()).hexdigest()[:32]


@dataclass
class _OnePosting:
    """Answers that are never written down: memory only, for the posting whose form is open."""

    job_id: str = ""
    answers: dict[tuple[str, str], str] = field(default_factory=dict)


# One per data folder: the owner's answer is saved through the resolver's instance and read through the form's.
_OPEN: dict[Path, _OnePosting] = {}


class FileFormRepository(FileDocumentRepository):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._once = _OPEN.setdefault(self._root.resolve(), _OnePosting())

    def begin_posting(self, job_id: str) -> None:
        """Forget the one-posting answers when another posting's form is opened."""
        if job_id != self._once.job_id:
            self._once.answers.clear()
            self._once.job_id = job_id

    def _file(self, folder: str, name: str) -> Path:
        if not _SAFE.fullmatch(name):
            raise PathTraversalError("forms:invalid_name")
        directory = self._root / folder
        private_directory(directory)
        return directory / f"{name}.json"

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise PersistenceError("forms:unreadable") from None
        return data if isinstance(data, dict) else None

    def park(self, job_id: str, record: dict[str, Any]) -> None:
        self._write(self._file("parked", job_id), record)

    def parked(self, job_id: str) -> dict[str, Any] | None:
        return self._read(self._file("parked", job_id))

    def unpark(self, job_id: str) -> None:
        self._file("parked", job_id).unlink(missing_ok=True)

    def answer(self, scope: str, label: str) -> str | None:
        """A human answer saved for this employer scope and question label."""
        if not is_reusable(label):
            return self._once.answers.get((_slug(scope), normalize_label(label[:QUESTION_CUT])))
        row = self._read(self._file("answers", _slug(scope)))
        return None if row is None else row.get(normalize_label(label))

    def save_answer(self, scope: str, label: str, value: str) -> None:
        if not is_reusable(label):  # kept for this posting's form only, never written down
            self._once.answers[(_slug(scope), normalize_label(label[:QUESTION_CUT]))] = value
            return
        path = self._file("answers", _slug(scope))
        self._update(
            path, lambda row: row.update({_SCOPE: scope, normalize_label(label): value}),
            unreadable="forms:unreadable",
        )  # fmt: skip

    def forget_answer(self, scope: str, label: str) -> None:
        def change(row: dict[str, object]) -> None:
            row.pop(normalize_label(label), None)

        self._update(self._file("answers", _slug(scope)), change, unreadable="forms:unreadable")

    def saved_answers(self) -> list[tuple[str, str, str]]:
        """Every answer that can be used again, as (scope, question, answer), for the owner to check and change."""
        found: list[tuple[str, str, str]] = []
        for path in (self._root / "answers").glob("*.json"):
            row = self._read(path) or {}
            if scope := str(row.get(_SCOPE, "")):
                found.extend(
                    (scope, label, str(value)) for label, value in row.items()
                    if label != _SCOPE and is_reusable(label)  # older files may hold answers no longer used
                    and (not is_legal_fact(label) or scope.endswith(")"))  # one without a country is not either
                )  # fmt: skip
        return sorted(found)
