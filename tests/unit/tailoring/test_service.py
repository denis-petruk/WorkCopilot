"""What the service adds to the pure rules: grounding from the profile, consistency, reuse and outdated text."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from job_automation.candidate.domain.models import Candidate
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.tailoring.application import service as svc
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import (
    Document,
    DocumentPair,
    Draft,
    ProjectFact,
    ResumeParts,
    TailoringError,
    check,
    grounding_entities,
)
from tests.support.sample_data import build_candidate, sample_forms_candidate
from tests.unit.tailoring.builders import grounding

JOB = cast(Any, SimpleNamespace(job_id="job-1"))


def _position(number: int, title: str, kind: str, start: str, end: str) -> dict[str, Any]:
    return {
        "position_id": f"p{number}", "title": title, "employment_type": kind, "is_current": False,
        "start_date": start, "end_date": end,
    }  # fmt: skip


def test_grounding_entities_carry_employers_dates_and_the_coop_alias() -> None:  # R1-09
    candidate = Candidate.model_validate(
        {
            "candidate_id": "c1",
            "employment": [
                {"employment_id": "e1", "company": "Acme Corp",
                 "positions": [_position(1, "Software Developer", "Co-op", "2026-05", "2026-08")]},
                {"employment_id": "e2", "company": "Beta Inc",
                 "positions": [_position(2, "Data Analyst", "Full-time", "2024-01", "2025-12")]},
            ],
            "projects": [{"project_id": "pr1", "name": "ProjectX", "description": "Personal tool in Python."}],
        }
    )  # fmt: skip
    employers, positions, projects = grounding_entities(candidate)
    assert employers == {"Acme Corp", "Beta Inc"}
    assert [(p.name, p.aliases, p.start) for p in positions] == [
        ("Software Developer", ("co-op",), date(2026, 5, 1)),
        ("Data Analyst", (), date(2024, 1, 1)),
    ]
    assert projects == (ProjectFact("ProjectX", "Personal tool in Python."),)
    found = grounding(
        "Acme Corp Beta Inc ProjectX Python", employers=employers, positions=positions, projects=projects
    )
    assert "date_mismatch" in check("My co-op term runs until December 2026.", kind="letter", grounding=found)
    attribution = check("As a developer at Acme Corp, I built ProjectX.", kind="letter", grounding=found)
    assert "project_attribution" in attribution


def _draft(resume: str, letter: str) -> Draft:
    return Draft(resume=ResumeParts(summary=resume, positions=()), letter=letter)


def _pair(resume: str, letter: str, *letter_flags: str) -> DocumentPair:
    return DocumentPair(
        job_id="job-1",
        resume=Document(kind="resume", revision=1, text=resume, flags=(), basis="0:"),
        letter=Document(kind="letter", revision=1, text=letter, flags=letter_flags, basis="0:"),
    )


class _Repo:
    def __init__(self, stored: tuple[DocumentPair, str] | None) -> None:
        self.stored = stored

    def latest(self, job_id: str) -> tuple[DocumentPair, str] | None:
        return self.stored

    def save(self, job_id: str, docs: Any, digest: str) -> None:
        pass


class _Port:
    def __init__(self, draft: Any = None, revision: Any = None) -> None:
        self.draft_result, self.revision = draft, revision
        self.draft_calls = 0

    async def draft(self, request: Any, result_meta: Any = None) -> Any:
        self.draft_calls += 1
        return self.draft_result

    async def revise(self, request: Any, kind: str, current: str, feedback: str, result_meta: Any = None) -> Any:
        return self.revision


@pytest.fixture
def stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The résumé text is the draft summary and the letter is untouched; cross_check stays real."""
    monkeypatch.setattr(svc, "ground_bullets", lambda parts, brief, evidence, found: (parts, ()))
    monkeypatch.setattr(svc, "render_resume", lambda evidence, grounded: grounded.summary)
    monkeypatch.setattr(svc, "assemble_letter", lambda text, found, evidence, *, title: (text, ()))
    monkeypatch.setattr(svc, "repair_summary", lambda summary, found, *, fallback, bullets=(): summary)
    monkeypatch.setattr(svc, "check", lambda text, *, kind, grounding: ())
    request = SimpleNamespace(grounding=grounding(), evidence=None, brief=None, title="Analyst")
    monkeypatch.setattr(TailoringService, "_input", lambda self, job: (request, "payload"))


def _service(port: _Port, stored: tuple[DocumentPair, str] | None = None) -> TailoringService:
    candidate = cast(Any, SimpleNamespace(review_stamp="0:"))
    return TailoringService(port=cast(Any, port), repository=cast(Any, _Repo(stored)), candidate=lambda: candidate)


def test_letter_and_resume_consistency_is_recomputed(stubs: None) -> None:
    drafted = _service(_Port(draft=_draft("Skills: Python", "I used Tableau daily.")))
    pair = asyncio.run(drafted.tailor(JOB, "advance"))
    assert pair is not None and "letter_resume_mismatch" in pair.letter.flags
    port = _Port(revision=ResumeParts(summary="Skills: Python, Tableau", positions=()))
    stale = _pair("Skills: Python", "I used Tableau daily.", "letter_resume_mismatch")
    revised = asyncio.run(_service(port, (stale, "digest")).revise(JOB, "resume", "tighten"))
    assert "letter_resume_mismatch" not in revised.letter.flags


def test_a_stored_pair_for_the_same_inputs_is_reused_and_only_advance_drafts(stubs: None) -> None:
    port = _Port(draft=_draft("x", "x"))
    cached = _pair("Skills: Python", "I used Python.")
    result = asyncio.run(_service(port, (cached, hashlib.sha256(b"payload").hexdigest())).tailor(JOB, "advance"))
    assert result is not None and result.letter.text == cached.letter.text
    assert asyncio.run(_service(port).tailor(JOB, "drop")) is None
    assert port.draft_calls == 0
    asyncio.run(_service(port).tailor(JOB, "advance"))
    assert port.draft_calls == 1


def test_a_port_that_breaks_the_draft_contract_fails_loudly(stubs: None) -> None:  # R2-01
    port = _Port(draft=SimpleNamespace(resume=ResumeParts(summary="x", positions=()), letter="I used Python."))
    with pytest.raises(AttributeError):
        asyncio.run(_service(port).gated(JOB))


@pytest.mark.parametrize("basis", [None, "1:an-earlier-review"])
def test_an_outdated_document_is_not_sent_for_a_rewrite(tmp_path: Path, basis: str | None) -> None:
    candidate = build_candidate(sample_forms_candidate()).model_copy(update={"reviewed_resume_sha256": "now"})
    repository = FileDocumentRepository(tmp_path)
    old = [Document(kind=kind, revision=1, text="old", flags=(), basis=basis) for kind in ("resume", "letter")]
    repository.save("job-1", tuple(old), "digest")
    port = _Port()
    service = TailoringService(port=cast(Any, port), repository=repository, candidate=lambda: candidate)
    stored = repository.latest("job-1")
    assert stored is not None and stored[0].resume.basis == basis
    assert service.outdated(stored[0])
    with pytest.raises(TailoringError, match="^tailoring:documents_outdated$"):
        service.check_current(stored[0].letter)
    current = stored[0].letter.model_copy(update={"basis": candidate.review_stamp})
    service.check_current(current)
    assert not service.outdated(stored[0].model_copy(update={"resume": current, "letter": current}))
