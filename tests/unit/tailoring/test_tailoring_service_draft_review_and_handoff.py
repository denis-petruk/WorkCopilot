"""Offline Stage 03 tests: one combined draft, targeted revision, persisted review gate, flags that change nothing."""

from __future__ import annotations

import asyncio
import functools
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from job_automation.benchmarks.tailor import (
    CASES_ROOT,
    _Recorded,
    build_candidate,
    build_job,
    run_benchmark,
    summarize,
)
from job_automation.candidate.domain.models import Candidate
from job_automation.entrypoints import _job_search, app
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.application.service import MAX_REVISIONS, Decision, TailoringService
from job_automation.tailoring.domain.documents import DocumentPair, TailoringError

_FIRST: dict[str, Any] = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["cases"][0]
_DRAFT: dict[str, Any] = _FIRST["responses"][0]
_LETTER_ONLY = {"letter": _DRAFT["letter"].replace("I would welcome", "I would value")}
_RESUME_ONLY = {**_DRAFT["resume"], "summary": "Backend developer focused on reliable services."}


def _sync(test: Any) -> Any:
    """Run an async test body with ``asyncio.run`` (the suite has no async plugin)."""

    @functools.wraps(test)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return wrapper


class _Rig:
    def __init__(self, tmp_path: Path, responses: list[dict[str, Any]], jobs: int = 1) -> None:
        self.candidate: Candidate = build_candidate(_FIRST["candidate"])
        self.jobs: list[Job] = [build_job(f"job-{i}", _FIRST["job"]) for i in range(jobs)]
        self.root = tmp_path / "data"
        self.repo = FileDocumentRepository(self.root)
        self.llm = CountingLLMPort(_Recorded(responses), record_requests=True)
        self.service = TailoringService(
            port=LLMTailoringWriter(self.llm), repository=self.repo, candidate=lambda: self.candidate
        )
        self.handed: list[DocumentPair] = []


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[_Rig]:
    yield _Rig(tmp_path, [_DRAFT])


async def _approve(_: DocumentPair) -> Decision:
    return Decision("approve")


@_sync
async def test_one_call_drafts_both_documents_and_leaves_the_candidate_intact(rig: _Rig) -> None:
    """S03-01"""
    before = rig.candidate.model_dump_json()
    pair = await rig.service.tailor(rig.jobs[0], "advance")
    assert pair is not None and rig.llm.dispatched_calls == 1
    assert pair.resume.text.startswith("# Mina Example") and "Harbor Tools" in pair.resume.text
    assert pair.letter.text and pair.resume.revision == pair.letter.revision == 1
    assert rig.candidate.model_dump_json() == before
    prompts = "\n".join(m.content for r in rig.llm.recorded_requests for m in r.messages)
    assert "mina@example.test" not in prompts and "555-0100" not in prompts


@pytest.mark.parametrize("route", ["close", "drop", "park"])
@_sync
async def test_only_an_advancing_posting_costs_a_call(rig: _Rig, route: Any) -> None:
    """S03-05"""
    assert await rig.service.tailor(rig.jobs[0], route) is None
    assert rig.llm.dispatched_calls == 0


@_sync
async def test_unchanged_inputs_reuse_the_stored_pair(rig: _Rig) -> None:
    """S03-05"""
    first = await rig.service.tailor(rig.jobs[0], "advance")
    again = await rig.service.tailor(rig.jobs[0], "advance")
    assert again == first and rig.llm.dispatched_calls == 1


@pytest.mark.parametrize(
    ("kind", "keep", "reply"), [("letter", "resume", _LETTER_ONLY), ("resume", "letter", _RESUME_ONLY)]
)
@_sync
async def test_revision_replaces_only_the_flagged_document(
    tmp_path: Path, kind: str, keep: str, reply: dict[str, Any]
) -> None:
    """S03-06"""
    rig = _Rig(tmp_path, [_DRAFT, reply])
    first = await rig.service.tailor(rig.jobs[0], "advance")
    assert first is not None
    revised = await rig.service.revise(rig.jobs[0], kind, "tighten it")  # type: ignore[arg-type]
    assert rig.llm.dispatched_calls == 2
    assert getattr(revised, keep).text.encode() == getattr(first, keep).text.encode()
    assert getattr(revised, keep).revision == 1 and getattr(revised, kind).revision == 2
    assert getattr(revised, kind).text != getattr(first, kind).text
    sent = "\n".join(m.content for m in rig.llm.recorded_requests[1].messages)
    assert getattr(first, keep).text not in sent
    assert rig.repo.latest("job-0") is not None and rig.repo.latest("job-0")[0] == revised  # type: ignore[index]


