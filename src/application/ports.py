"""Outbound ports (Protocol interfaces) implemented by outer layers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel

from domain.application import (
    ApplicationRecord,
    AuthScreen,
    EmailMcpConfig,
    EmailSetupStatus,
    EmailVerification,
    FormField,
    SiteCredential,
)
from domain.candidate import Candidate
from domain.job import Job
from domain.search import SearchQuery, SkippedJob
from domain.tailoring import ApplicationPackage, CoverLetter, ResumeSummary, TailoringDelta

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class ParsedResume:
    """Raw decoded text and extracted hyperlinks from a résumé file."""

    sha256: str
    text: str
    links: tuple[str, ...] = ()


@dataclass(frozen=True)
class UsageSnapshot:
    """Run-local token usage; never checkpointed, cached, or persisted."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass(frozen=True)
class ParsedJob:
    """Normalized text, content hash, and URL built from a raw job posting dict."""

    sha256: str
    text: str
    job_url: str | None = None


class LLMClient(Protocol):
    """Structured-output LLM gateway implemented in infrastructure."""

    def model_name(self, model_env: str = "MODEL_EXTRACT") -> str: ...

    async def invoke(
        self,
        prompt: str,
        schema: type[T],
        *,
        model_env: str = "MODEL_EXTRACT",
        num_predict: int | None = None,
    ) -> T: ...

    def check_health(self, required_models: tuple[str, ...] = ()) -> tuple[bool, str]: ...

    def usage_snapshot(self) -> UsageSnapshot: ...

    def reset_usage(self) -> None: ...


class ResumeLibrary(Protocol):
    """Read-only résumé library; summaries only, never absolute paths."""

    def list_available(self) -> Sequence[ResumeSummary]: ...

    def resolve(self, resume_id: str) -> Path | None: ...


class ResumeParser(Protocol):
    """Résumé file decoder implemented in infrastructure."""

    def parse(self, path: Path | str) -> ParsedResume: ...


class JobBoardScraper(Protocol):
    """Job board scraper gateway implemented in infrastructure."""

    def scrape(
        self,
        search: SearchQuery,
        *,
        sites: Sequence[str] = ("indeed", "linkedin"),
        results_wanted: int = 20,
        hours_old: int = 168,
        default_country: str = "Canada",
    ) -> list[dict[str, Any]]: ...


class CacheStore(Protocol):
    """SHA-256 keyed model cache implemented in persistence."""

    def load(self, namespace: str, key: str, schema: type[T]) -> T | None: ...

    def save(self, namespace: str, key: str, model: BaseModel) -> Path: ...

    def clear(self) -> None: ...


class DocumentRenderer(Protocol):
    """One-page PDF renderer implemented in presentation."""

    def render(self, kind: Literal["resume", "letter"], data: dict[str, Any], output_path: Path | str) -> Path: ...


class BrowserFormDriver(Protocol):
    """Browser automation gateway for ATS form inspection and filling."""

    async def open(self, url: str) -> None: ...

    async def has_active_page(self) -> bool: ...

    async def has_final_submit(self) -> bool: ...

    async def read_job_posting(self, url: str) -> dict[str, Any]: ...

    async def enter_application_form(self, *, prefer_autofill: bool = True) -> bool: ...

    async def detect_blocker(self) -> str | None: ...

    async def detect_auth_screen(self) -> AuthScreen | None: ...

    async def switch_to_auth_mode(self, mode: Literal["sign_in", "create_account"]) -> bool: ...

    async def submit_create_account(self, email: str, password: str) -> tuple[str, str]: ...

    async def submit_sign_in(self, email: str, password: str) -> tuple[str, str]: ...

    async def submit_verification_code(self, code: str) -> tuple[str, str]: ...

    async def open_verification_link(self, url: str) -> bool: ...

    async def extract_fields(self) -> list[FormField]: ...

    async def advance_step(self) -> bool: ...

    async def get_validation_errors(self) -> list[str]: ...

    async def expand_repeater_section(self, section_kind: str, target_count: int) -> int: ...

    async def fill(self, selector: str, value: str | bool | list[str]) -> None: ...

    async def upload(self, selector: str, file_path: Path | str) -> None: ...

    async def capture_browser_login(self, site_key: str) -> SiteCredential | None: ...

    async def close(self) -> None: ...


class CredentialStore(Protocol):
    """Persistent local store for ATS portal account credentials inside `credentials/`."""

    def get(self, site_key: str, email: str | None = None) -> SiteCredential | None: ...

    def save(self, credential: SiteCredential) -> Path: ...

    def delete(self, site_key: str, email: str) -> None: ...

    def needs_credentials(self, site_key: str, auth_screen: AuthScreen) -> tuple[bool, SiteCredential | None]: ...


class VerificationEmailReader(Protocol):
    """Provider-agnostic read-only email verification reader (e.g. Gmail or iCloud MCP)."""

    def provider_name(self) -> str: ...

    def account_email(self) -> str | None: ...

    async def snapshot_inbox_state(self) -> dict[str, Any]: ...

    async def wait_for_verification(
        self,
        *,
        baseline_uids: dict[str, Any] | None = None,
        site_key: str = "",
        company: str = "",
        timeout_seconds: float = 45.0,
        poll_interval: float = 4.0,
    ) -> EmailVerification | None: ...


class EmailMcpProvisioner(Protocol):
    """Inspects email MCP readiness and constructs provider-specific verification readers."""

    def inspect(self, email: str | None, override: EmailMcpConfig | None = None) -> EmailSetupStatus: ...

    def build_reader(self, config: EmailMcpConfig) -> VerificationEmailReader: ...


class ApplicationStore(Protocol):
    """Persistent application tracker preventing duplicate submissions."""

    def get_by_url(self, job_url: str) -> ApplicationRecord | None: ...

    def save(self, record: ApplicationRecord) -> Path: ...

    def applied_urls(self) -> frozenset[str]: ...

    def applied_fingerprints(self) -> frozenset[tuple[str, str, str]]: ...


class CandidateStore(Protocol):
    """Single-candidate persistent store (id = 1) implemented in persistence."""

    def load_active(self, *, resume_sha256: str, new_user: bool = False) -> Candidate | None: ...

    def save_active(self, candidate: Candidate, *, resume_path: str, resume_sha256: str) -> None: ...

    def clear(self) -> None: ...


class SkippedJobStore(Protocol):
    """Persistent store for skipped/duplicate/errored job URLs."""

    def get_by_url(self, *, url: str) -> SkippedJob | None: ...

    def save(self, *, record: SkippedJob) -> None: ...


class ApplicationPackageRenderer(Protocol):
    """One-page résumé renderer plus optional cover letter, with audit enforcement."""

    def render_package(
        self,
        *,
        candidate: Candidate,
        job: Job,
        delta: TailoringDelta,
        output_dir: Path,
        letter: CoverLetter | None = None,
        warnings: Sequence[str] = (),
    ) -> ApplicationPackage: ...
