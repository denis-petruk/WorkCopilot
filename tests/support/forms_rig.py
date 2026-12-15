"""Shared test helpers extracted from the former test_forms."""

from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path
from typing import Any, Literal

from job_automation.benchmarks.forms import CASES_ROOT, Recorded
from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.candidate.domain.models import Candidate
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.service import FormService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.domain.profile_answers import PostingContext
from job_automation.forms.ports import MailNotAuthorized, ProfileWriteError, Purpose
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.jobs.domain.models import Job
from job_automation.shared.llm_counting import CountingLLMPort

_DATA: dict[str, Any] = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))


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


class _Keys:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def get(self, ref: str) -> str | None:
        return self.store.get(ref)

    def set(self, ref: str, secret: str) -> None:
        self.store[ref] = secret


class _Mail:
    def __init__(self, *, authorized: bool = True) -> None:
        self.asked: list[tuple[str, str]] = []
        self.authorized = authorized
        self.codes: dict[Purpose, str] = {
            "verification": "482913",
            "login_code": "482913",
            "recovery": "reset-77",
        }

    async def message(self, site: str, purpose: Purpose) -> str | None:
        self.asked.append((site, purpose))
        if not self.authorized:
            raise MailNotAuthorized
        return self.codes[purpose]


class _Prompt:
    """Fake `PronounPrompt`: records the options of every ask."""

    def __init__(self, answer: str | None) -> None:
        self.answer, self.calls = answer, []  # type: str | None, list[tuple[str, ...]]

    def ask_pronouns(self, options: tuple[str, ...]) -> str | None:
        self.calls.append(options)
        return self.answer


class _Writer:
    """Fake `ProfileWriter`: updates the rig candidate so a reload is observable."""

    def __init__(self, rig: _Rig, *, fails: bool) -> None:
        self.rig, self.fails = rig, fails

    def save_pronouns(self, pronouns: str) -> None:
        if self.fails:
            raise ProfileWriteError("disk full")
        profile = self.rig.candidate.application_profile
        if profile.pronouns is None:
            self.rig.candidate = self.rig.candidate.model_copy(
                update={"application_profile": profile.model_copy(update={"pronouns": pronouns})}
            )


class _Rig:
    def __init__(
        self, tmp_path: Path, responses: list[dict[str, Any]] | None = None, *, review: str = "submit",
        posting: PostingContext | None = None, answers: dict[str, str] | None = None,
        pronoun_answer: str | None = None, with_prompt: bool = True, writer_fails: bool = False,
    ) -> None:  # fmt: skip
        if answers is not None and responses is None:  # scripted model answers per field id
            responses = [{"answers": [{"id": i, "value": v} for i, v in answers.items()]}]
        self.posting = posting
        self.candidate: Candidate = build_candidate(_DATA["candidate"])
        self.job: Job = build_job(
            "job-0", {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
        )
        self.repo = FileFormRepository(tmp_path / "data")
        self.gate = SubmissionGate(self.repo)
        self.llm = CountingLLMPort(Recorded(responses or []), record_requests=True)
        self.pauses: list[str] = []
        self.answers: list[bool] = [True]
        self.reviews: list[str] = [review]
        self.trace: list[tuple[str, dict[str, str]]] = []
        self.keys, self.mail = _Keys(), _Mail()
        self.account = AccountService(accounts=self.repo, keys=self.keys, mail=self.mail, pause=self._pause)
        self.prompt = _Prompt(pronoun_answer) if with_prompt else None
        self.service = FormService(
            port=LLMFormAnswerer(self.llm), candidate=lambda: self.candidate, repository=self.repo,
            gate=self.gate, pause=self._pause, review=self._review, account=self.account,
            trace=lambda name, data: self.trace.append((name, dict(data))),
            pronoun_prompt=self.prompt, profile_writer=_Writer(self, fails=writer_fails),
        )  # fmt: skip

    async def _pause(self, reason: str) -> bool:
        self.pauses.append(reason)
        return self.answers.pop(0) if self.answers else False

    async def _review(self, rows: Any) -> Literal["submit", "changes"]:
        return self.reviews.pop(0) if self.reviews else "submit"  # type: ignore[return-value]

    def prompts(self) -> str:
        return "\n".join(m.content for r in self.llm.recorded_requests for m in r.messages)
