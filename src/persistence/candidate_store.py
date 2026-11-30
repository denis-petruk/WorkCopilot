"""Owner-only (`0600`) JSON persistence for reusable Candidate aggregates and profile overlays."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from domain.candidate import PARSER_VERSION, Candidate, StoredCandidateProfile


def _utc_now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat()


def _write_atomic(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False))
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class JsonCandidateStore:
    """Persists reusable `Candidate` aggregates keyed by résumé SHA-256 inside `data/candidates.json`."""

    def __init__(self, store_path: Path | str = "data/candidates.json") -> None:
        self.store_path = Path(store_path)

    def _read_all(self) -> dict[str, dict[str, object]]:
        if not self.store_path.is_file():
            return {}
        data = json.loads(self.store_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}

    def load_active(self, *, resume_sha256: str, new_user: bool = False) -> Candidate | None:
        """Return the stored Candidate for `resume_sha256`, or None on `--new-user` or hash mismatch."""
        if new_user:
            return None
        digest = (resume_sha256 or "").strip()
        if len(digest) != 64:
            return None
        for raw in self._read_all().values():
            profile = StoredCandidateProfile.model_validate(raw)
            if profile.resume_sha256 == digest and profile.parser_version == PARSER_VERSION:
                return profile.candidate
        return None

    def save_active(self, candidate: Candidate, *, resume_path: str, resume_sha256: str) -> None:
        """Upsert `candidate` (with learned answers) for `resume_sha256` using an atomic `0600` write."""
        digest = (resume_sha256 or "").strip()
        if len(digest) != 64:
            raise ValueError("resume_sha256 must be a 64-character SHA-256 hex digest")
        profiles = self._read_all()
        profile_id = digest[:16]
        profiles[profile_id] = StoredCandidateProfile(
            profile_id=profile_id,
            resume_path=str(resume_path),
            resume_sha256=digest,
            parser_version=PARSER_VERSION,
            candidate=candidate,
            updated_at=_utc_now(),
        ).model_dump(mode="json")
        _write_atomic(self.store_path, profiles)

    def clear(self) -> None:
        """Delete every stored profile (used by `--reset-candidate`)."""
        self.store_path.unlink(missing_ok=True)
