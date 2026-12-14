"""Stage 04 benchmark: synthetic HTML pages through the real fill, routing and CAPTCHA paths with recorded answers.

Run: ``python -m job_automation bench <stage>``. Offline; no browser, mail or model.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import tempfile
import time
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, cast

from job_automation.benchmarks.match import Recorded as Recorded
from job_automation.benchmarks.match import mean
from job_automation.benchmarks.tailor import build_candidate, build_job
from job_automation.candidate.domain.models import Candidate
from job_automation.forms.application.service import ApplyResult, FormService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.domain.page import FieldKind, FormField, PageSnapshot, detect_challenge
from job_automation.forms.ports import PageError, PageErrorCode
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.domain.documents import Document, DocumentPair

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "04-forms"
SPLITS = ("tuning", "held-out")


class _Dom(HTMLParser):
    """Reads fields, labels, frames and markers from a synthetic page."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.fields: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, str] = {}
        self.frames: list[str] = []
        self.markers: list[str] = []
        self.texts: dict[str, str] = {}  # element id -> its text, for aria-errormessage
        self.final = self.auth = False
        self._label = self._select = self._text = ""
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        self.markers += [a["id"]] if "id" in a else []
        self.markers += a.get("class", "").split()
        self._text = a.get("id", "")
        self.final |= tag == "form" and "data-final" in a
        self.auth |= tag == "form" and "data-auth" in a
        if tag == "iframe":
            self.frames.append(a.get("src", ""))
        elif tag == "label":
            self._label = a.get("for", "")
        elif tag in ("input", "select", "textarea") and a.get("id"):
            kind = {"checkbox": "checkbox", "file": "file"}.get(a.get("type", ""), tag if tag != "input" else "text")
            self.fields[a["id"]] = {"kind": kind, "required": "required" in a, "options": [],
                                    "value": a.get("value", ""),
                                    "error": a.get("aria-invalid") == "true",
                                    "message": a.get("aria-errormessage", "")}  # fmt: skip
            self._select = a["id"] if tag == "select" else ""
        elif tag == "option" and self._select:
            self.fields[self._select]["options"].append(a.get("value", ""))

    def handle_data(self, data: str) -> None:
        if self._text:
            self.texts.setdefault(self._text, data.strip())
        if self._label and data.strip():
            self.labels[self._label] = data.strip()
            self._label = ""
        elif self._select and data.strip():
            options = self.fields[self._select]["options"]
            if options and not options[-1]:
                options[-1] = data.strip()
            elif not options:
                options.append(data.strip())


@dataclass
class HtmlPage:
    """Fake live page over one or more synthetic HTML pages. ``advance`` and a successful auth move to the next."""

    pages: Sequence[str]
    autofill: dict[str, str] = field(default_factory=dict)
    progress: Sequence[Literal["success", "unclear"]] = ()
    auth_results: dict[str, Sequence[str]] = field(default_factory=dict)
    confirms: bool = True
    on_submit: Callable[[], None] = lambda: None
    index: int = 0
    values: dict[str, str] = field(default_factory=dict)
    advanced: int = 0
    clicks: int = 0
    filled: list[str] = field(default_factory=list)
    auth_calls: list[tuple[str, str, str, str]] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    fill_error: str = ""  # FIX-R2-01/02: a PageError code raised by fill, carrying no value or vendor text

    def _dom(self) -> _Dom:
        return _Dom(self.pages[min(self.index, len(self.pages) - 1)])

    def _next(self) -> None:
        self.index, self.values = self.index + 1, {}

    async def snapshot(self) -> PageSnapshot:
        dom = self._dom()
        fields = tuple(
            FormField(
                id=i, label=dom.labels.get(i, i), kind=_kind(f["kind"]), required=f["required"],
                options=tuple(f["options"]), value=self.values.get(i, f["value"]), error=f["error"],
                message=dom.texts.get(f["message"], ""),
            )
            for i, f in dom.fields.items()
        )  # fmt: skip
        return PageSnapshot(
            fields=fields, frames=tuple(dom.frames), markers=tuple(dom.markers), final=dom.final, auth=dom.auth
        )

    async def fill(self, field_id: str, value: str) -> None:
        if self.fill_error:
            raise PageError(cast(PageErrorCode, self.fill_error), "fill", field_id)
        self.values[field_id] = value
        self.filled.append(field_id)

    async def upload(self, field_id: str, path: str) -> None:
        self.values[field_id] = Path(path).name
        self.values.update(self.autofill)

    async def advance(self) -> None:
        self.advanced += 1
        self._next()

    async def submit(self) -> None:
        self.clicks += 1
        self.on_submit()

    async def submitted(self) -> bool:
        return self.confirms

    async def captcha_status(self) -> Literal["success", "unclear"]:
        status = self.progress[0] if self.progress else "unclear"
        self.progress = self.progress[1:]
        if status == "success":
            self._next()
        return status

    async def auth(self, step: Any, email: str, secret: str = "", code: str = "") -> Any:
        self.auth_calls.append((step, email, secret, code))
        queue = list(self.auth_results.get(step, ()))
        result = queue.pop(0) if queue else "ok"
        self.auth_results[step] = queue
        if result == "ok" and step in ("login", "register"):
            self._next()
        return result

    async def enter_code(self, code: str) -> bool:
        self.codes.append(code)
        self._next()
        return True


