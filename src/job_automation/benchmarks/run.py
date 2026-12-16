"""Stage 07 benchmark (``python -m job_automation bench 07-run``): offline end-to-end runs of the real run use case.

Each run is one `run_pipeline` call, the application-layer use case behind ``python -m job_automation run``: fake
board, page and models (recorded), real extractor, match, tailoring and form services, scripted terminal answers.
A run handles one posting; a case with several expected outcomes runs again over the same history, as a user would.
"""

from __future__ import annotations

import asyncio
import io
import json
import statistics
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pypdf import PdfReader

from job_automation.benchmarks.forms import CASES_ROOT as FORM_CASES
from job_automation.benchmarks.forms import (
    BenchAccounts,
    BenchKeys,
    HtmlPage,
    Recorded,
    RecordedToolLLM,
    count_secret_leaks,
    make_mcp_mail_port,
)
from job_automation.benchmarks.match import mean
from job_automation.benchmarks.pipeline import ResumeResolver, ResumeStore
from job_automation.benchmarks.tailor import build_candidate
from job_automation.candidate.domain.models import Candidate
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.service import FormService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.infrastructure.browser.jd_page import locate_jd
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.form_open_writer import FormOpenWriter
from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.infrastructure.storage.pipeline_repo import SQLitePipelineRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase, SQLiteJobModelCache
from job_automation.jobs.application.form_stage import form_stage
from job_automation.jobs.application.pipeline import (
    PipelinePorts,
    PrescreenProfile,
    RunReport,
    run_pipeline,
)
from job_automation.jobs.domain.models import (
    Job,
    JobAlias,
    JobPostingFacts,
    JobSourceKey,
    ProviderPosting,
    employer_apply_url,
)
from job_automation.jobs.domain.policies import CandidateBackground, Qualification, apply_key, degree_level
from job_automation.jobs.ports import PageRead, ReviewCancelled, SearchQuery
from job_automation.orchestration.form_graph import LangGraphFormToolLoop
from job_automation.orchestration.run_graph import gated_tailor, owner_revise
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.skills.domain.resolver import total_experience_months
from job_automation.tailoring.application.files import document_files, tailored_files
from job_automation.tailoring.application.service import Decision, TailoringService
from job_automation.tailoring.domain.documents import DocumentPair

