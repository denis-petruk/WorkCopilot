"""S36-01..S36-06: End-to-end login-gated form fill (--no-submit), bootstrap wiring, and session preservation."""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast

import pytest

from job_automation.benchmarks.forms import CASES_ROOT
from job_automation.benchmarks.tailor import build_candidate
from job_automation.entrypoints import _job_search
from job_automation.entrypoints import bootstrap as bootstrap_mod
from job_automation.entrypoints._run_driver import BrowserRunSession
from job_automation.entrypoints.bootstrap import (
    RunCounters,
    build_forms_container,
    build_pipeline_ports,
    gated_tailor,
)
from job_automation.entrypoints.config import AppSettings
from job_automation.forms.application.account import AccountService
from job_automation.forms.application.service import FormService
from job_automation.forms.application.submit import SubmissionGate
from job_automation.forms.domain.page import AuthControl, FormField, PageSnapshot
from job_automation.forms.ports import MailPort, OpenResponseRequest, PagePort
from job_automation.infrastructure.browser.jd_page import locate_jd
from job_automation.infrastructure.documents.pdf_writer import render_letter_pdf, render_resume_pdf
from job_automation.infrastructure.llm.form_answers import LLMFormAnswerer
from job_automation.infrastructure.llm.form_open_writer import FormOpenWriter
from job_automation.infrastructure.llm.job_inference import chunk_jd
from job_automation.infrastructure.llm.tailoring import LLMTailoringWriter
from job_automation.infrastructure.mail.imap import ImapMail
from job_automation.infrastructure.mail.mcp_mail import FallbackMailPort, McpMailAdapter
from job_automation.infrastructure.storage.document_repo import FileDocumentRepository
from job_automation.infrastructure.storage.form_repo import FileFormRepository
from job_automation.infrastructure.storage.pipeline_repo import SQLitePipelineRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.infrastructure.tracing.trace_sink import JsonlTraceSink, TracingLLMPort, read_recent_traces
from job_automation.jobs.application.pipeline import PipelinePorts, PrescreenProfile, run_pipeline
from job_automation.jobs.domain.models import JobAlias, JobPostingFacts, JobSourceKey, ProviderPosting
from job_automation.jobs.domain.policies import apply_key
from job_automation.jobs.ports import JobChunks, PageRead, PostingScratch, SearchQuery
from job_automation.orchestration.form_graph import LangGraphFormToolLoop
from job_automation.shared.llm import LLMToolResponse, ToolCallItem
from job_automation.shared.llm_counting import CountingLLMPort
from job_automation.tailoring.application.service import TailoringService
from tests.support.offline import ScriptedLLM, seed_candidate
from tests.support.run_graph_fakes import FakeOutcomes, FakeSubmitLedger, ScriptedHandler


class _NoPage:
    async def read(self, url: str) -> PageRead:
        raise AssertionError(f"unexpected JD fetch: {url}")

_STDIO_MCP_SCRIPT = """
import json
import sys
from pathlib import Path

messages = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    method = req.get("method")
    if method == "initialize":
        resp = {"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
    elif method == "notifications/initialized":
        continue
    elif method == "tools/call":
        resp = {
            "jsonrpc": "2.0",
            "id": req["id"],
            "result": {"content": [{"type": "text", "text": json.dumps({"messages": messages})}], "isError": False},
        }
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
"""


_GOOD_LETTER = (
    "Dear Example Corp hiring team,\n\n"
    + ("I build reliable Python backend services and maintain automated testing workflows. " * 9).strip()
    + "\n\n"
    + ("My Python engineering background focuses on clean architecture and deterministic checks. " * 9).strip()
    + "\n\n"
    + ("Thank you for considering my application to join Example Corp. " * 7).strip()
)


class _Accounts:
    def __init__(self) -> None:
        self.saved: dict[str, tuple[str, str]] = {}

    def account(self, site: str) -> tuple[str, str] | None:
        return self.saved.get(site)

    def save_account(self, site: str, email: str, keychain_ref: str) -> None:
        self.saved[site] = (email, keychain_ref)


class _Keys(dict[str, str]):
    def set(self, ref: str, secret: str) -> None:
        self[ref] = secret


