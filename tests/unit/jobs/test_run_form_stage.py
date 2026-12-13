"""The browser-free form stage of ``run`` maps tailoring deliveries and form results to run outcomes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast

import pytest

from job_automation.forms.application.service import ApplyResult
from job_automation.forms.ports import PagePort
from job_automation.jobs.application.form_stage import form_stage
from job_automation.jobs.application.pipeline import FormOutcome
from job_automation.jobs.domain.models import Job, Route
from job_automation.jobs.ports import ReviewCancelled
from job_automation.tailoring.application.service import Decision, Delivery
from job_automation.tailoring.domain.documents import Document, DocumentPair

FormStage = Callable[[Job, str], Awaitable[FormOutcome]]

_PAIR = DocumentPair(
    job_id="j1",
    resume=Document(kind="resume", revision=1, text="# Pat Doe", flags=()),
    letter=Document(kind="letter", revision=1, text="Synthetic letter.", flags=()),
)


class _Tailoring:
    """Typed fake of the delivery port: returns the canned deliveries or raises the canned error."""

    def __init__(self, outcome: list[Delivery] | Exception) -> None:
        self._outcome = outcome

    async def deliver(
        self,
        items: Iterable[tuple[Job, Route]],
        review: Callable[[DocumentPair], Awaitable[Decision]],
        handoff: Callable[[DocumentPair], None],
    ) -> list[Delivery]:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


class _Forms:
    """Typed fake of the form-fill port: returns the canned result."""

    def __init__(self, result: ApplyResult) -> None:
        self._result = result

    async def apply(
        self, job: Job, pair: DocumentPair, page: PagePort, resume_path: str, letter_path: str | None = None
    ) -> ApplyResult:
        return self._result


async def _approve(pair: DocumentPair) -> Decision:
    return Decision("approve")


def _stage(delivery: list[Delivery] | Exception, result: ApplyResult, opened: list[str]) -> FormStage:
    @asynccontextmanager
    async def open_page(job: Job, key: str, pair: DocumentPair) -> AsyncIterator[tuple[PagePort, str, str | None]]:
        opened.append(key)
        yield cast(PagePort, object()), "resume.pdf", "letter.pdf"  # the fake form service never touches the page

    return form_stage(
        tailoring=_Tailoring(delivery), forms=_Forms(result),
        review=_approve, handoff=lambda pair: None, open_page=open_page,
    )


_APPLIED = ApplyResult("applied")  # the form result for cases that never reach the form


def _outcome(delivery: list[Delivery] | Exception, result: ApplyResult = _APPLIED) -> tuple[FormOutcome, list[str]]:
    opened: list[str] = []
    job = cast(Job, SimpleNamespace(job_id="j1"))  # the stage only reads job_id; a full Job is not needed here
    async def run() -> FormOutcome:
        return await _stage(delivery, result, opened)(job, "k1")

    return asyncio.run(run()), opened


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