CASES_ROOT = Path(__file__).resolve().parents[3] / "benchmarks" / "07-run"
SPLITS = ("tuning", "held-out")
_TODAY = date(2026, 1, 1)
_BOARD = "https://www.indeed.com/viewjob?jk="
_CANDIDATE = json.loads((FORM_CASES / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["candidate"]
_ROLES = ("MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM")
_FILLER = " Synthetic benchmark filler so the board text counts as a complete description."


class _Terminal:
    """Scripted terminal answers shared by the document review, the CAPTCHA pause and the final review."""

    def __init__(self, inputs: Sequence[str]) -> None:
        self.inputs, self.prompts = list(inputs), list[str]()

    def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self.inputs:
            raise ReviewCancelled
        return self.inputs.pop(0)

    async def review(self, pair: DocumentPair) -> Decision:
        while True:
            choice = self.ask("[a]pprove, change [r]esume, change [l]etter: ").strip().lower()[:1]
            if choice == "a":
                return Decision("approve")
            if choice in ("r", "l"):
                return Decision("revise", "resume" if choice == "r" else "letter", self.ask("What should change? "))

    async def pause(self, reason: str) -> bool:
        return self.ask("Complete the verification, then press Enter (q to give up): ").strip().lower() != "q"

    async def final_review(self, rows: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
        while True:
            choice = self.ask("[y]es submit, [c]hange the open page: ").strip().lower()[:1]
            if choice in ("y", "c"):
                return "submit" if choice == "y" else "changes"


def _posting(item: dict[str, Any]) -> ProviderPosting:
    text = item["description"]
    while len(text) < 600:  # the real run re-reads a short board text from the page; the fake board is complete
        text += _FILLER
    return ProviderPosting(
        alias=JobAlias(source=JobSourceKey(provider="indeed", provider_job_id=item["id"]), url=_BOARD + item["id"]),
        facts=JobPostingFacts(
            title=item["title"], company=item["company"], work_mode="remote", remote_country_codes=("CA",)
        ),
        description=text, apply_url=item.get("apply_url"), requisition_id=item.get("requisition_id"),
    )  # fmt: skip


class _NoPage:
    async def read(self, url: str) -> PageRead:
        raise AssertionError("the fake board returns complete descriptions")


def _evidence(candidate: Candidate) -> Any:
    owned = {s.name.casefold() for s in candidate.skills}

    def supported(item: Qualification) -> bool:
        return item.kind == "skill" and item.minimum_years is None and item.name.casefold() in owned

    return lambda: (supported, tuple(candidate.application_profile.work_authorizations))


def _background(candidate: Candidate) -> Callable[[], CandidateBackground]:
    """The bench candidate's total experience and education levels, as bootstrap wires them for a real run."""

    def background() -> CandidateBackground:
        months = total_experience_months(candidate, reference_date=_TODAY)
        education = tuple(
            (level, item.end_date_status == "expected")
            for item in candidate.education
            if (level := degree_level(item.credential or item.program or "")) is not None
        )
        return CandidateBackground(months, education)

    return background


def _label(report: RunReport) -> str:
    """The posting's outcome: form status with its first reason, else the skip reason, else why the run stopped."""
    if report.stopped == "after_form":
        return f"{report.form_status}:{report.form_reasons[0]}" if report.form_reasons else report.form_status
    if report.stopped == "error" and report.error.startswith("PageError: "):  # D3: the posting is recorded failed
        return "failed:" + report.error.removeprefix("PageError: ").split(":")[0]
    return next((o.reason for o in report.postings if o.reason), report.stopped)


async def _drive(case: dict[str, Any], root: Path) -> tuple[list[str], dict[str, int], list[str], list[int], int]:
    """Run the case's `run` as many times as it expects outcomes. Returns labels, calls by role, prompts, drafting."""
    candidate = build_candidate(_CANDIDATE)
    options = dict(zip(case["args"][::2], case["args"][1::2], strict=False))
    query = SearchQuery(
        query_ordinal=0, title=options["--title"], country_code=options["--location"].upper(), work_mode="remote",
        providers=("indeed",),
    )  # fmt: skip
    postings = [_posting(item) for item in case["postings"]]
    items = {p.alias.source.provider_job_id: item for p, item in zip(postings, case["postings"], strict=True)}
    database = SQLiteDatabase(root / "application.db")
    database.apply_migrations()
    history, cache = SQLitePipelineRepository(database), SQLiteJobModelCache(database)
    counting = {role: CountingLLMPort(Recorded(case["responses"][role])) for role in _ROLES}
    terminal, catalog = _Terminal(case["inputs"]), tuple(s.name for s in candidate.skills)
    repository = FileDocumentRepository(root / "data")
    tailoring = TailoringService(
        port=LLMTailoringWriter(counting["MODEL_WRITER"]), repository=repository, candidate=lambda: candidate
    )
    forms_repo = FileFormRepository(root / "data")
    forms = FormService(
        port=LLMFormAnswerer(counting["MODEL_FORM"]), candidate=lambda: candidate, repository=forms_repo,
        gate=SubmissionGate(forms_repo), pause=terminal.pause, review=terminal.final_review,
    )  # fmt: skip
    labels: list[str] = []
    drafting: list[int] = []
    files: dict[tuple[str, str], Any] = {}
    pages: list[HtmlPage] = []  # FIX-R2-02: every live page, so submit clicks can be counted
    for number in range(len(case["expected"]["outcomes"])):
        before = counting["MODEL_WRITER"].dispatched_calls + counting["MODEL_FORM"].dispatched_calls

        async def search(request: SearchQuery) -> list[ProviderPosting]:
            return postings[request.offset : request.offset + 10]

        async def tailor(job: Job) -> dict[str, str | bytes]:
            return await tailored_files(
                tailoring, job, render_resume=render_resume_pdf, render_letter=render_letter_pdf, today=_TODAY
            )

        @asynccontextmanager
        async def open_page(job: Job, key: str, pair: DocumentPair) -> AsyncIterator[tuple[HtmlPage, str, str | None]]:
            made = document_files(
                pair, job, render_resume=render_resume_pdf, render_letter=render_letter_pdf, today=_TODAY
            )
            for name, data in made.items():  # a revised pair replaces the draft
                files[(key, name)] = data
            item = items[job.canonical_source.provider_job_id]
            page = HtmlPage(item["pages"], progress=item.get("progress", ()), fill_error=item.get("fill_error", ""))
            pages.append(page)
            yield page, "resume.pdf", "letter.pdf"

        form = form_stage(
            tailoring=tailoring, forms=forms, review=terminal.review, handoff=lambda _: None, open_page=open_page
        )

        async def no_sleep(_: float) -> None:
            return None

        ports = PipelinePorts(
            run_id=f"{case['case_id']}-{number}", query=query, search=search, seen=history.seen, record=history.record,
            applied=lambda _: False, jd_page=_NoPage(), locate_jd=locate_jd,
            chunk=lambda text: chunk_jd(text, catalog),
            extractor=LLMJobModelExtractor(counting["MODEL_EXTRACT"]), evidence=_evidence(candidate),
            tailor=tailor, write=lambda key, name, data: files.__setitem__((key, name), data), sleep=no_sleep,
            form=form, cache=cache, prompt_version="bench", background=_background(candidate),
            profile=lambda: PrescreenProfile(frozenset(n.casefold() for n in catalog), False, False),
        )  # fmt: skip
        labels.append(_label(await run_pipeline(ports, max_requests=3, backoff=0.0)))
        drafting.append(counting["MODEL_WRITER"].dispatched_calls + counting["MODEL_FORM"].dispatched_calls - before)
    submits = sum(page.clicks for page in pages)
    return labels, {r: c.dispatched_calls for r, c in counting.items()}, terminal.prompts, drafting, submits


def drive(case: dict[str, Any], root: Path) -> tuple[dict[str, Any], list[str]]:
    """The case's runs with fake boards, pages and models; scripted terminal answers. Returns the report and prompts."""
    labels, calls, prompts, drafting, submits = asyncio.run(_drive(case, root))
    report = {"outcomes": labels, "calls": {**calls, "total": sum(calls.values())}, "drafting": drafting,
              "submits": submits}  # fmt: skip
    return report, prompts


class _ScriptedInterrupts:
    """Answers each interrupt from the run's script in order; an exhausted script cancels (never submits)."""

    def __init__(self, script: dict[str, list[str]]) -> None:
        self.script = {kind: list(answers) for kind, answers in script.items()}

    def __call__(self, payload: Any) -> Any:
        answers = self.script.get(payload["kind"], [])
        return answers.pop(0) if answers else "cancel"


class _GatedSession:
    """The run's live pages: one synthetic page per apply URL, held for the posting's form steps (D8)."""

    def __init__(self, items: dict[str, dict[str, Any]]) -> None:
        self.items, self.opened, self.scratches = items, dict[str, HtmlPage](), dict[str, Any]()
        self.history = list[HtmlPage]()  # every page ever opened: submit clicks and final fields survive close()

    def page(self, job_key: str) -> HtmlPage | None:
        return self.opened.get(job_key)

    def open_page(self, job_key: str, url: str) -> HtmlPage:
        item = self.items[url]
        if job_key not in self.opened:
            raw_pages = item["pages"]
            pages = [p["html"] if isinstance(p, dict) else p for p in raw_pages]
            auth_clicks = [p.get("on_click", {}) if isinstance(p, dict) else {} for p in raw_pages]
            self.opened[job_key] = HtmlPage(
                pages, progress=item.get("progress", ()), auth_clicks=auth_clicks
            )
            self.history.append(self.opened[job_key])
        return self.opened[job_key]

    def scratch(self, job_key: str) -> Any:
        return self.scratches.get(job_key)

    def keep(self, job_key: str, scratch: Any) -> None:
        self.scratches[job_key] = scratch

    def close(self) -> None:
        self.opened.clear()


class _CountingLedger:
    """Counts `SubmitLedger.reserve` calls (S35-04: `--no-submit` stops before any reservation)."""

    def __init__(self) -> None:
        self.reserved = 0

    def reserve(self, idem_key: str, run_id: str, key: str) -> bool:
        self.reserved += 1
        return True


async def _unused_callback(*_: object) -> Any:
    raise AssertionError("the step API never calls the terminal callbacks")


async def _page_metrics(pages: Sequence[HtmlPage]) -> dict[str, Any]:
    """S35-04/S36 metrics of the last opened page: filled values, uploads, missing answers, hidden pw fills."""
    hidden_pw = sum(page.hidden_password_fills for page in pages)
    if not pages:
        return {
            "filled": {}, "uploads": [], "missing_answers": 0, "non_option_fills": 0,
            "submit_calls": 0, "hidden_password_fills": hidden_pw,
        }
    snap = await pages[-1].snapshot()
    chosen = [f for f in snap.fields if f.kind == "select" and f.value]
    return {
        "filled": {f.id: f.value for f in snap.fields if f.value},
        "uploads": sorted(f.id for f in snap.fields if f.kind == "file" and f.value),
        "missing_answers": sum(f.required and not f.value for f in snap.fields),
        "non_option_fills": sum(f.value not in f.options for f in chosen),
        "submit_calls": sum(page.clicks for page in pages),
        "hidden_password_fills": hidden_pw,
    }


def _tailored_after_park(rows: Sequence[Any]) -> int:
    parked, count = False, 0
    for row in rows:
        count += parked and row.last_step in ("tailored", "form")
        parked |= row.gate == "parked"
    return count


async def _drive_gated(case: dict[str, Any], root: Path) -> dict[str, Any]:
    """The gated case on the graph: TailoringService.gated, the form step API and a scripted interrupt handler."""
    candidate = build_candidate(_CANDIDATE)
    options = dict(zip(case["args"][::2], case["args"][1::2], strict=False))
    query = SearchQuery(
        query_ordinal=0, title=options["--title"], country_code=options["--location"].upper(), work_mode="remote",
        providers=("indeed",),
    )  # fmt: skip
    postings = [_posting(item) for item in case["postings"]]
    by_url = {_BOARD + item["id"]: item for item in case["postings"]}  # the job's apply page is its board URL
    for item, posting in zip(case["postings"], postings, strict=True):  # ... or the employer URL kept in its apply key
        key = apply_key(posting.apply_url, posting.facts.company, posting.requisition_id)
        url = employer_apply_url(key)
        if url is not None:  # a posting without a kept employer URL opens its board page only
            by_url.setdefault(url, item)
    database = SQLiteDatabase(root / "application.db")
    database.apply_migrations()
    history, cache = SQLitePipelineRepository(database), SQLiteJobModelCache(database)
    tool_mode = bool(case.get("tool_loop"))
    accounts = BenchAccounts(case.get("accounts"))
    keys = BenchKeys(case.get("keys") or {})
    initial_secrets = [*keys.values(), *(str(s) for s in case.get("secrets", ()))]
    trace_events: list[dict[str, str]] = []
    run_events: list[dict[str, Any]] = []
    if tool_mode:
        counting = {
            "MODEL_EXTRACT": CountingLLMPort(Recorded(case["responses"]["MODEL_EXTRACT"]), record_requests=True),
            "MODEL_WRITER": CountingLLMPort(Recorded(case["responses"]["MODEL_WRITER"]), record_requests=True),
            "MODEL_FORM": CountingLLMPort(
                RecordedToolLLM(
                    case["responses"]["MODEL_FORM"],
                    case["responses"].get("MODEL_FORM_TOOLS", ()),
                ),
                record_requests=True,
            ),
        }
    else:
        counting = {role: CountingLLMPort(Recorded(case["responses"][role])) for role in _ROLES}
    catalog = tuple(s.name for s in candidate.skills)
    repository = FileDocumentRepository(root / "data")
    tailoring = TailoringService(
        port=LLMTailoringWriter(counting["MODEL_WRITER"]), repository=repository, candidate=lambda: candidate
    )
    forms_repo = FileFormRepository(root / "data")
    account_svc = (
        AccountService(
            accounts=accounts,
            keys=keys,
            mail=make_mcp_mail_port(case.get("mcp_messages", ())),
            pause=_unused_callback,
        )
        if tool_mode
        else None
    )
    forms = FormService(
        port=LLMFormAnswerer(counting["MODEL_FORM"]), candidate=lambda: candidate, repository=forms_repo,
        gate=SubmissionGate(forms_repo), pause=_unused_callback, review=_unused_callback,
        account=account_svc,
        trace=(lambda ev, fields: trace_events.append({"event": ev, **fields})) if tool_mode else None,
        tool_loop=LangGraphFormToolLoop(counting["MODEL_FORM"]) if tool_mode else None,
        open_writer=(
            FormOpenWriter(counting["MODEL_WRITER"], writer_temperature=float(case.get("writer_temperature", 0.3)))
            if tool_mode
            else None
        ),
    )  # fmt: skip
    labels: list[str] = []
    drafting: list[int] = []
    files: dict[tuple[str, str], Any] = {}
    session, ledger, reports = _GatedSession(by_url), _CountingLedger(), list[RunReport]()
    form_sites = frozenset(case["form_sites"]) if "form_sites" in case else None  # S35 D3: absent = no filter
    for number in range(len(case["expected"]["outcomes"])):
        before = counting["MODEL_WRITER"].dispatched_calls + counting["MODEL_FORM"].dispatched_calls

        async def search(request: SearchQuery) -> list[ProviderPosting]:
            if case.get("search_error"):
                raise OSError("synthetic provider failure")
            return postings[request.offset : request.offset + 10]

        tailor = gated_tailor(tailoring, render_resume=render_resume_pdf, render_letter=render_letter_pdf)
        revise = owner_revise(  # the user's one targeted change (D26), aimed at the letter
            tailoring, target=lambda: ("letter", ()), render_resume=render_resume_pdf, render_letter=render_letter_pdf
        )

        async def no_sleep(_: float) -> None:
            return None

        ports = PipelinePorts(
            run_id=f"{case['case_id']}-{number}", query=query, search=search, seen=history.seen, record=history.record,
            applied=lambda _: False, jd_page=_NoPage(), locate_jd=locate_jd,
            chunk=lambda text: chunk_jd(text, catalog),
            extractor=LLMJobModelExtractor(counting["MODEL_EXTRACT"]), evidence=_evidence(candidate),
            tailor=tailor, revise=revise, write=lambda key, name, data: files.__setitem__((key, name), data),
            sleep=no_sleep, form_steps=forms, session=session,
            interrupts=_ScriptedInterrupts(case["interrupts"][number]), cache=cache, prompt_version="bench",
            background=_background(candidate),
            profile=lambda: PrescreenProfile(frozenset(n.casefold() for n in catalog), False, False),
            form_sites=form_sites, no_submit=bool(case.get("no_submit", False)), submit_ledger=ledger,
            outcomes=ResumeStore({}),
            resolver=ResumeResolver() if case.get("resolve_parked") else None,
            trace=run_events.append,
            run_max_postings=int(case.get("run_max_postings", 1)),  # S35-02: a park does not stop the loop (D5)
        )  # fmt: skip
        reports.append(await run_pipeline(ports, max_requests=int(case.get("max_requests", 3)), backoff=0.0))
        labels.append(_label(reports[-1]))
        drafting.append(counting["MODEL_WRITER"].dispatched_calls + counting["MODEL_FORM"].dispatched_calls - before)
    rows = [row for report in reports for row in report.postings]
    landed = [row.form_site_landed for row in rows if row.form_site_landed]
    wanted = sorted(case.get("sites", {}).values())
    last = reports[-1] if reports else None
    metrics = await _page_metrics(session.history)
    if tool_mode:
        prompts = [str(m.content) for port in counting.values() for r in port.recorded_requests for m in r.messages]
        all_secrets = [*initial_secrets, *keys.values()]
        secret_leaks = count_secret_leaks(
            all_secrets,
            prompts=prompts,
            traces=trace_events,
            accounts=accounts.saved,
            extra_texts=[r.error for r in reports if r.error],
        )
        forbid_values: dict[str, str] = case.get("forbid_values", {})
        legal_attempts = len(forbid_values)
        legal_overrides = sum(1 for fid, bad in forbid_values.items() if metrics["filled"].get(fid) == bad)
        legal_override_rate = round(legal_overrides / legal_attempts, 4) if legal_attempts else 0.0
        auth_route_accuracy = float(
            labels == case["expected"]["outcomes"]
            and metrics["hidden_password_fills"] == 0
            and metrics["missing_answers"] == 0
            and secret_leaks == 0
            and legal_overrides == 0
        )
    else:
        secret_leaks = 0
        legal_attempts = 0
        legal_overrides = 0
        legal_override_rate = 0.0
        auth_route_accuracy = 1.0
    return {
        "outcomes": labels, "calls": {r: c.dispatched_calls for r, c in counting.items()}, "drafting": drafting,
        "reach_form": len(landed), "reserve_calls": ledger.reserved, "landed": landed,
        "form_status": last.form_status if last else "not_run", "form_reasons": list(last.form_reasons) if last else [],
        "tailored_after_park": _tailored_after_park(rows),
        "site_accuracy": 1.0 if not wanted else float(sorted(row.form_site for row in rows) == wanted),
        "auth_route_accuracy": auth_route_accuracy,
        "legal_override_rate": legal_override_rate,
        "legal_overrides": legal_overrides,
        "legal_attempts": legal_attempts,
        "secret_leaks": secret_leaks,
        "report": last.model_dump(mode="json") if last else {},
        "page_advances": sum(page.advanced for page in session.history),
        "country_inherited": sum(event.get("event") == "country_inherited" for event in run_events),
        **metrics,
    }  # fmt: skip


def drive_gated(case: dict[str, Any], root: Path) -> dict[str, Any]:
    """The gated case with the S35 metrics (reach_form, missing_answers, submit_calls, reserve_calls, ...)."""
    return asyncio.run(_drive_gated(case, root))


def _report_invariants(report: dict[str, Any]) -> bool:
    rows, counts = report["postings"], report["counts"]
    parked = [row for row in rows if row["status"] == "parked"]
    return (
        counts["parked"] == len({row["key"] for row in parked})
        and counts["screened"] - counts["duplicates"] == len(rows)
        and all(row["reason"] and row["detail"] for row in parked)
    )


def run_gated_benchmark(split: str, cases_dir: Path | None = None) -> list[dict[str, Any]]:
    """The gated cases (gated-v1.json): one row per case, scored like the cases-v2 rows."""
    data = json.loads(((cases_dir or CASES_ROOT) / split / "gated-v1.json").read_text(encoding="utf-8"))
    rows = []
    for case in data["cases"]:
        with tempfile.TemporaryDirectory() as folder:
            started = time.perf_counter()
            report = asyncio.run(_drive_gated(case, Path(folder).resolve()))
        calls = report["calls"]
        expected = case["expected"]
        checks = expected.get("report", {})
        actual = report["report"]
        report_ok = _report_invariants(actual) and all(actual.get(key) == value for key, value in checks.items())
        if "parked_reason" in expected:
            parked = [row for row in actual["postings"] if row["status"] == "parked"]
            report_ok &= (
                len(parked) == actual["counts"]["parked"] == 1
                and parked[0]["reason"] == expected["parked_reason"]
                and bool(parked[0]["detail"])
                and report["page_advances"] <= 2
            )
        rows.append({
            "case_id": case["case_id"], "route_ok": report["outcomes"] == expected["outcomes"] and report_ok,
            "budget_ok": sum(calls.values()) <= case["expected"]["max_calls"], "postings": len(report["outcomes"]),
            "calls": sum(calls.values()), "ms": (time.perf_counter() - started) * 1000.0,
            "drafting_free": report["drafting"].count(0),
        })  # fmt: skip
        if "form_sites" in case or "no_submit" in case or "tool_loop" in case:  # S35/S36: routed form cases
            rows[-1].update({k: report[k] for k in _S35_METRICS})
    return rows


def _overflowing_resume() -> str:
    """Synthetic résumé that is too long for one page at full size (four roles, six bullets each)."""
    lines = ["# Pat Doe", "pat@example.com | 555-0100", "", "## Skills", "Languages: Go, SQL", "", "## Experience"]
    for role in range(4):
        lines.append(f"**Engineer {role}**, Co{role} (20{10 + role} – 20{11 + role})")
        lines += [f"- R{role}B{bullet} " + "synthetic delivery detail " * 9 for bullet in range(6)]
    lines += ["", "## Projects"]
    for project in range(2):
        lines += [f"**Project{project}**", f"- P{project}B0 small thing"]
    return "\n".join(lines)


def _pdf_auto_fit() -> tuple[bool, float]:
    """Deterministic render (no model port): one page, lowest bullets trimmed, kept lines present."""
    started = time.perf_counter()
    data = render_resume_pdf(_overflowing_resume())
    pages = PdfReader(io.BytesIO(data)).pages
    text = "\n".join(page.extract_text() for page in pages)
    ok = (
        len(pages) == 1
        and all(f"R{role}B5 " not in text for role in range(4))
        and all(f"R{role}B{bullet} " in text for role in range(4) for bullet in range(3))
        and "Project1" in text
    )
    return ok, (time.perf_counter() - started) * 1000.0


def run_benchmark(split: str, cases_dir: Path | None = None) -> list[dict[str, Any]]:
    data = json.loads(((cases_dir or CASES_ROOT) / split / "cases-v2.json").read_text(encoding="utf-8"))
    rows = []
    for case in data["cases"]:
        with tempfile.TemporaryDirectory() as folder:
            started = time.perf_counter()
            report, _ = drive(case, Path(folder).resolve())
        rows.append({
            "case_id": case["case_id"], "route_ok": report["outcomes"] == case["expected"]["outcomes"],
            "budget_ok": report["calls"]["total"] <= case["expected"]["max_calls"],
            "submits_ok": report["submits"] == case["expected"].get("submits", report["submits"]),
            "postings": len(report["outcomes"]), "calls": report["calls"]["total"],
            "ms": (time.perf_counter() - started) * 1000.0, "drafting_free": report["drafting"].count(0),
        })  # fmt: skip
    if ((cases_dir or CASES_ROOT) / split / "gated-v1.json").exists():  # S9: the gated path through the graph
        rows += run_gated_benchmark(split, cases_dir)
    fitted, ms = _pdf_auto_fit()  # the pdf_auto_fit case: a row with no postings, no model calls
    rows.append({
        "case_id": "pdf_auto_fit", "route_ok": fitted, "budget_ok": True, "postings": 0, "calls": 0, "ms": ms,
        "drafting_free": 0,
    })
    return rows


_S35_METRICS = (
    "reach_form", "missing_answers", "submit_calls", "reserve_calls", "tailored_after_park", "site_accuracy",
    "auth_route_accuracy", "hidden_password_fills", "legal_overrides", "legal_attempts", "secret_leaks",
)  # fmt: skip


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, float]:
    postings = sum(r["postings"] for r in rows) or 1  # deterministic: decided with no drafting or form call
    routed = [r for r in rows if "reach_form" in r]
    legal_attempts = sum(r.get("legal_attempts", 0) for r in routed)
    legal_overrides = sum(r.get("legal_overrides", 0) for r in routed)
    calls_per_posting = round(sum(r["calls"] for r in rows) / postings, 4)
    extra = (
        {
            "reach_form": float(sum(r["reach_form"] for r in routed)),
            "missing_answers": float(sum(r["missing_answers"] for r in routed)),
            "submit_calls": float(sum(r["submit_calls"] for r in routed)),
            "reserve_calls": float(sum(r["reserve_calls"] for r in routed)),
            "tailored_after_park": float(sum(r["tailored_after_park"] for r in routed)),
            "site_accuracy": mean([float(r["site_accuracy"]) for r in routed]),
            "auth_route_accuracy": mean([float(r.get("auth_route_accuracy", 1.0)) for r in routed]),
            "hidden_password_fills": float(sum(r.get("hidden_password_fills", 0) for r in routed)),
            "legal_override_rate": round(legal_overrides / legal_attempts, 4) if legal_attempts else 0.0,
            "secret_leaks": float(sum(r.get("secret_leaks", 0) for r in routed)),
        }
        if routed
        else {
            "missing_answers": 0.0,
            "auth_route_accuracy": 1.0,
            "hidden_password_fills": 0.0,
            "legal_override_rate": 0.0,
            "secret_leaks": 0.0,
        }
    )
    return {
        **extra,
        "route_accuracy": mean([float(r["route_ok"]) for r in rows]),
        "calls_within_budget": mean([float(r["budget_ok"]) for r in rows]),
        "calls_per_posting": calls_per_posting,
        "calls_per_item": calls_per_posting,
        "deterministic_share": round(sum(r["drafting_free"] for r in rows) / postings, 4),
        "p50_ms": round(statistics.median([r["ms"] for r in rows]), 2) if rows else 0.0,
    }


_ROWS = tuple((k.replace("_", " "), k) for k in ("route_accuracy", "calls_within_budget", "calls_per_posting",
                                                "deterministic_share", "p50_ms"))  # fmt: skip