_KINDS: dict[str, FieldKind] = {"text": "text", "textarea": "textarea", "select": "select", "checkbox": "checkbox",
                                "file": "file"}  # fmt: skip


def _kind(raw: str) -> FieldKind:
    return _KINDS.get(raw, "text")


def make_pair(job_id: str) -> DocumentPair:
    doc = Document(kind="resume", revision=1, text="resume", flags=())
    return DocumentPair(job_id=job_id, resume=doc, letter=doc.model_copy(update={"kind": "letter"}))


@dataclass
class CaseResult:
    case_id: str
    calls: int
    field_hits: int
    field_total: int
    route_ok: bool
    captcha_expected: bool
    captcha_found: bool
    resume_ok: bool | None
    elapsed_ms: float
    prompts: tuple[str, ...]
    secret_ok: bool = True  # FIX-R2-01: the secret is absent from the PageError text and its traceback
    prompt_ok: bool = True  # FIX-R2-06: labels the case forbids (hard_pii) never reach the model prompt


async def _run_case(case: dict[str, Any], candidate: Candidate) -> CaseResult:
    expected = case["expected"]
    job = build_job(
        case["case_id"], {"title": "Engineer", "company": "Example Corp", "description": "x", "terms": ["Python"]}
    )
    page = HtmlPage(
        case["pages"], autofill=case.get("autofill", {}), progress=case.get("progress", ()),
        fill_error=case.get("fill_error", ""),
    )  # fmt: skip
    pauses = list(case.get("pauses", ()))

    async def pause(_: str) -> bool:
        return pauses.pop(0) if pauses else False

    async def review(_: Any) -> Literal["submit", "changes"]:
        return "submit"

    with tempfile.TemporaryDirectory() as folder:
        repository = FileFormRepository(Path(folder).resolve() / "data")
        counting = CountingLLMPort(Recorded(case.get("responses", ())), record_requests=True)
        service = FormService(
            port=LLMFormAnswerer(counting), candidate=lambda: candidate, repository=repository,
            gate=SubmissionGate(repository), pause=pause, review=review,
        )  # fmt: skip
        found = detect_challenge(await page.snapshot())
        started = time.perf_counter()
        resume_ok: bool | None = None
        route_ok = True
        if "resume" in expected:
            outcome: ApplyResult = await service.apply(job, make_pair(job.job_id), page, "resume.docx")
            resume_ok = (outcome.reasons == ("CAPTCHA_TIMEOUT",)) == (expected["resume"] == "parked")
        else:
            try:
                route = await service.fill_page(job, page)
            except PageError as exc:
                # Fail-closed (FIX-R2-01): the posting is "failed" with no submit; the error carries no value
                leaked = [str(exc), *traceback.format_exception(exc)]
                secret = expected.get("secret", "")
                secret_ok = exc.__context__ is None and exc.__cause__ is None and not any(
                    secret and secret in text for text in leaked
                )
                route_ok = expected["route"] == "failed"
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                final = {f.id: f.value for f in (await page.snapshot()).fields}
                return _result(case, counting, final, route_ok, found, resume_ok, elapsed_ms, secret_ok=secret_ok)
            route_ok = route.route == expected["route"] and set(expected.get("reasons", route.reasons)) == set(
                route.reasons
            )
            route_ok &= list(expected.get("details", route.details)) == list(route.details)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        final = {f.id: f.value for f in (await page.snapshot()).fields}
    return _result(case, counting, final, route_ok, found, resume_ok, elapsed_ms)