@_sync
async def test_approval_hands_off_and_a_change_request_returns_to_review(tmp_path: Path) -> None:
    """S03-02"""
    rig = _Rig(tmp_path, [_DRAFT, _LETTER_ONLY])
    decisions = iter([Decision("revise", "letter", "shorter closing"), Decision("approve")])
    shown: list[int] = []

    async def review(pair: DocumentPair) -> Decision:
        shown.append(pair.letter.revision)
        return next(decisions)

    out = await rig.service.deliver([(rig.jobs[0], "advance")], review, rig.handed.append)
    assert shown == [1, 2] and [o.status for o in out] == ["handed_off"]
    assert rig.handed == [out[0].pair] and rig.handed[0].letter.revision == 2
    assert rig.llm.dispatched_calls == 2


@_sync
async def test_no_second_posting_starts_while_awaiting_review(tmp_path: Path) -> None:
    """S03-07"""
    rig = _Rig(tmp_path, [_DRAFT], jobs=2)
    calls_at_review: list[int] = []

    async def review(pair: DocumentPair) -> Decision:
        calls_at_review.append(rig.llm.dispatched_calls)
        return Decision("approve")

    await rig.service.deliver([(job, "advance") for job in rig.jobs], review, rig.handed.append)
    assert calls_at_review == [1, 2] and [p.job_id for p in rig.handed] == ["job-0", "job-1"]


@_sync
async def test_review_off_hands_off_directly_and_the_setting_persists(tmp_path: Path) -> None:
    """S03-07"""
    rig = _Rig(tmp_path, [_DRAFT])
    assert rig.repo.document_review() is True
    rig.repo.set_document_review(False)
    assert FileDocumentRepository(rig.root).document_review() is False

    async def never(_: DocumentPair) -> Decision:
        raise AssertionError("review must not run")

    out = await rig.service.deliver([(rig.jobs[0], "advance")], never, rig.handed.append)
    assert [o.status for o in out] == ["handed_off"] and len(rig.handed) == 1
    rig.repo.set_document_review(True)
    assert FileDocumentRepository(rig.root).document_review() is True


@_sync
async def test_revision_requests_are_capped_and_the_pair_is_not_handed_off(tmp_path: Path) -> None:
    """S03-02"""
    rig = _Rig(tmp_path, [_DRAFT, _LETTER_ONLY])

    async def always_change(_: DocumentPair) -> Decision:
        return Decision("revise", "letter", "again")

    out = await rig.service.deliver([(rig.jobs[0], "advance")], always_change, rig.handed.append)
    assert [o.status for o in out] == ["revision_limit"] and rig.handed == []
    assert rig.llm.dispatched_calls == 1 + MAX_REVISIONS


@_sync
async def test_invented_metric_is_flagged_without_extra_calls_or_a_blocked_handoff(tmp_path: Path) -> None:
    """S03-08"""
    invented = {**_DRAFT, "letter": _DRAFT["letter"].replace("by 40%", "by 85%")}
    rig = _Rig(tmp_path, [invented])
    out = await rig.service.deliver([(rig.jobs[0], "advance")], _approve, rig.handed.append)
    assert "unsupported_number" in out[0].pair.letter.flags and "unsupported_number" not in out[0].pair.resume.flags
    assert rig.llm.dispatched_calls == 1 and len(rig.handed) == 1


@_sync
async def test_unready_candidate_cannot_be_tailored(rig: _Rig) -> None:
    """S03-01"""
    rig.candidate = rig.candidate.model_copy(update={"intake_status": "draft"})
    with pytest.raises(TailoringError):
        await rig.service.tailor(rig.jobs[0], "advance")
    assert rig.llm.dispatched_calls == 0


