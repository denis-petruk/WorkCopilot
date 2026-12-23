"""What one run holds in memory while the graph moves: the postings, the documents and the open form."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Coroutine, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Final, Literal, TypeVar, cast

from job_automation.forms.application.service import FormUnusable
from job_automation.forms.ports import PageError, PagePort
from job_automation.jobs.application.pipeline import Scored
from job_automation.jobs.domain.models import Job, ProviderPosting
from job_automation.jobs.domain.policies import posting_print, same_application
from job_automation.orchestration.run_edges import OutcomeRecord, OutcomeStatus, RunState, maybe_sent
from job_automation.orchestration.run_ports import Documents, PostingOutcome, RunEvent, RunPorts, Step
from job_automation.shared.errors import DomainError
from job_automation.shared.llm import LLMUnavailable

_CODE: Final = re.compile(r"[A-Za-z0-9_]{1,40}(:[A-Za-z0-9_.,-]{1,80}){0,3}")


def folder_key(identity: str) -> str:
    """The short hashed name a posting's files are stored under."""
    return hashlib.sha256(identity.encode()).hexdigest()[:12]


@dataclass
class RunContext:
    """Shared by the nodes of one run. Graph state carries keys and small values only."""

    ports: RunPorts
    found: dict[str, ProviderPosting] = field(default_factory=dict)
    scored: dict[str, Scored] = field(default_factory=dict)
    outcomes: list[PostingOutcome] = field(default_factory=list)
    step: Step = "search"
    job: Job | None = None
    documents: Documents | None = None
    page: PagePort | None = None
    form: AsyncExitStack[bool | None] = field(default_factory=AsyncExitStack)
    handed_over: Scored | None = None  # its form is with the owner, who may already have pressed Submit

    def say(
        self, kind: Literal["searching", "posting", "documents", "form", "waiting", "submitted", "skipped"],
        text: str, item: Scored | None = None,
    ) -> None:
        if item is None:
            return self.ports.say(RunEvent(kind, text))
        posting = item.posting
        self.ports.say(RunEvent(kind, text, item.key, posting.company, posting.title, posting.url))

    def sent_before(self, item: Scored) -> bool:
        """This job, or the same job under another id, was applied to or may have been."""
        this, store = posting_print(item.posting.company, item.posting.title, item.jd), self.ports.outcomes
        prints = store.prints()
        sent = [key for key, seen in store.latest().items() if maybe_sent(seen)]
        return item.identity in sent or any(same_application(this, prints[key]) for key in sent if key in prints)

    def persist(self, item: Scored, status: OutcomeStatus, reason: str) -> None:
        posting = item.posting
        self.ports.outcomes.record(self.ports.run_id, item.identity, OutcomeRecord(
            status, reason, self.ports.versions, item.key,
            seen_as=posting_print(posting.company, posting.title, item.jd), url=posting.url,
        ))  # fmt: skip

    def report(self, key: str, status: OutcomeStatus, reason: str) -> None:
        documents = self.documents
        pair = documents.pair if documents else None
        self.outcomes.append(PostingOutcome(
            key=key, last_step=self.step, status=status, reason=reason,
            flags=(*pair.resume.flags, *pair.letter.flags) if pair else (),
            documents=tuple(sorted(documents.files)) if documents else (),
        ))  # fmt: skip

    async def submitted(self) -> bool:
        """Whether the open page shows a confirmation that appeared after the handover."""
        try:
            return self.page is not None and await self.page.submitted()
        except PageError:  # the owner may have closed the window
            return False

    async def close_form(self) -> None:
        form, self.form, self.page, self.handed_over = self.form, AsyncExitStack(), None, None
        await form.aclose()


def error_code(exc: BaseException) -> str:
    """The typed code an error carries, else its type: never its free text."""
    code = getattr(exc, "code", None) or str(exc)
    return code if isinstance(code, str) and _CODE.fullmatch(code) else type(exc).__name__


Node = TypeVar("Node", bound=Callable[..., Coroutine[Any, Any, Mapping[str, Any]]])


def ends_this_job(step: Step, prefix: Literal["docs", "form"]) -> Callable[[Node], Node]:
    """A step that cannot be done ends this job with a reason, and the run goes on with the next one.

    An outage of the model service is not the job's fault: it ends the run and records nothing.
    """
    def wrap(node: Node) -> Node:
        @wraps(node)
        async def guarded(self: Any, state: RunState) -> Mapping[str, Any]:
            run: RunContext = self.run
            run.step = step
            try:
                return await node(self, state)
            except LLMUnavailable:
                raise
            except FormUnusable as exc:
                reason = exc.reason
            except (DomainError, PageError, ValueError, OSError) as exc:
                reason = error_code(exc)
            return {"outcome": ("skipped", f"{prefix}:{reason}")}

        return cast(Node, guarded)

    return wrap
