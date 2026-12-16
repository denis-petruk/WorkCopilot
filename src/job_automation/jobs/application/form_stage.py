"""The ``run`` form stage without a browser: document review, then fill and submit one posting behind the gate."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager

from job_automation.forms.ports import PagePort
from job_automation.jobs.application.pipeline import FormOutcome
from job_automation.jobs.domain.models import Job
from job_automation.jobs.ports import DeliveryPort, FormFillPort, ReviewCancelled
from job_automation.tailoring.application.service import Decision
from job_automation.tailoring.domain.documents import DocumentPair

# Opens the posting's page: yields the page, the résumé file path to upload and the letter path (None: no letter).
OpenPage = Callable[[Job, str, DocumentPair], AbstractAsyncContextManager[tuple[PagePort, str, str | None]]]


def form_stage(
    *,
    tailoring: DeliveryPort,
    forms: FormFillPort,
    review: Callable[[DocumentPair], Awaitable[Decision]],
    handoff: Callable[[DocumentPair], None],
    open_page: OpenPage,
) -> Callable[[Job, str], Awaitable[FormOutcome]]:
    """Review the tailored pair, open the page, fill and submit; an ended review cancels, other results park."""

    async def form(job: Job, key: str) -> FormOutcome:
        try:
            for delivery in await tailoring.deliver([(job, "advance")], review, handoff):
                if delivery.status != "handed_off":  # one posting in, at most one delivery out
                    return FormOutcome("parked", (delivery.status,))
                async with open_page(job, key, delivery.pair) as (page, path, letter):
                    done = await forms.apply(job, delivery.pair, page, path, letter)
                if done.reasons and done.reasons[0].split(":")[0] in ("cookie_blocked", "stuck_no_progress"):
                    return FormOutcome("parked", (f"form:{done.reasons[0].split(':')[0]}",))
                if done.status in ("applied", "parked"):
                    return FormOutcome(done.status, done.reasons)
                if not done.reasons:
                    return FormOutcome("parked", (done.status,))
                code = done.reasons[0].split(":")[0]  # the reason code only: field labels are form text
                return FormOutcome("parked", (f"{done.status}:{code}",))
        except ReviewCancelled:
            return FormOutcome("cancelled")
        return FormOutcome("parked", ("held",))

    return form
