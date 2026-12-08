"""Private files for generated document pairs and the persisted document-review setting (no schema change)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from job_automation.infrastructure.storage.sqlite import private_directory
from job_automation.shared.errors import PathTraversalError, PersistenceError
from job_automation.tailoring.documents import Document, DocumentPair

_SAFE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_REVISION = re.compile(r"(resume|letter)-(\d+)\.json")


class FileDocumentRepository:
    """``<root>/documents/<job_id>/<kind>-<revision>.json`` plus ``<root>/settings.json``; owner-only, atomic."""

    def __init__(self, app_data_root: Path) -> None:
        self._root = app_data_root.absolute()
        private_directory(self._root)
        self._settings = self._root / "settings.json"

    def _write(self, path: Path, payload: object) -> None:
        temp = path.with_name(path.name + ".tmp")
        try:
            descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(payload, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, path)
        except OSError:
            raise PersistenceError("documents:write_failed") from None

    def _folder(self, job_id: str) -> Path:
        if not _SAFE.fullmatch(job_id):
            raise PathTraversalError("documents:invalid_job_id")
        folder = self._root / "documents" / job_id
        private_directory(self._root / "documents")
        private_directory(folder)
        return folder

    def latest(self, job_id: str) -> tuple[DocumentPair, str] | None:
        """Newest revision of each kind plus the input digest it was generated from."""
        folder = self._folder(job_id)
        newest: dict[str, tuple[int, Path]] = {}
        for path in folder.iterdir():
            match = _REVISION.fullmatch(path.name)
            if match and int(match[2]) > newest.get(match[1], (0, path))[0]:
                newest[match[1]] = (int(match[2]), path)
        if set(newest) != {"resume", "letter"}:
            return None
        try:
            rows = {kind: json.loads(path.read_text(encoding="utf-8")) for kind, (_, path) in newest.items()}
            docs = {
                kind: Document(kind=kind, revision=row["revision"], text=row["text"], flags=tuple(row["flags"]))
                for kind, row in rows.items()
            }
        except (OSError, ValueError, KeyError):
            raise PersistenceError("documents:unreadable") from None
        return DocumentPair(job_id=job_id, resume=docs["resume"], letter=docs["letter"]), str(
            rows["resume"]["evidence_sha256"]
        )

    def save(self, job_id: str, docs: tuple[Document, ...], evidence_sha256: str) -> None:
        folder = self._folder(job_id)
        for doc in docs:
            row = {"revision": doc.revision, "text": doc.text, "flags": list(doc.flags), "sha256": doc.sha256,
                   "evidence_sha256": evidence_sha256}  # fmt: skip
            self._write(folder / f"{doc.kind}-{doc.revision}.json", row)

    def _setting(self, key: str, default: bool) -> bool:
        try:
            return bool(json.loads(self._settings.read_text(encoding="utf-8")).get(key, default))
        except FileNotFoundError:
            return default
        except (OSError, ValueError, AttributeError):
            raise PersistenceError("settings:unreadable") from None

    def _set_setting(self, key: str, value: bool) -> None:
        try:
            current = json.loads(self._settings.read_text(encoding="utf-8"))
        except FileNotFoundError:
            current = {}
        except (OSError, ValueError):
            raise PersistenceError("settings:unreadable") from None
        self._write(self._settings, {**current, key: value})

    def document_review(self) -> bool:
        return self._setting("document_review", True)

    def set_document_review(self, enabled: bool) -> None:
        self._set_setting("document_review", enabled)
