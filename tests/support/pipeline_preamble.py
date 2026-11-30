# ruff: noqa
"""Parameterized pytest suite for domain rules, matching, few-shot prompts, caching, repair, and PDF parsing."""

from __future__ import annotations

import ast
import asyncio
import json
import stat
import subprocess
from collections.abc import Sequence
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Literal

import pytest
from fastmcp import Client as FastMCPClient
from fastmcp import FastMCP
from langgraph.types import Command
from pydantic import ValidationError
from support.quality_fixtures import golden_report

from application.discovery import deduplicate_jobs
from application.examples import _SAMPLE_CANDIDATE, _SAMPLE_COVER_LETTER, _SAMPLE_JOB, _SAMPLE_TAILORED_RESUME
from application.extraction import _cache_fingerprint
from application.form_filler import (
    _is_sensitive_field,
    fill_application,
    match_standard_field,
)
from application.matching import match_candidate_to_job
from application.ports import EmailMcpProvisioner, ParsedResume, UsageSnapshot, VerificationEmailReader
from application.prompts import (
    FORM_FILL_PROMPT,
    JOB_EXTRACTION_PROMPT,
    REPAIR_DOCUMENT_PROMPT,
    RESUME_EXTRACTION_PROMPT,
    SEARCH_QUERY_PROMPT,
    TAILOR_COVER_LETTER_PROMPT,
    TAILOR_RESUME_PROMPT,
)
from application.tailoring import build_tailoring_context, tailor_cover_letter, tailor_resume
from domain.application import (
    ApplicationRecord,
    AuthScreen,
    EmailMcpConfig,
    EmailProvider,
    EmailSetupStatus,
    EmailVerification,
    FieldAnswer,
    FormField,
    FormFillOutcome,
    FormFillPlan,
    ProfileFieldPrompt,
    SiteCredential,
)
from domain.candidate import (
    Candidate,
    CandidateInterestInference,
    Certification,
    Education,
    Experience,
    LearnedFieldAnswer,
    Location,
    Outcome,
    Project,
    Skill,
    StoredCandidateProfile,
)
from domain.job import Job
from domain.matching import MatchReport
from domain.search import RankedJob, SearchQuery, SkippedJob
from domain.tailoring import ApplicationPackage, CoverLetter, TailoredResume, TailoringAuditReport, TailoringDelta
from domain.text import (
    MAX_JOB_CHARS,
    detect_email_provider,
    extract_verification_details,
    job_fingerprint,
)
from infrastructure.email_mcp_router import (
    LocalEmailMcpProvisioner,
    run_gmail_oauth_flow,
    stage_gmail_oauth_keys,
    store_icloud_password,
)
from infrastructure.gmail_mcp_client import (
    GmailMcpVerificationReader,
    parse_gmail_read_result,
    parse_gmail_search_results,
    resolve_gmail_mcp_command,
)
from infrastructure.icloud_mcp_client import ICloudMcpVerificationReader, resolve_icloud_mcp_command
from infrastructure.playwright_driver import PlaywrightFormDriver
from persistence.application_store import JsonApplicationStore
from persistence.json_cache import JsonFileCache
from presentation.pdf_renderer import ReportLabPdfRenderer, verify_pdf_parseable


def _temp_credential_vault(tmp_path: Path) -> Any:
    """Build an encrypted credential vault backed by an in-memory fake keyring."""
    from infrastructure.credential_vault import KeyringEncryptedCredentialStore

    return KeyringEncryptedCredentialStore(tmp_path / "credentials" / "vault.enc", keyring_module=_FakeKeyring())


# --- 1. Conservative Skill Matching ------------------------------------------




# --- 2. Unique Experience Keys & Non-Overlapping Experience Years ------------






# --- 3. Eligibility Gates & Alternative Qualifications -----------------------








# --- 4. Contextual Outcome Validation & Unsupported Skill Rejection ----------






# --- 5. Cache Fingerprinting & Vacancy-Preserving Deduplication --------------








# --- 6. Few-Shot Prompt Formatting & Synthetic Example Self-Validation -------




# --- 7. Repair Preserves Output Model Type & Deterministic Evidence Context --


