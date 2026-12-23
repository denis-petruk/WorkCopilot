"""A settings write waits for its lock; the artifact store accepts a symlinked data root."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.shared.errors import PersistenceError


def test_artifact_store_accepts_symlinked_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    store = LocalFileArtifactStore(link)
    with store.import_lock() as acquired:
        assert acquired
    assert (real / "artifacts").is_dir()


def test_update_lock_busy_raises(tmp_path: Path) -> None:
    repo = FileDocumentRepository(tmp_path)
    held = AdvisoryLock(tmp_path / "settings.json.lock").acquire(0.0)
    assert held is not None
    try:
        with pytest.raises(PersistenceError, match="storage:lock_busy"):
            repo._update(tmp_path / "settings.json", lambda row: row.update(a=1), lock_timeout_s=0.1)
    finally:
        held.release()
    repo._update(tmp_path / "settings.json", lambda row: row.update(a=1))
    assert not list(tmp_path.glob(".settings.json.*.tmp"))
