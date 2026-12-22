"""Synthetic builders shared by the jobs, search and storage tests."""

from __future__ import annotations

from pathlib import Path

from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.pipeline import TailoredPosting
from job_automation.tailoring.domain.documents import DocumentPair


def database(tmp_path: Path) -> SQLiteDatabase:
    """A fresh database with every migration applied."""
    db = SQLiteDatabase(tmp_path / "application.db")
    db.apply_migrations()
    return db


def tailored(pair: DocumentPair) -> TailoredPosting:
    files = {"resume.txt": pair.resume.text, "letter.txt": pair.letter.text}
    return TailoredPosting(files, (), (), "passed", (), 0, pair=pair)


async def no_sleep(seconds: float) -> None:
    return None