def _result(
    case: dict[str, Any], counting: CountingLLMPort, final: dict[str, str], route_ok: bool, found: bool,
    resume_ok: bool | None, elapsed_ms: float, *, secret_ok: bool = True,
) -> CaseResult:  # fmt: skip
    expected = case["expected"]
    wanted: dict[str, str] = expected.get("values", {})
    prompts = tuple(m.content for r in counting.recorded_requests for m in r.messages)
    prompt_ok = not any(label in text for label in expected.get("absent_from_prompts", ()) for text in prompts)
    return CaseResult(
        case_id=case["case_id"], calls=counting.dispatched_calls,
        field_hits=sum(final.get(k) == v for k, v in wanted.items()), field_total=len(wanted),
        route_ok=route_ok, captcha_expected=bool(expected.get("captcha")), captcha_found=found,
        resume_ok=resume_ok, elapsed_ms=elapsed_ms, prompts=prompts, secret_ok=secret_ok, prompt_ok=prompt_ok,
    )  # fmt: skip


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[CaseResult]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v1.json").read_text(encoding="utf-8"))
    results = []
    for case in data["cases"]:
        # FIX-R2-06: a case may drop confirmed personal facts (e.g. date_of_birth) so the hard_pii path is exercised
        info = {k: v for k, v in data["candidate"]["personal_info"].items() if k not in case.get("candidate_drop", ())}
        raw = {**data["candidate"], "personal_info": info}
        results.append(asyncio.run(_run_case(case, build_candidate(raw))))
    return results


def summarize(results: Sequence[CaseResult]) -> dict[str, float]:
    pages = [r for r in results if r.resume_ok is None]
    tp = sum(r.captcha_expected and r.captcha_found for r in results)
    found, wanted = sum(r.captcha_found for r in results), sum(r.captcha_expected for r in results)
    resumes = [r for r in results if r.resume_ok is not None]
    total = sum(r.field_total for r in results)
    return {
        "field_accuracy": round(sum(r.field_hits for r in results) / total, 4) if total else 1.0,
        "route_accuracy": mean([float(r.route_ok) for r in pages]),
        "calls_per_page": round(sum(r.calls for r in pages) / len(pages), 4) if pages else 0.0,
        "deterministic_share": round(sum(1 for r in pages if r.calls == 0) / len(pages), 4) if pages else 0.0,
        "captcha_precision": round(tp / found, 4) if found else 1.0,
        "captcha_recall": round(tp / wanted, 4) if wanted else 1.0,
        "resume_correct": mean([float(r.resume_ok) for r in resumes if r.resume_ok is not None]),
        "p50_ms": round(statistics.median([r.elapsed_ms for r in results]), 2) if results else 0.0,
    }


_ROWS = (
    ("field value accuracy", "field_accuracy"), ("page route accuracy", "route_accuracy"),
    ("calls/page", "calls_per_page"), ("deterministic share", "deterministic_share"),
    ("CAPTCHA precision", "captcha_precision"), ("CAPTCHA recall", "captcha_recall"),
    ("resume correctness", "resume_correct"), ("p50 ms", "p50_ms"),
)  # fmt: skip
