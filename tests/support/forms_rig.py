"""The form service on synthetic pages: builders and one rig with a scripted writer."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from job_automation.candidate.domain.models import ApplicationProfile, Candidate, WorkAuthorization
from job_automation.forms.application.service import FormService
from job_automation.forms.domain.page import FormField
from job_automation.forms.domain.profile_answers import code_answer
from job_automation.forms.domain.rules import PostingContext
from job_automation.forms.ports import OpenResponseRequest, PagePort
from job_automation.jobs.domain.models import Job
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


def confirmed_answer(
    field: FormField, candidate: Candidate, posting: PostingContext, above: Sequence[FormField] = ()
) -> str | None:
    """What code alone puts in the field."""
    found = code_answer(field, above, candidate, posting)
    return found.value if found else None


class _Writer:
    """Drafts the scripted answers, and "Drafted text." for anything else it is asked."""

    def __init__(self, answers: dict[str, str]) -> None:
        self.answers = answers
        self.requests: list[OpenResponseRequest] = []

    async def draft(self, request: OpenResponseRequest) -> dict[str, str]:
        self.requests.append(request)
        return {f.id: self.answers.get(f.group or f.id, "Drafted text.") for f in request.questions}

    def seen(self) -> str:
        return "\n".join(r.model_dump_json() for r in self.requests)


class _Rig:
    def __init__(self, tmp_path: Path, *, answers: dict[str, str] | None = None) -> None:
        self.candidate: Candidate = build_candidate(_DATA["candidate"])
        self.job: Job = build_job(
            {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
        )
        self.writer = _Writer(answers or {})
        self.service = FormService(open_writer=self.writer)

    def confirm(self, *entries: WorkAuthorization, **profile: Any) -> None:
        """Replace the application profile with these confirmed authorizations."""
        confirmed = ApplicationProfile(work_authorizations=list(entries), **profile)
        self.candidate = self.candidate.model_copy(update={"application_profile": confirmed})

    def posted_in(self, country: str) -> None:
        posting = self.job.posting.model_copy(update={"country": country})
        self.job = self.job.model_copy(update={"posting": posting})

    async def fill(self, page: PagePort, resume: str = "Backend engineer.") -> tuple[str, ...]:
        """What is left for the owner at the page where the form is handed over."""
        pair = make_pair()
        written = pair.resume.model_copy(update={"text": resume})
        pair = pair.model_copy(update={"resume": written})
        return await self.service.fill(
            page, self.job, pair, self.candidate, resume="resume.pdf", letter="letter.pdf"
        )