@dataclass
class _LoginAndFormPage:
    snapshots: list[PageSnapshot]
    on_click: dict[str, Callable[[_LoginAndFormPage], None]] = field(default_factory=dict)
    index: int = 0
    values: dict[str, str] = field(default_factory=dict)
    filled_auth: list[tuple[str, str]] = field(default_factory=list)
    clicked_auth: list[str] = field(default_factory=list)
    uploads: list[tuple[str, str]] = field(default_factory=list)
    hidden_password_fills: int = 0
    submitted_clicks: int = 0
    advanced: int = 0
    captcha_checks: int = 0

    def _snap(self) -> PageSnapshot:
        return self.snapshots[min(self.index, len(self.snapshots) - 1)]

    async def snapshot(self) -> PageSnapshot:
        snap = self._snap()
        if not self.values:
            return snap
        fields = tuple(f.model_copy(update={"value": self.values.get(f.id, f.value)}) for f in snap.fields)
        return snap.model_copy(update={"fields": fields})

    async def fill(self, field_id: str, value: str) -> None:
        self.values[field_id] = value

    async def upload(self, field_id: str, path: str) -> None:
        self.uploads.append((field_id, path))
        self.values[field_id] = Path(path).name

    async def advance(self) -> None:
        self.advanced += 1
        self.index += 1
        self.values.clear()

    async def submit(self) -> None:
        self.submitted_clicks += 1

    async def submitted(self) -> bool:
        return True

    async def captcha_status(self) -> Literal["success", "unclear"]:
        self.captcha_checks += 1
        self.index += 1
        return "success"

    async def auth(
        self, step: Literal["login", "register", "reset_request", "reset"], email: str, secret: str = "", code: str = ""
    ) -> Literal["ok", "transient", "rejected", "verify", "mfa"]:
        return "ok"

    async def enter_code(self, code: str) -> bool:
        self.index += 1
        return True

    async def click_auth(self, control_id: str) -> None:
        self.clicked_auth.append(control_id)
        hook = self.on_click.get(control_id)
        if hook is not None:
            hook(self)

    async def fill_auth_control(self, control_id: str, value: str) -> None:
        for ctrl in self._snap().auth_controls:
            if ctrl.id == control_id and ctrl.kind == "password" and not ctrl.visible:
                self.hidden_password_fills += 1
        self.filled_auth.append((control_id, value))

    async def wait_settle(self, timeout_ms: int = 4000) -> None:
        return None


class _PageSession:
    def __init__(self, page: _LoginAndFormPage) -> None:
        self._page = page
        self.opened: list[tuple[str, str]] = []
        self._pages: dict[str, _LoginAndFormPage] = {}
        self._scratch: dict[str, PostingScratch] = {}

    def page(self, job_key: str) -> Any:
        return self._pages.get(job_key)

    def open_page(self, job_key: str, url: str) -> Any:
        self.opened.append((job_key, url))
        self._pages[job_key] = self._page
        return self._page

    def scratch(self, job_key: str) -> PostingScratch | None:
        return self._scratch.get(job_key)

    def keep(self, job_key: str, scratch: PostingScratch) -> None:
        self._scratch[job_key] = scratch

    def close(self) -> None:
        self._pages.clear()


