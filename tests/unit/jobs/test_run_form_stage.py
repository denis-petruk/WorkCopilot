"""The browser-free form stage of ``run`` maps tailoring deliveries and form results to run outcomes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from job_automation.forms.application.service import ApplyResult
from job_automation.jobs.application.form_stage import form_stage
from job_automation.jobs.application.pipeline import FormOutcome
from job_automation.jobs.ports import ReviewCancelled
from job_automation.tailoring.application.service import Delivery
from job_automation.tailoring.domain.documents import Document, DocumentPair

_PAIR = DocumentPair(
    job_id="j1",
    resume=Document(kind="resume", revision=1, text="# Pat Doe", flags=()),
    letter=Document(kind="letter", revision=1, text="Synthetic letter.", flags=()),
)


def _stage(delivery: Any, result: Any, opened: list[str]) -> Any:
    async def deliver(items: Any, review: Any, handoff: Any) -> list[Delivery]:
        if isinstance(delivery, Exception):
            raise delivery
        return delivery

    async def apply(job: Any, pair: Any, page: Any, path: str, letter: str | None = None) -> ApplyResult:
        return result

    @asynccontextmanager
    async def open_page(job: Any, key: str, pair: DocumentPair) -> Any:
        opened.append(key)
        yield object(), "resume.pdf", "letter.pdf"

    return form_stage(
        tailoring=SimpleNamespace(deliver=deliver), forms=SimpleNamespace(apply=apply),
        review=lambda pair: None, handoff=lambda pair: None, open_page=open_page,
    )  # type: ignore[arg-type]


def _outcome(delivery: Any, result: Any = None) -> tuple[FormOutcome, list[str]]:
    opened: list[str] = []
    job = SimpleNamespace(job_id="j1")
    return asyncio.run(_stage(delivery, result, opened)(job, "k1")), opened


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (ApplyResult("applied"), FormOutcome("applied")),
        (ApplyResult("parked", ("ACCOUNT_REQUIRED",)), FormOutcome("parked", ("ACCOUNT_REQUIRED",))),
        (ApplyResult("blocked", ("CAPTCHA",)), FormOutcome("parked", ("blocked:CAPTCHA",))),
        (ApplyResult("skipped", ("ERROR:Why us?:No fact says why.",)), FormOutcome("parked", ("skipped:ERROR",))),
        (ApplyResult("unconfirmed"), FormOutcome("parked", ("unconfirmed",))),
    ],
)
def test_form_result_becomes_run_outcome(result: ApplyResult, expected: FormOutcome) -> None:
    outcome, opened = _outcome([Delivery(_PAIR, "handed_off")], result)
    assert outcome == expected and opened == ["k1"]


def test_revision_limit_is_parked_without_opening_a_page() -> None:
    outcome, opened = _outcome([Delivery(_PAIR, "revision_limit")])
    assert outcome == FormOutcome("parked", ("revision_limit",)) and opened == []


def test_cancelled_review_is_cancelled_and_empty_delivery_is_held() -> None:
    assert _outcome(ReviewCancelled())[0] == FormOutcome("cancelled")
    assert _outcome([])[0] == FormOutcome("parked", ("held",))
