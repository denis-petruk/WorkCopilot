"""S4: grounding facts, letter/résumé consistency on tailor and revise, call counts (S30-01, S30-03, S30-07; D12)."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.application import service as svc
from job_automation.tailoring.application.service import TailoringService
from job_automation.tailoring.domain.documents import (
    DatedEntity,
    Document,
    DocumentPair,
    Draft,
    Grounding,
    ProjectFact,
    ResumeParts,
    check,
    grounding_entities,
)

ROOT = Path(__file__).resolve().parents[3]

COOP = DatedEntity(
    "Software Engineer Co-op", "Acme Corp", ("co-op",), date(2026, 5, 1), date(2026, 8, 1)
)
PROJECT = ProjectFact("ProjectX", "Built with Python.")


def _parts(text: str) -> ResumeParts:
    """A real ResumeParts; the summary is the rendered résumé body (render_resume is stubbed)."""
    return ResumeParts(summary=text, positions=())


def _draft(resume: str, letter: str) -> Draft:
    return Draft(resume=_parts(resume), letter=letter)


class _Repo:
    def __init__(self, stored: tuple[DocumentPair, str] | None = None) -> None:
        self.stored = stored
        self.saved: list[tuple[str, Any, str]] = []

    def latest(self, job_id: str) -> tuple[DocumentPair, str] | None:
        return self.stored

    def save(self, job_id: str, docs: Any, digest: str) -> None:
        self.saved.append((job_id, docs, digest))

    def document_review(self) -> bool:
        return False


class _Port:
    def __init__(self, draft: Any = None, revision: Any = None) -> None:
        self.draft_result = draft
        self.revision = revision
        self.draft_calls = 0
        self.revise_calls = 0

    async def draft(self, request: Any, result_meta: Any = None) -> Any:
        self.draft_calls += 1
        return self.draft_result

    async def revise(
        self, request: Any, kind: str, current: str, feedback: str, result_meta: Any = None
    ) -> Any:
        self.revise_calls += 1
        return self.revision


def _pair(resume: str, letter: str, letter_flags: tuple[str, ...] = ()) -> DocumentPair:
    return DocumentPair(
        job_id="job-1",
        resume=Document(kind="resume", revision=1, text=resume, flags=()),
        letter=Document(kind="letter", revision=1, text=letter, flags=letter_flags),
    )


@pytest.fixture
def stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the rendering and bullet helpers with deterministic stand-ins; cross_check stays real."""
    monkeypatch.setattr(svc, "ground_bullets", lambda parts, brief, evidence, grounding: (parts, ()))
    monkeypatch.setattr(svc, "render_resume", lambda evidence, grounded: grounded.summary)
    monkeypatch.setattr(svc, "drop_unsupported", lambda text, grounding: (text, ()))
    monkeypatch.setattr(svc, "check", lambda text, *, kind, grounding: ())
    grounding = Grounding(allowed="", terms=frozenset(), exempt=(), expected=(), company="Zed")

    def fake_input(self: TailoringService, job: Any) -> tuple[Any, str]:
        return SimpleNamespace(grounding=grounding, evidence=None, brief=None), "payload"

    monkeypatch.setattr(TailoringService, "_input", fake_input)


def _service(port: _Port, repo: _Repo) -> TailoringService:
    return TailoringService(port=cast(Any, port), repository=cast(Any, repo), candidate=lambda: None)


def test_grounding_fills_employers_positions_projects(monkeypatch: pytest.MonkeyPatch) -> None:
    entities = (frozenset({"Acme Corp"}), (COOP,), (PROJECT,))
    monkeypatch.setattr(svc, "grounding_entities", lambda found: entities, raising=False)
    monkeypatch.setattr(svc, "requirement_terms", lambda reqs: (), raising=False)
    monkeypatch.setattr(svc, "profile_text", lambda found: "", raising=False)
    monkeypatch.setattr(svc, "tools_in", lambda text, terms: (), raising=False)
    evidence = cast(Any, SimpleNamespace(full_text=lambda: ""))
    job = cast(
        Any,
        SimpleNamespace(
            posting=SimpleNamespace(company="Acme Corp", title="Analyst"),
            description=SimpleNamespace(text="Posting text"),
        ),
    )
    found = cast(Any, SimpleNamespace(skills=()))
    reqs = cast(Any, SimpleNamespace(requirements=[]))
    grounding = _service(_Port(), _Repo())._grounding(job, found, evidence, reqs, ())
    assert grounding.posting == "Posting text"
    assert grounding.employers == frozenset({"Acme Corp"})
    assert grounding.positions == (COOP,)
    assert grounding.projects == (PROJECT,)