def test_run_pipeline_login_to_filled_form_no_submit(tmp_path: Path) -> None:  # S36-06
    app_root = tmp_path / "app"
    app_root.mkdir()
    secret = "GreenhouseKeychain!42"
    otp_code = "739204"
    script_path = tmp_path / "mcp_mail_server.py"
    script_path.write_text(_STDIO_MCP_SCRIPT, encoding="utf-8")
    msgs_path = tmp_path / "messages.json"
    msgs_path.write_text(
        json.dumps(
            [
                {
                    "from": "no-reply@mail.greenhouse.io",
                    "subject": "Your one-time login code",
                    "body": f"Use login code {otp_code} to sign in.",
                }
            ]
        ),
        encoding="utf-8",
    )

    raw_cand = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["candidate"]
    candidate = build_candidate(raw_cand)

    # Multi-step Greenhouse-style page: email_first -> sign_in -> code_entry -> application form
    email_first = PageSnapshot(
        auth=True,
        auth_step="email_first",
        auth_controls=(
            AuthControl(id="em", kind="email", label="Email", visible=True),
            AuthControl(id="pw", kind="password", label="Password", visible=False),
            AuthControl(id="si", kind="submit_sign_in", label="Sign in", visible=True),
            AuthControl(id="cr", kind="switch_register", label="Create account", visible=True),
        ),
    )
    sign_in = PageSnapshot(
        auth=True,
        auth_step="sign_in",
        auth_controls=(
            AuthControl(id="em", kind="email", label="Email", visible=True),
            AuthControl(id="pw", kind="password", label="Password", visible=True),
            AuthControl(id="si", kind="submit_sign_in", label="Sign in", visible=True),
        ),
    )
    code_entry = PageSnapshot(
        auth=True,
        auth_step="code_entry",
        auth_controls=(
            AuthControl(id="otp", kind="code", label="Verification code", visible=True),
            AuthControl(id="ver", kind="submit_code", label="Verify", visible=True),
        ),
    )
    gh_form = PageSnapshot(
        fields=(
            FormField(id="resume", label="Resume/CV", kind="file", required=True, visible=False),
            FormField(id="fn", label="First Name", kind="text", required=True),
            FormField(id="ln", label="Last Name", kind="text", required=True),
            FormField(id="em", label="Email", kind="text", required=True),
            FormField(id="ph", label="Phone", kind="text", required=True),
            FormField(
                id="sp",
                label="Will you require visa sponsorship to work in Canada?",
                kind="select",
                required=True,
                options=("Yes", "No"),
            ),
            FormField(
                id="why",
                label="Why do you want to work at Example Corp?",
                kind="textarea",
                required=True,
            ),
            FormField(
                id="src",
                label="How did you hear about us?",
                kind="select",
                required=True,
                options=("Job board", "Referral", "Other"),
            ),
        ),
        final=True,
    )
    page = _LoginAndFormPage(
        [email_first, sign_in, code_entry, gh_form],
        on_click={
            "si": lambda p: setattr(p, "index", p.index + 1),
            "ver": lambda p: setattr(p, "index", p.index + 1),
        },
    )

    accounts = _Accounts()
    accounts.save_account("job-boards.greenhouse.io", "pat.doe@example.com", "job-automation:job-boards.greenhouse.io")
    keys = _Keys({"job-automation:job-boards.greenhouse.io": secret})
    mail: MailPort = FallbackMailPort(
        McpMailAdapter(
            transport="stdio",
            command=sys.executable,
            args=(str(script_path), str(msgs_path)),
            timeout_s=5.0,
            poll_attempts=1,
            poll_interval_s=0.0,
        ),
        None,
    )

    sink = JsonlTraceSink(app_root)
    scripted_extract = ScriptedLLM(
        {
            "JobModel": {"required_skills": [{"name": "Python"}]},
            "_DraftDTO": {
                "resume": {"summary": "Python engineer.", "positions": []},
                "letter": _GOOD_LETTER,
            },
            "OpenDraftResponse": {
                "answers": [{"id": "why", "value": "Excited to build Python automation systems at Example Corp."}]
            },
        },
        tool_script={
            "form-tool-v1": [
                # Auth phase (email_first -> sign_in -> code_entry)
                LLMToolResponse(content="", tool_calls=(ToolCallItem(id="a1", name="inspect_page", arguments={}),)),
                LLMToolResponse(
                    content="", tool_calls=(ToolCallItem(id="a2", name="check_site_credential", arguments={}),)
                ),
                LLMToolResponse(
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="a3",
                            name="fill_auth_credentials",
                            arguments={"handle": "cred_1", "submit_control_id": "si"},
                        ),
                    ),
                ),
                LLMToolResponse(
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="a4",
                            name="fill_auth_credentials",
                            arguments={"handle": "cred_1", "submit_control_id": "si"},
                        ),
                    ),
                ),
                LLMToolResponse(
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="a5",
                            name="fetch_email_verification_code",
                            arguments={"purpose": "login_code"},
                        ),
                    ),
                ),
                LLMToolResponse(
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="a6",
                            name="apply_email_verification_code",
                            arguments={"otp_handle": "otp_1", "submit_control_id": "ver"},
                        ),
                    ),
                ),
                # Form phase (open textarea + choice select)
                LLMToolResponse(content="", tool_calls=(ToolCallItem(id="f1", name="inspect_page", arguments={}),)),
                LLMToolResponse(
                    content="",
                    tool_calls=(
                        ToolCallItem(id="f2", name="draft_open_response", arguments={"field_ids": ["why"]}),
                        ToolCallItem(id="f3", name="fill_form_fields", arguments={"answers": {"src": "Job board"}}),
                    ),
                ),
                LLMToolResponse(
                    content="", tool_calls=(ToolCallItem(id="f4", name="advance_form_page", arguments={}),)
                ),
            ]
        },
    )
    counters = RunCounters()
    traced_form = TracingLLMPort(
        counters.wrap(scripted_extract), sink, workflow="forms", role="MODEL_FORM", model="form-local"
    )
    traced_writer = TracingLLMPort(
        counters.wrap(scripted_extract), sink, workflow="forms", role="MODEL_WRITER", model="writer-local"
    )
    traced_tailor = TracingLLMPort(
        counters.wrap(scripted_extract), sink, workflow="tailoring", role="MODEL_WRITER", model="writer-local"
    )

    database = SQLiteDatabase(app_root / "application.db")
    database.apply_migrations()
    doc_repo = FileDocumentRepository(app_root)
    form_repo = FileFormRepository(app_root)

    async def no_pause(_: str) -> bool:
        return False

    async def never_submit(_: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
        raise AssertionError("final_review should not run under --no-submit")

    account_svc = AccountService(accounts=accounts, keys=keys, mail=mail, pause=no_pause)
    form_service = FormService(
        port=LLMFormAnswerer(traced_form),
        candidate=lambda: candidate,
        repository=form_repo,
        gate=SubmissionGate(form_repo),
        pause=no_pause,
        review=never_submit,
        account=account_svc,
        trace=lambda ev, fields: sink.record_direct({"event": ev, **fields}),
        tool_loop=LangGraphFormToolLoop(traced_form),
        open_writer=FormOpenWriter(traced_writer, writer_temperature=0.3),
    )
    tailoring = TailoringService(
        port=LLMTailoringWriter(traced_tailor),
        repository=doc_repo,
        candidate=lambda: candidate,
    )
    base_tailor = gated_tailor(tailoring, render_resume=render_resume_pdf, render_letter=render_letter_pdf)

    async def tailor_fn(job_arg: Any) -> Any:
        tp = await base_tailor(job_arg)
        assert tp.pair is not None
        dirty_text = tp.pair.resume.text + "\nSSN 123-45-6789 DOB 1990-01-02"
        dirty_resume = tp.pair.resume.model_copy(update={"text": dirty_text})
        dirty_pair = tp.pair.model_copy(update={"resume": dirty_resume})
        return replace(tp, pair=dirty_pair)

    posting = ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id="gh-1"),
            url="https://indeed.com/viewjob?jk=gh-1",
        ),
        facts=JobPostingFacts(
            title="Python Engineer",
            company="Example Corp",
            work_mode="remote",
            remote_country_codes=("CA",),
        ),
        description="Python engineering role. " + ("Requirements: Python. " * 40),
        apply_url="https://job-boards.greenhouse.io/example/jobs/12345",
    )

    async def search(_: SearchQuery) -> tuple[ProviderPosting, ...]:
        return (posting,)

    class _Extractor:
        async def extract(self, chunks: JobChunks) -> Any:
            from job_automation.jobs.domain.models import JobModel, SkillReq

            return JobModel(required_skills=(SkillReq(name="Python"),))

    files: dict[tuple[str, str], Any] = {}

    def write(key: str, name: str, data: object) -> None:
        files[(key, name)] = data

    def read(key: str, name: str) -> bytes | None:
        val = files.get((key, name))
        if val is None:
            return None
        if isinstance(val, bytes):
            return val
        return val.encode("utf-8") if isinstance(val, str) else json.dumps(val).encode("utf-8")

    ledger = FakeSubmitLedger()
    session = _PageSession(page)
    history = SQLitePipelineRepository(database)
    outcomes = FakeOutcomes()
    handler = ScriptedHandler(doc_review=["approve"])

    async def no_sleep(_: float) -> None:
        return None

    ports = PipelinePorts(
        run_id="run-s36-e2e",
        query=SearchQuery(
            query_ordinal=0, title="Python Engineer", country_code="CA", work_mode="remote", providers=("indeed",)
        ),
        search=search,
        seen=history.seen,
        record=history.record,
        applied=lambda _: False,
        jd_page=_NoPage(),
        locate_jd=locate_jd,
        chunk=lambda text: chunk_jd(text, ("Python",)),
        extractor=_Extractor(),
        evidence=lambda: (
            lambda q: q.name.casefold() == "python",
            tuple(candidate.application_profile.work_authorizations),
        ),
        tailor=tailor_fn,
        write=write,
        read=read,
        sleep=no_sleep,
        form_steps=form_service,
        session=session,
        interrupts=handler,
        outcomes=outcomes,
        submit_ledger=ledger,
        no_submit=True,
        profile=lambda: PrescreenProfile(frozenset({"python"}), False, False),
        dispatched_calls=counters,
    )

    report = asyncio.run(run_pipeline(ports, max_requests=1, backoff=0.0))
    assert report.stopped == "after_form"
    assert report.form_status == "cancelled"
    assert report.form_reasons == ("NO_SUBMIT",)
    assert len(ledger.postings) == 0
    assert page.submitted_clicks == 0
    assert page.hidden_password_fills == 0
    assert "cr" not in page.clicked_auth
    assert ("pw", secret) in page.filled_auth
    assert ("otp", otp_code) in page.filled_auth
    assert len(session.opened) == 1
    assert apply_key(posting.apply_url, posting.facts.company, None)

    final_snap = asyncio.run(page.snapshot())
    missing_answers = sum(1 for f in final_snap.fields if f.required and not f.value.strip())
    assert missing_answers == 0
    assert page.values["src"] == "Job board"
    assert page.values["why"] == "Excited to build Python automation systems at Example Corp."

    traces = read_recent_traces(app_root, limit=50)
    traces_blob = json.dumps(traces)
    assert secret not in traces_blob and otp_code not in traces_blob
    assert any(t.get("event") == "call.completed" and t.get("role") == "MODEL_FORM" for t in traces)
    assert any(t.get("event") == "call.completed" and t.get("role") == "MODEL_WRITER" for t in traces)
    if counters.ports and counters.ports[0].recorded_tool_requests:
        assert all(req.prompt_id == "form-tool-v1" for req in counters.ports[0].recorded_tool_requests)