class _FakeLLM:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[type[Any], int | None]] = []

    def model_name(self, model_env: str = "MODEL_EXTRACT") -> str:
        return f"fake-{model_env}"

    def check_health(self, required_models: tuple[str, ...] = ()) -> tuple[bool, str]:
        return True, "ok"

    def usage_snapshot(self) -> UsageSnapshot:
        return UsageSnapshot()

    def reset_usage(self) -> None:
        return None

    async def invoke(
        self, prompt: str, schema: type[Any], *, model_env: str = "MODEL_EXTRACT", num_predict: int | None = None
    ) -> Any:
        self.calls.append((schema, num_predict))
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _NeutralBrowser:
    async def detect_blocker(self) -> None:
        return None

    async def detect_auth_screen(self) -> None:
        return None




# --- 8. PDF Round-Trip ATS Parseability & Clean Architecture Boundaries ------




# --- 9. Multi-Profession Support (Healthcare, Trades, Finance, Architecture) --






class _FakeBrowser:
    def __init__(
        self,
        fields: list[FormField] | None = None,
        *,
        steps: list[list[FormField]] | None = None,
        blockers: list[str | None] | None = None,
        auth_screens: list[AuthScreen | None] | None = None,
        create_account_result: tuple[str, str] = ("ok", ""),
        create_account_results: list[tuple[str, str]] | None = None,
        sign_in_result: tuple[str, str] = ("ok", ""),
        verify_code_result: tuple[str, str] = ("ok", ""),
        posting: dict[str, Any] | None = None,
        final_submit_steps: set[int] | None = None,
        active_page: bool = True,
        validation_errors_by_step: dict[int, list[str]] | None = None,
        repeater_extra_fields: dict[str, list[FormField]] | None = None,
    ) -> None:
        self._steps = list(steps) if steps is not None else [fields or []]
        self._step_idx = 0
        self._blockers = list(blockers) if blockers is not None else []
        self._auth_screens = list(auth_screens) if auth_screens is not None else []
        self._create_account_result = create_account_result
        self._create_account_results = list(create_account_results) if create_account_results is not None else None
        self._sign_in_result = sign_in_result
        self._verify_code_result = verify_code_result
        self._posting = posting or {}
        self._final_submit_steps = set(final_submit_steps or ())
        self._active_page = active_page
        self._validation_errors_by_step = dict(validation_errors_by_step or {})
        self._repeater_extra_fields = dict(repeater_extra_fields or {})
        self.opened: list[str] = []
        self.entered_form: int = 0
        self.prefer_autofill_calls: list[bool] = []
        self.advanced_steps: int = 0
        self.filled: dict[str, str | bool | list[str]] = {}
        self.uploaded: dict[str, str] = {}
        self.created_accounts: list[tuple[str, str]] = []
        self.signed_in_accounts: list[tuple[str, str]] = []
        self.submitted_codes: list[str] = []
        self.opened_verification_links: list[str] = []
        self.switched_auth_modes: list[str] = []
        self.expanded_repeaters: list[tuple[str, int]] = []

    async def open(self, url: str) -> None:
        self.opened.append(url)
        self._active_page = True

    async def has_active_page(self) -> bool:
        return self._active_page

    async def has_final_submit(self) -> bool:
        return self._step_idx in self._final_submit_steps

    async def read_job_posting(self, url: str) -> dict[str, Any]:
        self.opened.append(url)
        return {"job_url": url, **self._posting}

    async def enter_application_form(self, *, prefer_autofill: bool = True) -> bool:
        self.entered_form += 1
        self.prefer_autofill_calls.append(prefer_autofill)
        return True

    async def detect_blocker(self) -> str | None:
        if self._blockers:
            return self._blockers.pop(0)
        return None

    async def detect_auth_screen(self) -> AuthScreen | None:
        return self._auth_screens[0] if self._auth_screens else None

    async def switch_to_auth_mode(self, mode: Literal["sign_in", "create_account"]) -> bool:
        self.switched_auth_modes.append(mode)
        if len(self._auth_screens) > 1 and self._auth_screens[1] == mode:
            self._auth_screens.pop(0)
        elif self._auth_screens:
            self._auth_screens[0] = mode
        return True

    async def submit_create_account(self, email: str, password: str) -> tuple[str, str]:
        self.created_accounts.append((email, password))
        res = self._create_account_results.pop(0) if self._create_account_results else self._create_account_result
        if res[0] == "ok" and self._auth_screens:
            self._auth_screens.pop(0)
        return res

    async def submit_sign_in(self, email: str, password: str) -> tuple[str, str]:
        self.signed_in_accounts.append((email, password))
        if self._sign_in_result[0] == "ok" and self._auth_screens:
            self._auth_screens.pop(0)
        return self._sign_in_result

    async def submit_verification_code(self, code: str) -> tuple[str, str]:
        self.submitted_codes.append(code)
        if self._verify_code_result[0] == "ok" and self._auth_screens:
            self._auth_screens.pop(0)
        return self._verify_code_result

    async def open_verification_link(self, url: str) -> bool:
        self.opened_verification_links.append(url)
        if self._auth_screens:
            self._auth_screens.pop(0)
        return True

    async def extract_fields(self) -> list[FormField]:
        return self._steps[self._step_idx]

    async def advance_step(self) -> bool:
        if self._step_idx + 1 < len(self._steps):
            self._step_idx += 1
            self.advanced_steps += 1
            return True
        return False

    async def get_validation_errors(self) -> list[str]:
        return list(self._validation_errors_by_step.get(self._step_idx, []))

    async def expand_repeater_section(self, section_kind: str, target_count: int) -> int:
        self.expanded_repeaters.append((section_kind, target_count))
        extra = self._repeater_extra_fields.pop(section_kind, [])
        if extra:
            self._steps[self._step_idx] = [*self._steps[self._step_idx], *extra]
            return len(extra)
        return 0

    async def fill(self, selector: str, value: str | bool | list[str]) -> None:
        self.filled[selector] = value

    async def upload(self, selector: str, file_path: Path | str) -> None:
        self.uploaded[selector] = str(file_path)

    async def close(self) -> None:
        return None