def test_grounding_coop_alias() -> None:  # real chain: Candidate -> grounding_entities -> check (R1-09)
    candidate = Candidate.model_validate(
        {
            "candidate_id": "c1",
            "employment": [
                {
                    "employment_id": "e1",
                    "company": "Acme Corp",
                    "positions": [
                        {
                            "position_id": "p1",
                            "title": "Software Developer",
                            "employment_type": "Co-op",
                            "is_current": False,
                            "start_date": "2026-05",
                            "end_date": "2026-08",
                        }
                    ],
                },
                {
                    "employment_id": "e2",
                    "company": "Beta Inc",
                    "positions": [
                        {
                            "position_id": "p2",
                            "title": "Data Analyst",
                            "employment_type": "Full-time",
                            "is_current": False,
                            "start_date": "2024-01",
                            "end_date": "2025-12",
                        }
                    ],
                },
            ],
            "projects": [{"project_id": "pr1", "name": "ProjectX", "description": "Personal tool in Python."}],
        }
    )
    employers, positions, projects = grounding_entities(candidate)
    assert {p.name: p.aliases for p in positions} == {
        "Software Developer": ("co-op",),
        "Data Analyst": (),
    }
    grounding = Grounding(
        allowed="Acme Corp Beta Inc ProjectX Python",
        terms=frozenset(),
        exempt=(),
        expected=(),
        company="Zed",
        employers=employers,
        positions=positions,
        projects=projects,
    )
    dates = check("My co-op term runs until December 2026.", kind="letter", grounding=grounding)
    assert "date_mismatch" in dates
    attribution = check("As a developer at Acme Corp, I built ProjectX.", kind="letter", grounding=grounding)
    assert "project_attribution" in attribution


def test_tailor_letter_gets_resume_mismatch_flag(stubs: None) -> None:
    port = _Port(draft=_draft("Skills: Python", "I used Tableau daily."))
    pair = asyncio_run(_service(port, _Repo()).tailor(cast(Any, SimpleNamespace(job_id="job-1")), "advance"))
    assert pair is not None
    assert "letter_resume_mismatch" in pair.letter.flags


def test_tailor_non_model_draft_raises_not_empty_raw(stubs: None) -> None:
    """R2-01: a port that breaks the Draft contract must fail loudly, not write ``"draft": {}``."""
    port = _Port(draft=SimpleNamespace(resume=_parts("Skills: Python"), letter="I used Python."))
    with pytest.raises(AttributeError):
        asyncio_run(_service(port, _Repo()).gated(cast(Any, SimpleNamespace(job_id="job-1"))))


def test_revise_resume_recomputes_mismatch(stubs: None) -> None:
    stale = _pair("Skills: Python", "I used Tableau daily.", ("letter_resume_mismatch",))
    port = _Port(revision=_parts("Skills: Python, Tableau"))
    svc_obj = _service(port, _Repo(stored=(stale, "digest")))
    pair = asyncio_run(svc_obj.revise(cast(Any, SimpleNamespace(job_id="job-1")), "resume", "tighten"))
    assert "letter_resume_mismatch" not in pair.letter.flags


def test_tailor_calls_unchanged(stubs: None) -> None:
    fresh_port = _Port(draft=_draft("Skills: Python", "I used Python."))
    job = cast(Any, SimpleNamespace(job_id="job-1"))
    asyncio_run(_service(fresh_port, _Repo()).tailor(job, "advance"))
    assert fresh_port.draft_calls == 1

    cached = _pair("Skills: Python", "I used Python.")
    hit_port = _Port(draft=_draft("x", "x"))
    repo = _Repo(stored=(cached, hashlib.sha256(b"payload").hexdigest()))
    result = asyncio_run(_service(hit_port, repo).tailor(job, "advance"))
    assert hit_port.draft_calls == 0
    assert result is not None
    assert result.letter.text == cached.letter.text


def test_grounding_entities_from_candidate() -> None:
    data = json.loads((ROOT / "benchmarks/03-tailor/tuning/cases-v1.json").read_text())
    employers, positions, projects = grounding_entities(Candidate.model_validate(data["cases"][0]["candidate"]))
    assert "Harbor Tools" in employers
    assert any(p.org == "Harbor Tools" and p.start == date(2022, 1, 1) for p in positions)
    assert all(isinstance(p, ProjectFact) for p in projects)


def asyncio_run(coro: Any) -> Any:
    import asyncio

    return asyncio.run(coro)
