"""Read-only résumé library over a local directory, exposing summaries only."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from domain.tailoring import ResumeSummary
from domain.text import SUPPORTED_RESUME_EXTENSIONS

_MAX_BYTES = 25 * 1024 * 1024
_RESUME_ID_RE = re.compile(r"^[a-f0-9]{16}$")


class FileResumeLibrary:
    """Lists and resolves local résumés without ever leaking directory paths."""

    def __init__(self, directory: Path) -> None:
        self._directory = Path(directory).expanduser().absolute()

    def _summaries(self) -> list[tuple[ResumeSummary, float]]:
        root = self._directory
        if not root.is_dir():
            return []
        entries: list[tuple[ResumeSummary, float]] = []
        for path in root.iterdir():
            if (
                path.name.startswith(".")
                or path.suffix.casefold() not in SUPPORTED_RESUME_EXTENSIONS
                or path.is_symlink()
            ):
                continue
            try:
                stat = path.stat()
                if not path.is_file() or not 1 <= stat.st_size <= _MAX_BYTES:
                    continue
                digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            except OSError:
                continue
            summary = ResumeSummary(
                resume_id=digest,
                filename=path.name,
                size_bytes=stat.st_size,
                modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            )
            entries.append((summary, stat.st_mtime))
        entries.sort(key=lambda pair: (-pair[1], pair[0].filename))
        return entries

    def list_available(self) -> Sequence[ResumeSummary]:
        """Return summaries for eligible résumés, newest-modified first."""
        return [summary for summary, _ in self._summaries()]

    def resolve(self, resume_id: str) -> Path | None:
        """Map a 16-hex id to a contained regular file, or None."""
        if not _RESUME_ID_RE.match(resume_id):
            return None
        root = self._directory
        if not root.is_dir():
            return None
        for summary, _ in self._summaries():
            if summary.resume_id != resume_id:
                continue
            candidate = root / summary.filename
            try:
                resolved = candidate.resolve(strict=True)
                if not resolved.is_relative_to(root.resolve(strict=False)) or not resolved.is_file():
                    return None
            except (OSError, RuntimeError):
                return None
            return resolved
        return None
