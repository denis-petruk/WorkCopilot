"""S14 (S31-05): ResolveService split into pending / questions / close, run stays a facade."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from job_automation.candidate.domain.models import ApplicationProfile, WorkAuthorization
from job_automation.infrastructure.storage.outcome_repo import SQLiteOutcomeStore
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.orchestration.run_edges import DocRef, OutcomeRecord
from job_automation.resolve.application.service import ResolveService
from tests.support.run_graph_fakes import FakeOutcomes


class FakeRepo:
    def __init__(self) -> None:
        self.unparked: list[str] = []
        self.saved: list[tuple[str, str, str]] = []

    def unpark(self, key: str) -> None:
        self.unparked.append(key)

    def save_answer(self, scope: str, label: str, value: str) -> None:
        self.saved.append((scope, label, value))


def _service(repo: FakeRepo, **extra: Any) -> ResolveService:
    extra.setdefault("outcomes", FakeOutcomes())  # the outcome store is a required dependency
    return ResolveService(
        forms=SimpleNamespace(),  # type: ignore[arg-type]
        repository=repo,
        candidate=lambda: None,
        save_profile=lambda profile: None,
        port=SimpleNamespace(),
        **extra,
    )


def _store(tmp_path: Path) -> SQLiteOutcomeStore:
    database = SQLiteDatabase(tmp_path / "application.db")
    database.apply_migrations()
    return SQLiteOutcomeStore(database, applied_identity=lambda key: False, employer_of=lambda key: f"Employer {key}")


def _outcome(outcome: str, reason: str | None, documents: tuple[DocRef, ...] = ()) -> OutcomeRecord:
    return OutcomeRecord(outcome, reason, None, None, documents, None)


_DOC = DocRef(job_key="k", kind="resume", revision=1, sha256="a" * 64, relpath="k/resume.txt")


def _with_profile(entries: list[WorkAuthorization]) -> ResolveService:
    candidate = SimpleNamespace(application_profile=ApplicationProfile(work_authorizations=entries))
    return ResolveService(
        forms=SimpleNamespace(),  # type: ignore[arg-type]
        repository=FakeRepo(),
        candidate=lambda: candidate,  # type: ignore[arg-type, return-value]
        save_profile=lambda profile: None,
        port=SimpleNamespace(),
        outcomes=FakeOutcomes(),
    )


def _entry(authorized: bool, sponsorship: bool | None = None) -> WorkAuthorization:
    return WorkAuthorization(
        country_code="DE", authorized=authorized, requires_sponsorship=sponsorship, confirmed_at=datetime.now(UTC)
    )


def _parked(key: str, company: str, labels: list[str]) -> SimpleNamespace:
    job = SimpleNamespace(job_id=key, posting=SimpleNamespace(company=company, title="Engineer"))
    return SimpleNamespace(job=job, questions=labels, gaps=())


def test_resolve_pending_lists_parked(tmp_path: Path) -> None:
    # S31-05 / P3-F3: real ParkedRecords from the real store; A20: an unconfirmed submit offers close only
    store = _store(tmp_path)
    store.record("r1", "docs", _outcome("parked", "DOCS:flag", (_DOC,)))
    store.record("r1", "sent", _outcome("parked", "SUBMIT_UNCONFIRMED", (_DOC,)))
    repo = FakeRepo()
    items = {item["job_key"]: item for item in _service(repo).pending(store.parked())}
    assert items["docs"]["resumable"] is True and items["docs"]["reasons"] == ["DOCS:flag"]
    assert items["docs"]["employer"] == "Employer docs"
    assert items["sent"]["resumable"] is False and items["sent"]["reasons"] == ["SUBMIT_UNCONFIRMED"]
    assert items["sent"]["employer"] != ""
    assert repo.unparked == []


def test_resolve_close_removes_posting_from_pending(tmp_path: Path) -> None:
    # P3-F6: close records the closing outcome through the store, so the parked list no longer offers it
    store = _store(tmp_path)
    store.record("r1", "k1", _outcome("parked", "DOCS:flag", (_DOC,)))
    service = _service(FakeRepo(), outcomes=store)
    assert [i["job_key"] for i in service.pending(store.parked())] == ["k1"]
    service.close("k1")
    assert service.pending(store.parked()) == []


def test_questions_share_the_country_plan() -> None:
    # P3-F4: sponsorship is planned only after "authorized = yes", exactly as _ask_country asks it
    selected = [_parked("k1", "Acme", ["Are you authorized to work in Germany?"])]
    assert [q["label"] for q in _with_profile([]).questions(selected)] == ["Authorized to work in Germany?"]  # type: ignore[arg-type]
    assert _with_profile([_entry(False)]).questions(selected) == []  # type: ignore[arg-type]
    assert [q["label"] for q in _with_profile([_entry(True)]).questions(selected)] == [  # type: ignore[arg-type]
        "Will you require visa sponsorship to work in Germany?"
    ]
    assert _with_profile([_entry(True, False)]).questions(selected) == []  # type: ignore[arg-type]


def test_resolve_questions_batched_once() -> None:
    # S31-05: the same employer-scoped label across two selected postings is asked once
    repo = FakeRepo()
    selected = [_parked("k1", "Acme", ["Years of Python"]), _parked("k2", "Acme", ["Years of Python"])]
    questions = _service(repo).questions(selected)  # type: ignore[arg-type]
    assert len(questions) == 1
    assert questions[0]["scope"] == "Acme"
    assert questions[0]["label"] == "Years of Python"
    assert repo.saved == []


def test_resolve_close_unparks() -> None:
    # S31-05: close only unparks the key; no form, no question, no recommendation
    repo = FakeRepo()
    _service(repo).close("k1")
    assert repo.unparked == ["k1"]
