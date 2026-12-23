"""The form service on synthetic pages: builders and one rig with a scripted model."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from job_automation.candidate.domain.models import ApplicationProfile, Candidate, WorkAuthorization
from job_automation.forms.application.service import FillStep, FormCursor, FormService
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.jobs.domain.models import Job
from job_automation.orchestration.form_graph import LangGraphFormToolLoop
from job_automation.resolve.application.service import ResolveService
from job_automation.shared.llm import LLMToolRequest, LLMToolResponse, ToolCallItem
from job_automation.shared.llm_counting import CountingLLMPort
from tests.support.html_page import HtmlPage
from tests.support.sample_data import build_candidate, build_job, make_pair, sample_forms_candidate

_DATA: dict[str, Any] = {"candidate": sample_forms_candidate()}


def _sync(test: Any) -> Any:
    @functools.wraps(test)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        asyncio.run(test(*args, **kwargs))

    return wrapper


def _field(i: str, label: str, *, req: bool = True, value: str = "", bad: bool = False, typ: str = "text") -> str:
    attrs = (
        (" required" if req else "") + (f' value="{value}"' if value else "") + (' aria-invalid="true"' if bad else "")
    )
    return f'<label for="{i}">{label}</label><input id="{i}" type="{typ}"{attrs}>'


def _form(*parts: str, final: bool = False, auth: bool = False, extra: str = "") -> str:
    return f"{extra}<form{' data-final' if final else ''}{' data-auth' if auth else ''}>{''.join(parts)}</form>"


_KNOWN = (_field("fn", "First name"), _field("em", "Email"), _field("ph", "Phone"))


def _select(field_id: str, label: str, options: Sequence[str], *, blank: str | None = None) -> str:
    """A required dropdown; ``blank`` adds an unchosen first option showing that text."""
    first = "" if blank is None else f'<option value="">{blank}</option>'
    rest = "".join(f'<option value="{o}">{o}</option>' for o in options)
    return f'<label for="{field_id}">{label}</label><select id="{field_id}" required>{first}{rest}</select>'


def _authorization(code: str, authorized: bool = True, sponsorship: bool | None = None, **extra: Any) -> (
    WorkAuthorization
):
    facts = {"country_code": code, "authorized": authorized, "requires_sponsorship": sponsorship}
    return WorkAuthorization.model_validate({**facts, "confirmed_at": datetime.now(UTC), **extra})


async def _values(page: HtmlPage) -> dict[str, str]:
    return {f.id: f.value for f in (await page.snapshot()).fields}


class _Model:
    """Reads the page, types the scripted answers if there are any, then says it is done."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        done = sum(1 for message in request.messages if message.role == "tool")
        script: list[tuple[str, dict[str, Any]]] = [("inspect_page", {})]
        if self.answers:
            script.append(("fill_form_fields", {"answers": self.answers}))
        if done >= len(script):
            return LLMToolResponse(content="done", tool_calls=())
        name, arguments = script[done]
        call = ToolCallItem(id=f"c{done}", name=name, arguments=arguments)
        return LLMToolResponse(content="", tool_calls=(call,))


class _Rig:
    def __init__(self, tmp_path: Path, *, answers: dict[str, str] | None = None) -> None:
        self.candidate: Candidate = build_candidate(_DATA["candidate"])
        self.job: Job = build_job(
            "job-0", {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
        )
        self.repo = FileFormRepository(tmp_path / "data")
        self.llm = CountingLLMPort(_Model(answers or {}), record_requests=True)
        self.trace: list[tuple[str, dict[str, str]]] = []
        self.service = FormService(
            candidate=lambda: self.candidate, repository=self.repo, tool_loop=LangGraphFormToolLoop(self.llm),
            trace=lambda name, data: self.trace.append((name, dict(data))),
        )  # fmt: skip

    def confirm(self, *entries: WorkAuthorization, **profile: Any) -> None:
        """Replace the application profile with these confirmed authorizations."""
        confirmed = ApplicationProfile(work_authorizations=list(entries), **profile)
        self.candidate = self.candidate.model_copy(update={"application_profile": confirmed})

    def resolver(self) -> ResolveService:
        def save_profile(profile: ApplicationProfile) -> None:
            self.candidate = self.candidate.model_copy(update={"application_profile": profile})

        return ResolveService(
            repository=self.repo, candidate=lambda: self.candidate, save_profile=save_profile,
            outcomes=None,  # type: ignore[arg-type]  # not used to ask or save
        )  # fmt: skip

    async def fill(self, page: HtmlPage, job: Job | None = None, cursor: FormCursor | None = None) -> FillStep:
        job = job or self.job
        return await self.service.fill(page, job, make_pair(job.job_id), cursor, resume_path="resume.pdf")

    def prompts(self) -> str:
        return "\n".join(m.content for r in self.llm.recorded_requests for m in r.messages)
