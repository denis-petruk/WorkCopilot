"""Settings and answers survive two writers; the artifact store accepts a symlinked data root."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from job_automation.infrastructure.locking.local_lock import AdvisoryLock
from job_automation.infrastructure.storage.artifact_store import LocalFileArtifactStore
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.shared.errors import PersistenceError


def _race(first: object, second: object) -> None:
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def go(action: object) -> None:
        barrier.wait()
        try:
            action()  # type: ignore[operator]
        except BaseException as exc:  # noqa: BLE001 - the test re-raises below
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(a,)) for a in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors


def test_artifact_store_accepts_symlinked_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    store = LocalFileArtifactStore(link)
    with store.import_lock() as acquired:
        assert acquired
    assert (real / "artifacts").is_dir()


def test_set_setting_two_threads_keep_both_keys(tmp_path: Path) -> None:
    repo = FileFormRepository(tmp_path)
    for _ in range(20):
        _race(lambda: repo.set_final_review(False), lambda: repo.set_document_review(False))
        assert (repo.final_review(), repo.document_review()) == (False, False)
        repo.set_final_review(True)
        repo.set_document_review(True)


def test_save_answer_concurrent(tmp_path: Path) -> None:
    repo = FileFormRepository(tmp_path)
    for n in range(10):
        one, two = f"Q one {n}", f"Q two {n}"
        _race(lambda: repo.save_answer("acme", one, "A"), lambda: repo.save_answer("acme", two, "B"))  # noqa: B023
        assert repo.answer("acme", one) == "A" and repo.answer("acme", two) == "B"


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
