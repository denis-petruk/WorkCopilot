"""Owner-only (`0600`) JSON ledger of skipped, duplicate, and errored job URLs."""

from __future__ import annotations

import json
import os
from pathlib import Path

from domain.search import SkippedJob
from domain.text import canonical_job_url


class JsonSkippedJobStore:
    """Persists `SkippedJob` records keyed by canonical URL inside `data/skipped_jobs.json`."""

    def __init__(self, store_path: Path | str = "data/skipped_jobs.json") -> None:
        self.store_path = Path(store_path)

    def _read_all(self) -> dict[str, dict[str, object]]:
        if not self.store_path.is_file():
            return {}
        data = json.loads(self.store_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}

    def get_by_url(self, *, url: str) -> SkippedJob | None:
        """Return the stored skip record for `url`, matching on its canonical form."""
        raw = self._read_all().get(canonical_job_url(url))
        return SkippedJob.model_validate(raw) if raw is not None else None

    def save(self, *, record: SkippedJob) -> None:
        """Atomically upsert `record` under its canonical URL with `0o600` file permissions."""
        records = self._read_all()
        records[canonical_job_url(record.canonical_url)] = record.model_dump(mode="json")
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.store_path.parent, 0o700)
        except OSError:
            pass
        tmp = self.store_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(records, indent=2, ensure_ascii=False))
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, self.store_path)
        try:
            os.chmod(self.store_path, 0o600)
        except OSError:
            pass
