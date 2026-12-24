"""What one run holds in memory while the graph moves: the postings, the documents and the open form."""

from __future__ import annotations

import asyncio
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Final, Literal

from job_automation.forms.application.service import FormUnusable
from job_automation.forms.domain.page import detect_challenge
from job_automation.forms.ports import PageError, PagePort
from job_automation.jobs.domain.models import Job, ProviderPosting
from job_automation.jobs.domain.policies import same_application
from job_automation.orchestration.run_edges import OutcomeRecord, OutcomeStatus, maybe_sent
from job_automation.orchestration.run_ports import Documents, RunEvent, RunPorts

NOT_REFILLED: Final = "Everything: the form couldn’t be filled in again for you"
CONFIRM_LOOKS, CONFIRM_PAUSE_S = 40, 0.5  # a site takes some seconds to answer
_CODE: Final = re.compile(r"[A-Za-z0-9_]{1,40}(:[A-Za-z0-9_.,-]{1,80}){0,3}")


@dataclass
class RunContext:
    """Shared by the nodes of one run. Graph state carries keys and small values only."""

    ports: RunPorts
    found: dict[str, ProviderPosting] = field(default_factory=dict)
    jobs: dict[str, Job] = field(default_factory=dict)
    statuses: list[OutcomeStatus] = field(default_factory=list)
    documents: Documents | None = None
    page: PagePort | None = None
    form: AsyncExitStack[bool | None] = field(default_factory=AsyncExitStack)
    handed_over: Job | None = None  # its form is with the owner, who may already have pressed Submit
    sent_for_owner: bool = False  # auto submit clicked, and the site confirmed it

    def say(
        self, kind: Literal["searching", "posting", "documents", "form", "waiting", "submitted", "skipped"],
        text: str, item: Job | None = None,
    ) -> None:
        if item is None:
            return self.ports.say(RunEvent(kind, text))
        posting = item.posting
        self.ports.say(RunEvent(kind, text, item.posting.key, posting.company, posting.title, posting.url))

    def sent_before(self, item: Job) -> bool:
        """This job, or the same job under another id, was applied to or may have been."""
        this, store = (item.posting.company, item.posting.title), self.ports.outcomes
        names = store.names()
        sent = [key for key, seen in store.latest().items() if maybe_sent(seen)]
        return item.posting.identity in sent or any(same_application(this, names[key]) for key in sent if key in names)

    def sent_to_company(self, item: Job) -> int:
        """How many jobs of this company were applied to, for the owner to see before one more."""
        store, company = self.ports.outcomes, item.posting.company
        names = store.names()
        sent = [key for key, seen in store.latest().items() if seen.outcome == "applied" and key in names]
        return sum(same_application((company, ""), (names[key][0], "")) for key in sent)

    def persist(self, item: Job, status: OutcomeStatus, reason: str) -> None:
        posting = item.posting
        self.ports.outcomes.record(self.ports.run_id, item.posting.identity, OutcomeRecord(
            status, reason, self.ports.versions, seen_as=(posting.company, posting.title), url=posting.url,
        ))  # fmt: skip

    async def fill_form(self, item: Job, *, visible: bool) -> list[str]:
        """Open the form and fill it up to Submit. Returns what the owner checks."""
        ports, documents = self.ports, self.documents
        assert documents is not None
        await self._close_window()  # the browser profile holds one Chrome at a time
        paths = {name: str(ports.save(item.posting.key, name, data)) for name, data in documents.files.items()}
        self.page = page = await self.form.enter_async_context(ports.open_form(item.posting.url, visible))
        recheck = await ports.fill_form(page, item, documents.pair, paths["resume.pdf"], paths["letter.pdf"])
        await page.arm_confirmation()  # before anyone can click
        return list(recheck)

    async def show(self) -> list[str]:
        """Fill the form again in a window the owner can see: a Chrome without one cannot be handed over."""
        assert self.handed_over is not None
        try:
            return await self.fill_form(self.handed_over, visible=True)
        except (FormUnusable, PageError):
            return [NOT_REFILLED]

    async def submitted(self) -> bool:
        """Whether the open page shows a confirmation that appeared after the handover."""
        try:
            return self.page is not None and await self.page.submitted()
        except PageError:  # the owner may have closed the window
            return False

    async def submit(self) -> bool:
        """Auto submit: one click, and whether the site confirmed it. If not, the owner takes over."""
        try:
            if self.page is None or detect_challenge(await self.page.snapshot()):
                return False
            await self.page.submit()
        except PageError:
            return False
        for _ in range(CONFIRM_LOOKS):
            if await self.submitted():
                self.sent_for_owner = True
                return True
            await asyncio.sleep(CONFIRM_PAUSE_S)
        return False

    async def close_form(self) -> None:
        self.handed_over, self.sent_for_owner = None, False
        await self._close_window()

    async def _close_window(self) -> None:
        form, self.form, self.page = self.form, AsyncExitStack(), None
        await form.aclose()


def error_code(exc: BaseException) -> str:
    """The typed code an error carries, else its type: never its free text."""
    code = getattr(exc, "code", None) or str(exc)
    return code if isinstance(code, str) and _CODE.fullmatch(code) else type(exc).__name__