class _FakeEmailVerifier:
    def __init__(
        self,
        verification: EmailVerification | None,
        email: str = "alex@icloud.com",
        provider: str = "icloud-mcp",
        *,
        baseline_state: dict[str, Any] | None = None,
        wait_error: Exception | None = None,
    ) -> None:
        self._verification = verification
        self._email = email
        self._provider = provider
        self._baseline_state = dict(baseline_state) if baseline_state is not None else {"INBOX": 100}
        self._wait_error = wait_error
        self.snapshots = 0
        self.wait_calls: list[dict[str, Any]] = []

    def provider_name(self) -> str:
        return self._provider

    def account_email(self) -> str | None:
        return self._email

    async def snapshot_inbox_state(self) -> dict[str, Any]:
        self.snapshots += 1
        return dict(self._baseline_state)

    async def wait_for_verification(
        self,
        *,
        baseline_uids: dict[str, Any] | None = None,
        site_key: str = "",
        company: str = "",
        timeout_seconds: float = 45.0,
        poll_interval: float = 4.0,
    ) -> EmailVerification | None:
        self.wait_calls.append({"baseline_uids": baseline_uids, "site_key": site_key, "company": company})
        if self._wait_error is not None:
            raise self._wait_error
        return self._verification


























class _FakeParser:
    def parse(self, path: Path | str) -> ParsedResume:
        return ParsedResume(sha256="fakehash", text="Alex Rivera Operations Analyst", links=())


class _FakeScraper:
    def __init__(self, records: list[dict[str, Any]]) -> None:
        self._records = records

    def scrape(self, search: SearchQuery, **_: Any) -> list[dict[str, Any]]:
        return self._records








