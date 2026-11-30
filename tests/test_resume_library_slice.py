"""Phase 14: FileResumeLibrary ids, ordering, filters, and containment."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from application.ports import ResumeLibrary
from persistence.resume_library import FileResumeLibrary


def _write_pdf(directory: Path, name: str, payload: bytes) -> Path:
    path = directory / name
    path.write_bytes(payload)
    return path


def test_ids_are_stable_and_content_addressed(tmp_path: Path) -> None:
    directory = tmp_path / "resumes"
    directory.mkdir()
    _write_pdf(directory, "a.pdf", b"%PDF-1.4 alpha")
    library = FileResumeLibrary(directory)
    first = library.list_available()[0]
    assert first.resume_id == hashlib.sha256(b"%PDF-1.4 alpha").hexdigest()[:16]
    assert library.resolve(first.resume_id) == (directory / "a.pdf").resolve()
    _write_pdf(directory, "a.pdf", b"%PDF-1.4 changed")
    changed = library.list_available()[0]
    assert changed.resume_id != first.resume_id


def test_order_is_modified_desc_then_filename(tmp_path: Path) -> None:
    directory = tmp_path / "resumes"
    directory.mkdir()
    older = _write_pdf(directory, "z.pdf", b"%PDF older")
    newer = _write_pdf(directory, "b.pdf", b"%PDF newer")
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    names = [summary.filename for summary in FileResumeLibrary(directory).list_available()]
    assert names == ["b.pdf", "z.pdf"]


def test_filters_hidden_symlinks_sizes_and_unsupported_extensions(tmp_path: Path) -> None:
    directory = tmp_path / "resumes"
    directory.mkdir()
    _write_pdf(directory, "ok.pdf", b"%PDF ok")
    _write_pdf(directory, "resume.docx", b"PK\x03\x04docx")
    _write_pdf(directory, "resume.md", b"# Candidate")
    _write_pdf(directory, "resume.txt", b"Candidate plain text")
    _write_pdf(directory, ".hidden.pdf", b"%PDF hidden")
    _write_pdf(directory, "photo.png", b"\x89PNG")
    (directory / "empty.pdf").write_bytes(b"")
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%PDF outside")
    (directory / "escape.pdf").symlink_to(outside)
    library = FileResumeLibrary(directory)
    summaries = library.list_available()
    assert {summary.filename for summary in summaries} == {"ok.pdf", "resume.docx", "resume.md", "resume.txt"}
    for summary in summaries:
        assert library.resolve(summary.resume_id) == (directory / summary.filename).resolve()


def test_supported_extensions_shared_between_domain_parser_and_library() -> None:
    from domain.text import SUPPORTED_RESUME_EXTENSIONS
    from infrastructure.resume_parser import SUPPORTED_EXTENSIONS

    assert SUPPORTED_RESUME_EXTENSIONS == (".pdf", ".docx", ".md", ".txt")
    assert SUPPORTED_EXTENSIONS == SUPPORTED_RESUME_EXTENSIONS


def test_malformed_id_and_escape_return_none(tmp_path: Path) -> None:
    directory = tmp_path / "resumes"
    directory.mkdir()
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%PDF outside")
    (directory / "escape.pdf").symlink_to(outside)
    library = FileResumeLibrary(directory)
    assert library.resolve("../../etc/passwd") is None
    assert library.resolve("0123456789ABCDEF") is None
    assert library.resolve("0" * 15) is None


def test_missing_directory_returns_empty(tmp_path: Path) -> None:
    library = FileResumeLibrary(tmp_path / "absent")
    assert list(library.list_available()) == []
    assert library.resolve("0123456789abcdef") is None


def test_summaries_never_expose_the_directory(tmp_path: Path) -> None:
    directory = tmp_path / "resumes"
    directory.mkdir()
    _write_pdf(directory, "ok.pdf", b"%PDF ok")
    summary = FileResumeLibrary(directory).list_available()[0]
    assert str(directory) not in summary.model_dump_json()


def test_structurally_satisfies_port(tmp_path: Path) -> None:
    library: ResumeLibrary = FileResumeLibrary(tmp_path)
    assert isinstance(library.list_available(), list)