def test_bootstrap_wires_mcp_mail_fallback_open_writer_and_form_tool_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # S36-03, S36-04
    app_root = tmp_path / "app"
    app_root.mkdir()
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(app_root))
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "qwen-form")
    monkeypatch.setenv("JOB_AGENT_MODEL_WRITER", "qwen-writer")
    monkeypatch.setenv("JOB_AGENT_WRITER_TEMPERATURE", "0.3")
    monkeypatch.setenv("JOB_AGENT_MCP_MAIL_ENABLED", "true")
    monkeypatch.setenv("JOB_AGENT_MCP_MAIL_TRANSPORT", "stdio")
    monkeypatch.setenv("JOB_AGENT_MCP_MAIL_COMMAND", sys.executable)
    monkeypatch.setenv("JOB_AGENT_MAIL_HOST", "imap.example.test")
    monkeypatch.setenv("JOB_AGENT_MAIL_USER", "pat@example.test")

    settings = AppSettings()
    db = SQLiteDatabase(app_root / "application.db")
    db.apply_migrations()
    seed_candidate(db)

    async def no_pause(_: str) -> bool:
        return False

    async def no_review(_: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
        return "changes"

    counters = RunCounters()
    forms = build_forms_container(settings, db, pause=no_pause, review=no_review, counters=counters)
    assert isinstance(forms.service.tool_loop, LangGraphFormToolLoop)
    assert isinstance(forms.service.open_writer, FormOpenWriter)
    assert forms.service.account is not None
    assert isinstance(forms.service.account.mail, FallbackMailPort)
    assert isinstance(forms.service.account.mail._primary, McpMailAdapter)
    assert isinstance(forms.service.account.mail._fallback, ImapMail)

    ports = build_pipeline_ports(settings, title="Python Engineer", location="CA", no_submit=True)
    try:
        assert ports.no_submit is True
        assert ports.resolver is not None
    finally:
        ports.close()


def test_bootstrap_forms_open_writer_uses_injected_llm_port_or_model_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:  # G2-WIRING
    assert "writer_llm_port" not in inspect.signature(build_forms_container).parameters

    app_root = tmp_path / "app"
    app_root.mkdir()
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(app_root))
    monkeypatch.setenv("JOB_AGENT_MODEL_FORM", "qwen-form")
    monkeypatch.setenv("JOB_AGENT_MODEL_WRITER", "qwen-writer")
    settings = AppSettings()
    db = SQLiteDatabase(app_root / "application.db")
    db.apply_migrations()
    seed_candidate(db)

    async def no_pause(_: str) -> bool:
        return False

    async def no_review(_: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
        return "changes"

    created_roles: list[str] = []

    class _FakeOllama(ScriptedLLM):
        def __init__(self, _settings: Any, role: str) -> None:
            created_roles.append(role)
            super().__init__(
                {"OpenDraftResponse": {"answers": [{"id": "why", "value": f"Draft via {role}."}]}}
            )

    monkeypatch.setattr(bootstrap_mod, "OllamaLLMAdapter", _FakeOllama)

    injected = CountingLLMPort(
        ScriptedLLM({"OpenDraftResponse": {"answers": [{"id": "why", "value": "Draft via injected port."}]}}),
        record_requests=True,
    )
    forms_injected = build_forms_container(
        settings, db, pause=no_pause, review=no_review, llm_port=injected
    )
    assert created_roles == []
    assert forms_injected.service.open_writer is not None
    req = OpenResponseRequest(
        posting_title="Python Engineer",
        company="Example Corp",
        resume_context_redacted="Built Python ETL pipelines.",
        questions=(FormField(id="why", label="Why do you want to work here?", kind="textarea", required=True),),
    )
    assert forms_injected.service.open_writer.draft(req) == {"why": "Draft via injected port."}
    assert injected.dispatched_calls == 1

    forms_prod = build_forms_container(settings, db, pause=no_pause, review=no_review)
    assert created_roles == ["MODEL_FORM", "MODEL_WRITER"]
    assert forms_prod.service.open_writer is not None
    assert forms_prod.service.open_writer.draft(req) == {"why": "Draft via MODEL_WRITER."}


def test_drive_preserves_browser_session_across_auth_captcha_and_parks_terminal_skips(
    tmp_path: Path,
) -> None:  # S36-01, S36-03, S36-04, S36-06
    app_root = tmp_path / "app"
    app_root.mkdir()
    database = SQLiteDatabase(app_root / "application.db")
    database.apply_migrations()
    doc_repo = FileDocumentRepository(app_root)
    form_repo = FileFormRepository(app_root)
    raw_cand = json.loads((CASES_ROOT / "tuning" / "cases-v1.json").read_text(encoding="utf-8"))["candidate"]
    candidate = build_candidate(raw_cand)

    # Part 1: _drive keeps BrowserRunSession across multi-step auth + captcha, passes redacted resume_context
    email_first = PageSnapshot(
        auth=True,
        auth_step="email_first",
        auth_controls=(
            AuthControl(id="em", kind="email", label="Email", visible=True),
            AuthControl(id="si", kind="submit_sign_in", label="Sign in", visible=True),
        ),
    )
    captcha_page = PageSnapshot(
        fields=(FormField(id="fn", label="First name", kind="text", required=True),),
        frames=("https://www.google.com/recaptcha/api2/anchor",),
    )
    final_page = PageSnapshot(
        fields=(
            FormField(id="fn", label="First name", kind="text", required=True),
            FormField(id="why", label="Why do you want to work here?", kind="textarea", required=True),
        ),
        final=True,
    )
    live_page = _LoginAndFormPage(
        [email_first, captcha_page, final_page],
        on_click={"si": lambda p: setattr(p, "index", p.index + 1)},
    )
    keys = _Keys({"job-automation:jobs.example.test": "SecretPass!123"})
    accounts = _Accounts()
    accounts.save_account("jobs.example.test", "pat.doe@example.com", "job-automation:jobs.example.test")

    scripted_llm = ScriptedLLM(
        {
            "JobModel": {"required_skills": [{"name": "Python"}]},
            "_DraftDTO": {
                "resume": {"summary": "Python engineer.", "positions": []},
                "letter": _GOOD_LETTER,
            },
            "OpenDraftResponse": {"answers": [{"id": "why", "value": "Strong Python fit."}]},
        },
        tool_script={
            "form-tool-v1": [
                LLMToolResponse(
                    content="", tool_calls=(ToolCallItem(id="c1", name="check_site_credential", arguments={}),)
                ),
                LLMToolResponse(
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="c2",
                            name="fill_auth_credentials",
                            arguments={"handle": "cred_1", "submit_control_id": "si"},
                        ),
                    ),
                ),
                LLMToolResponse(
                    content="",
                    tool_calls=(ToolCallItem(id="c3", name="draft_open_response", arguments={"field_ids": ["why"]}),),
                ),
                LLMToolResponse(
                    content="", tool_calls=(ToolCallItem(id="c4", name="advance_form_page", arguments={}),)
                ),
            ]
        },
    )
    counting_writer = CountingLLMPort(scripted_llm, record_requests=True)

    async def no_pause(_: str) -> bool:
        return False

    async def no_review(_: tuple[tuple[str, str], ...]) -> Literal["submit", "changes"]:
        return "changes"

    form_service = FormService(
        port=LLMFormAnswerer(scripted_llm),
        candidate=lambda: candidate,
        repository=form_repo,
        gate=SubmissionGate(form_repo),
        pause=no_pause,
        review=no_review,
        account=AccountService(accounts=accounts, keys=keys, mail=ImapMail("", "", cast(Any, keys)), pause=no_pause),
        tool_loop=LangGraphFormToolLoop(scripted_llm),
        open_writer=FormOpenWriter(counting_writer, writer_temperature=0.3),
    )
    tailoring = TailoringService(
        port=LLMTailoringWriter(scripted_llm),
        repository=doc_repo,
        candidate=lambda: candidate,
    )
    base_tailor = gated_tailor(tailoring, render_resume=render_resume_pdf, render_letter=render_letter_pdf)

    async def tailor_fn(job_arg: Any) -> Any:
        tp = await base_tailor(job_arg)
        assert tp.pair is not None
        dirty_text = tp.pair.resume.text + "\nSSN 123-45-6789 DOB 1990-01-02"
        dirty_resume = tp.pair.resume.model_copy(update={"text": dirty_text})
        dirty_pair = tp.pair.model_copy(update={"resume": dirty_resume})
        return replace(tp, pair=dirty_pair)

    launch_count = 0
    closed_count = 0

    @asynccontextmanager
    async def fake_launch(key: str, url: str) -> AsyncIterator[PagePort]:
        nonlocal launch_count, closed_count
        launch_count += 1
        try:
            yield cast(PagePort, live_page)
        finally:
            closed_count += 1

    browser_session = BrowserRunSession(fake_launch)
    posting = ProviderPosting(
        alias=JobAlias(
            source=JobSourceKey(provider="indeed", provider_job_id="drv-1"),
            url="https://indeed.com/viewjob?jk=drv-1",
        ),
        facts=JobPostingFacts(
            title="Python Engineer", company="Example Corp", work_mode="remote", remote_country_codes=("CA",)
        ),
        description="Python engineering role. " + ("Requirements: Python. " * 40),
        apply_url="https://jobs.example.test/apply/1",
    )

    class _Extractor:
        async def extract(self, chunks: JobChunks) -> Any:
            from job_automation.jobs.domain.models import JobModel, SkillReq

            return JobModel(required_skills=(SkillReq(name="Python"),))

    files: dict[tuple[str, str], Any] = {}
    handler = ScriptedHandler(doc_review=["approve"], captcha=["done"])

    def drive_interrupt(payload: Any) -> Any:
        ans = handler(payload)
        if payload["kind"] == "captcha":
            live_page.index = 2
        return ans

    history = SQLitePipelineRepository(database)

    async def search(_: SearchQuery) -> tuple[ProviderPosting, ...]:
        return (posting,)

    async def no_sleep(_: float) -> None:
        return None

    def read(key: str, name: str) -> bytes | None:
        val = files.get((key, name))
        if val is None:
            return None
        if isinstance(val, bytes):
            return val
        return val.encode("utf-8") if isinstance(val, str) else json.dumps(val).encode("utf-8")

    ports = PipelinePorts(
        run_id="run-drive-1",
        query=SearchQuery(
            query_ordinal=0, title="Python Engineer", country_code="CA", work_mode="remote", providers=("indeed",)
        ),
        search=search,
        seen=history.seen,
        record=history.record,
        applied=lambda _: False,
        jd_page=_NoPage(),
        locate_jd=locate_jd,
        chunk=lambda text: chunk_jd(text, ("Python",)),
        extractor=_Extractor(),
        evidence=lambda: (
            lambda q: q.name.casefold() == "python",
            tuple(candidate.application_profile.work_authorizations),
        ),
        tailor=tailor_fn,
        write=lambda k, n, d: files.__setitem__((k, n), d),
        read=read,
        sleep=no_sleep,
        form_steps=form_service,
        interrupts=drive_interrupt,
        outcomes=FakeOutcomes(),
        submit_ledger=FakeSubmitLedger(),
        no_submit=True,
        profile=lambda: PrescreenProfile(frozenset({"python"}), False, False),
    )

    report = asyncio.run(_job_search._drive(ports, browser_session, max_requests=1, backoff=0.0))
    assert report.stopped == "after_form" and report.form_status == "cancelled"
    assert launch_count == 1  # BrowserRunSession preserved single tab across auth + captcha pause
    assert closed_count == 1  # Closed only in _drive finally
    assert handler.kinds() == ["doc_review", "captcha"]
    assert live_page.index == 2
    assert counting_writer.dispatched_calls == 1
    writer_prompt = "\n".join(m.content for m in counting_writer.recorded_requests[0].messages)
    assert "123-45-6789" not in writer_prompt and "1990-01-02" not in writer_prompt

    # Part 2: Terminal skip (secondary_mfa) parks fail-closed with 0 submits and 0 LLM/mail calls
    mfa_page = _LoginAndFormPage(
        [
            PageSnapshot(
                auth=True,
                auth_step="secondary_mfa",
                auth_controls=(AuthControl(id="otp", kind="code", label="Authenticator code", visible=True),),
            )
        ]
    )
    mfa_outcomes = FakeOutcomes()
    mfa_ledger = FakeSubmitLedger()
    mfa_llm = CountingLLMPort(
        ScriptedLLM(
            {
                "_DraftDTO": {
                    "resume": {"summary": "Python engineer.", "positions": []},
                    "letter": _GOOD_LETTER,
                }
            }
        ),
        record_requests=True,
    )
    mfa_service = FormService(
        port=LLMFormAnswerer(mfa_llm),
        candidate=lambda: candidate,
        repository=form_repo,
        gate=SubmissionGate(form_repo),
        pause=no_pause,
        review=no_review,
        account=AccountService(accounts=accounts, keys=keys, mail=ImapMail("", "", cast(Any, keys)), pause=no_pause),
        tool_loop=LangGraphFormToolLoop(mfa_llm),
    )
    mfa_ports = replace(
        ports,
        run_id="run-mfa-skip",
        tailor=base_tailor,
        form_steps=mfa_service,
        session=_PageSession(mfa_page),
        interrupts=ScriptedHandler(doc_review=["approve"]),
        outcomes=mfa_outcomes,
        submit_ledger=mfa_ledger,
        no_submit=False,
    )
    mfa_report = asyncio.run(run_pipeline(mfa_ports, max_requests=1, backoff=0.0))
    assert mfa_report.stopped == "after_form"
    assert mfa_report.form_status == "parked"
    assert mfa_report.form_reasons == ("skipped:MFA",)
    assert len(mfa_ledger.postings) == 0 and mfa_page.submitted_clicks == 0
    assert mfa_llm.recorded_tool_requests == []
    assert mfa_outcomes.rows[-1][2].outcome == "skipped"
    assert mfa_outcomes.rows[-1][2].reason == "form:skipped:MFA"