def test_benchmark_reports_metrics_and_counts_an_invented_metric_as_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """S03-09"""
    metrics = summarize(run_benchmark("tuning"))
    assert metrics["invented_detected"] == 1.0 and metrics["unsupported_claim_rate"] == 0.0
    assert 0.0 <= metrics["evidence_coverage"] <= 1.0 and metrics["calls_per_posting"] > 0
    assert app.main(["bench", "03-tailor", "--save-dir", str(tmp_path / "out")]) == 0
    shown = capsys.readouterr().out
    assert "unsupported-claim rate" in shown and "PASS" in shown
    saved = json.loads(next((tmp_path / "out").glob("*.json")).read_text(encoding="utf-8"))
    assert saved["held_out"]["invented_detected"] == 1.0 and len(saved["commit_sha"]) == 40


def test_held_out_has_zero_unsupported_claims_and_exact_budget() -> None:
    """S03-08"""
    results = run_benchmark("held-out")
    assert len(results) >= 8 and sum(r.invented for r in results) >= 3
    assert [r.case_id for r in results if not (r.calls_ok and r.handoff_ok and r.untouched_ok)] == []
    assert summarize(results)["unsupported_claim_rate"] == 0.0


def test_cli_shows_and_persists_the_document_review_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S03-07"""
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app-root"))
    for argv, expected in ((["document-review"], True), (["document-review", "--set", "off"], False)):
        assert app.main(argv) == 0
        assert json.loads(capsys.readouterr().out) == {"document_review": expected}
    assert app.main(["document-review"]) == 0
    assert json.loads(capsys.readouterr().out) == {"document_review": False}


@_sync
async def test_terminal_review_shows_both_documents_and_maps_answers(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S03-04"""
    pair = await rig.service.tailor(rig.jobs[0], "advance")
    assert pair is not None
    answers = iter(["?", "l", "shorter closing", "a"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert await _job_search._terminal_review(pair) == Decision("revise", "letter", "shorter closing")
    assert await _job_search._terminal_review(pair) == Decision("approve")
    shown = capsys.readouterr().out
    assert "=== RESUME" in shown and "=== LETTER" in shown and pair.resume.text in shown
    assert json.loads(_job_search._handoff_line(pair).removeprefix("HANDOFF "))["resume"]["revision"] == 1


@_sync
async def test_a_pasted_command_as_name_is_refused_not_rendered(rig: _Rig) -> None:
    info = rig.candidate.personal_info.model_copy(update={"first_name": ".venv/bin/python -m job_automation gaps"})
    rig.candidate = rig.candidate.model_copy(update={"personal_info": info})
    with pytest.raises(TailoringError, match="tailoring:name_invalid"):
        await rig.service.tailor(rig.jobs[0], "advance")
    assert rig.llm.dispatched_calls == 0


def test_plausible_person_name_accepts_real_names_and_rejects_commands() -> None:
    from job_automation.candidate.domain.models import plausible_person_name

    for good in ("Oleksandr", "Novytskyi", "O'Brien", "Anne-Marie", "José", "Jr."):
        assert plausible_person_name(good)
    for bad in (".venv/bin/python -m job_automation gaps", "a1", "", "  ", "x" * 61, "-m status"):
        assert not plausible_person_name(bad)


def test_name_from_source_reads_a_cv_heading_and_skips_prose() -> None:
    from job_automation.candidate.domain.extraction import name_from_source

    assert name_from_source("# cv\n\n# CV – Oleksandr Novytskyi\n\n**Headline:** Dev") == ("Oleksandr", "Novytskyi")
    assert name_from_source("Maya Lin\nmaya@example.test") == ("Maya", "Lin")
    assert name_from_source("# Summary\nBuilt backend services for payments") is None


def test_facts_carry_summary_projects_and_every_relevant_highlight_first(rig: _Rig) -> None:
    from job_automation.tailoring.domain.documents import select_evidence

    facts = select_evidence(rig.candidate, ("python",))
    text = facts.model_text()
    assert "Skills:" in text and facts.header[0] == "Mina Example"
    for position in facts.positions:
        assert len(position.highlights) >= 1


def test_section_skills_reads_markdown_bullets_with_bold_labels_and_blank_lines() -> None:
    from job_automation.candidate.domain.extraction import section_skills

    text = (
        "## Technical Skills\n\n- **Languages:** C#, Python\n- **Cloud & DevOps:** Docker, GitHub Actions\n\n"
        "## Languages\nEnglish"
    )
    found = dict(section_skills(text))
    assert found["C#"] == "Languages" and found["GitHub Actions"] == "Cloud & DevOps" and "English" not in found