class _RecordingEmailProvisioner:
    def __init__(
        self,
        *,
        ready_emails: set[str] | None = None,
        require_oauth_paths: bool = False,
        verification_code: str = "314159",
    ) -> None:
        self._ready_emails = {e.casefold() for e in (ready_emails or set())}
        self._require_oauth_paths = require_oauth_paths
        self._verification_code = verification_code
        self.inspect_calls: list[tuple[str | None, EmailMcpConfig | None]] = []
        self.build_reader_calls: list[EmailMcpConfig] = []

    def inspect(self, email: str | None, override: EmailMcpConfig | None = None) -> EmailSetupStatus:
        self.inspect_calls.append((email, override))
        if override is not None:
            if (
                override.provider == "gmail"
                and self._require_oauth_paths
                and (not override.gmail_oauth_path or not override.gmail_credentials_path)
            ):
                return EmailSetupStatus(
                    provider="gmail",
                    email=override.email,
                    ready=False,
                    missing=["gmail_oauth"],
                    instructions=["Authorize Gmail MCP OAuth credentials."],
                )
            return EmailSetupStatus(
                provider=override.provider,
                email=override.email,
                ready=True,
                config=override,
            )

        clean_email = (email or "").strip()
        provider = detect_email_provider(clean_email)
        if provider == "unsupported":
            return EmailSetupStatus(
                provider="unsupported",
                email=clean_email,
                ready=False,
                missing=["supported_email"],
                instructions=["Provide a Gmail or iCloud email or enter 'skip'."],
            )
        if clean_email.casefold() in self._ready_emails:
            return EmailSetupStatus(
                provider=provider,
                email=clean_email,
                ready=True,
                config=EmailMcpConfig(provider=provider, email=clean_email),
            )
        return EmailSetupStatus(
            provider=provider,
            email=clean_email,
            ready=False,
            missing=[f"{provider}_setup"],
            instructions=[f"Configure {provider} MCP."],
        )

    def build_reader(self, config: EmailMcpConfig) -> VerificationEmailReader:
        self.build_reader_calls.append(config)
        return _FakeEmailVerifier(
            EmailVerification(uid=1, subject="Verify your account", code=self._verification_code),
            email=config.email,
            provider=f"{config.provider}-mcp",
            baseline_state={"seen_ids": ["msg-0"]},
        )












async def _launch_headless_chromium(pw: Any) -> Any:
    """Launch headless Chromium for DOM tests, skipping cleanly if sandboxed or browser binary is absent."""
    try:
        return await pw.chromium.launch(headless=True)
    except Exception as exc:
        msg = str(exc)
        if "Executable doesn't exist" in msg or "EPERM" in msg:
            pytest.skip(f"Headless Chromium unavailable in this environment: {msg.splitlines()[0]}")
        raise






























































# --- Phase 2: Ports, Extraction Cache, Cleansing/Ranking, TailoringDelta & 6-Node Graph ---


class _FakeSkippedStore:
    def __init__(self) -> None:
        self.records: dict[str, SkippedJob] = {}

    def get_by_url(self, *, url: str) -> SkippedJob | None:
        return self.records.get(url)

    def save(self, *, record: SkippedJob) -> None:
        self.records[record.canonical_url] = record


class _FakeApplicationStore:
    def __init__(self) -> None:
        self.records: dict[str, ApplicationRecord] = {}

    def get_by_url(self, job_url: str) -> ApplicationRecord | None:
        return self.records.get(job_url)

    def save(self, record: ApplicationRecord) -> Path:
        self.records[record.job_url] = record
        return Path(record.job_url)

    def applied_urls(self) -> frozenset[str]:
        return frozenset(r.job_url for r in self.records.values() if r.status == "applied")

    def applied_fingerprints(self) -> frozenset[tuple[str, str, str]]:
        return frozenset(
            job_fingerprint(company=r.company, title=r.title, location=r.location)
            for r in self.records.values()
            if r.status == "applied"
        )


class _FakePackageRenderer:
    def __init__(self, *, fail_error: Exception | None = None) -> None:
        self.calls: list[tuple[str, Path]] = []
        self._fail_error = fail_error

    def render_package(
        self,
        *,
        candidate: Candidate,
        job: Job,
        delta: TailoringDelta,
        output_dir: Path,
        letter: CoverLetter | None = None,
        warnings: Sequence[str] = (),
    ) -> ApplicationPackage:
        if self._fail_error is not None:
            raise self._fail_error
        output_dir.mkdir(parents=True, exist_ok=True)
        resume_pdf = output_dir / "resume.pdf"
        cover_pdf = output_dir / "cover_letter.pdf"
        resume_pdf.write_bytes(b"%PDF-1.4\n%fake\n")
        cover_pdf.write_bytes(b"%PDF-1.4\n%fake\n")
        self.calls.append((job.title, output_dir))
        return ApplicationPackage(
            resume_pdf=resume_pdf,
            cover_letter_pdf=cover_pdf,
            audit=TailoringAuditReport(
                rule_results={"factual_resume": True, "style_resume": True, "one_page": True},
                page_count=1,
                passed=True,
            ),
            quality=golden_report(),
        )






























































































# --- Phase 3: private JSON stores, encrypted vault & browser capture ---------










class _FakeKeyring:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.lookups = 0

    def get_password(self, service: str, username: str) -> str | None:
        self.lookups += 1
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, value: str) -> None:
        self.values[(service, username)] = value






# --- Phase 4: CLI cutover, legacy removal and end-to-end verification --------






