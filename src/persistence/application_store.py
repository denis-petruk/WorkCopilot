"""Single-user JSON application tracker implementing application.ports.ApplicationStore."""

from __future__ import annotations

import json
import os
from pathlib import Path

from domain.application import ApplicationRecord
from domain.text import canonical_job_url, job_fingerprint


class JsonApplicationStore:
    """Personal single-user JSON store tracking job application status across runs."""

    def __init__(self, store_path: Path | str = "data/applications.json") -> None:
        self.store_path = Path(store_path)

    def _read_all(self) -> dict[str, dict[str, object]]:
        if not self.store_path.is_file():
            return {}
        data = json.loads(self.store_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}

    def _records(self) -> list[ApplicationRecord]:
        return [ApplicationRecord.model_validate(raw) for raw in self._read_all().values()]

    def applied_urls(self) -> frozenset[str]:
        """Return canonical URLs of every vacancy already marked `applied`."""
        return frozenset(
            canonical_job_url(record.job_url) for record in self._records() if record.status == "applied"
        )

    def applied_fingerprints(self) -> frozenset[tuple[str, str, str]]:
        """Return `(company, title, city)` fingerprints of every vacancy already marked `applied`."""
        return frozenset(
            job_fingerprint(company=record.company, title=record.title, location=record.location)
            for record in self._records()
            if record.status == "applied"
        )

    def get_by_url(self, job_url: str) -> ApplicationRecord | None:
        """Return the stored record for `job_url`, matching on its canonical URL."""
        key = canonical_job_url(job_url)
        raw = self._read_all().get(key)
        return ApplicationRecord.model_validate(raw) if raw is not None else None

    def save(self, record: ApplicationRecord) -> Path:
        """Atomically upsert `record` under its canonical URL with `0o600` file permissions."""
        records = self._read_all()
        key = canonical_job_url(record.job_url)
        records[key] = record.model_dump(mode="json")
        self._write(records)
        return self.store_path

    def _write(self, records: dict[str, dict[str, object]]) -> None:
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
