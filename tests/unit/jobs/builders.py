"""Synthetic builders shared by the jobs, search and storage tests."""

from __future__ import annotations

from pathlib import Path

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase


def database(tmp_path: Path) -> SQLiteDatabase:
    """A fresh database with every migration applied."""
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    return db


async def no_sleep(seconds: float) -> None:
    return None
