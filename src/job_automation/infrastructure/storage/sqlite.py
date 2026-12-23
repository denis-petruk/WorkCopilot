"""One private SQLite database with explicit transactional migrations."""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

from job_automation.jobs.domain.models import JobModel
from job_automation.shared.errors import PathTraversalError, PersistenceError, SchemaVersionMismatchError

_MIGRATIONS = (
    "0001_stage1_candidate_intake.sql", "0002_stage2_skill_catalog.sql", "0003_stage3_job_search.sql",
    "0004_stage11_pipeline.sql", "0005_job_model_cache.sql", "0006_posting_outcomes.sql",
    "0007_board_catalog.sql", "0008_posting_prints.sql",
)


def private_directory(path: Path) -> None:
    """Create a directory owned by the current user without following symlinks."""
    try:
        if path.absolute() != path.resolve():
            raise PathTraversalError("storage:unsafe_directory")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PathTraversalError("storage:unsafe_directory")
    except (OSError, RuntimeError, ValueError):
        raise PathTraversalError("storage:invalid_directory") from None


def require_private_file(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        raise PathTraversalError("storage:unsafe_private_file")


def write_private(path: Path, raw: bytes) -> None:
    """User-only (0600) atomic write; a symlink at the target path is refused."""
    if path.is_symlink():
        raise OSError("write:symlink_refused")
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


class SQLiteDatabase:
    def __init__(self, db_path: Path, *, busy_timeout_ms: int = 5000) -> None:
        if busy_timeout_ms < 1:
            raise ValueError("sqlite:invalid_busy_timeout")
        self.path = db_path.absolute()
        self.busy_timeout_ms = busy_timeout_ms

    def connect(self) -> sqlite3.Connection:
        private_directory(self.path.parent)
        try:
            descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except OSError:
            raise PathTraversalError("sqlite:unsafe_database_file") from None
        try:
            require_private_file(os.fstat(descriptor))
        finally:
            os.close(descriptor)
        # SQLite can open these names implicitly. Verify any existing sidecar without following its final component.
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = self.path.with_name(self.path.name + suffix)
            try:
                info = sidecar.lstat()
                if info.st_nlink == 0:  # another thread's connection closed and is deleting it right now
                    continue
                require_private_file(info)
            except FileNotFoundError:
                continue
            except OSError:
                raise PathTraversalError("sqlite:unsafe_sidecar") from None

        connection = sqlite3.connect(self.path, timeout=self.busy_timeout_ms / 1000, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            # A concurrent first-open can make the WAL transition return BUSY before SQLite waits.
            deadline = time.monotonic() + self.busy_timeout_ms / 1000
            while True:
                try:
                    mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
                else:
                    break
            if mode != "wal":
                raise PersistenceError("sqlite:wal_unavailable")
            connection.execute("PRAGMA foreign_keys = ON")
        except BaseException:
            connection.close()
            raise
        return connection

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        try:
            connection = self.connect()
            try:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield connection
                connection.commit()
            finally:
                # Closing any still-active transaction rolls it back.
                connection.close()
        except sqlite3.Error:
            raise PersistenceError("sqlite:transaction_failed") from None

    def apply_migrations(self) -> tuple[int, ...]:
        with self.transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
            )
            existing = {
                row["version"]: row["name"]
                for row in connection.execute("SELECT version, name FROM schema_migrations")
            }
            expected = tuple(enumerate(_MIGRATIONS, start=1))
            if existing != dict(expected[:len(existing)]):
                raise SchemaVersionMismatchError("sqlite:unsupported_migration_history")
            applied = []
            for version, name in expected[len(existing):]:
                sql = files(__package__).joinpath("migrations", name).read_text(encoding="utf-8")
                statement = ""
                for line in sql.splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        connection.execute(statement)
                        statement = ""
                if statement.strip():
                    raise PersistenceError("sqlite:incomplete_migration")
                connection.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (version, name, datetime.now(UTC).isoformat()),
                )
                applied.append(version)
            return tuple(applied)


class SQLiteJobModelCache:
    """Validated job models keyed by JD hash and prompt version; an invalid row is a miss."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def get(self, jd_sha256: str, prompt_version: str) -> JobModel | None:
        with self._database.transaction(write=False) as connection:
            row = connection.execute(
                "SELECT model_json FROM job_model_cache WHERE jd_sha256 = ? AND prompt_version = ?",
                (jd_sha256, prompt_version),
            ).fetchone()
        try:
            return None if row is None else JobModel.model_validate_json(row["model_json"])
        except ValueError:
            return None

    def put(self, jd_sha256: str, prompt_version: str, model: JobModel) -> None:
        with self._database.transaction() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO job_model_cache VALUES (?, ?, ?, ?)",
                (jd_sha256, prompt_version, model.model_dump_json(), datetime.now(UTC).isoformat()),
            )
