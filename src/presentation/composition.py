"""Composition root for the zero-argument web launcher."""

from __future__ import annotations

import os
import shutil
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from application.orchestrator import build_proper_search_workflow
from infrastructure.browser_factory import build_browser
from infrastructure.email_mcp_router import (
    LocalEmailMcpProvisioner,
    run_gmail_oauth_flow,
    stage_gmail_oauth_keys_json,
    store_icloud_password,
)
from infrastructure.jobspy_scraper import JobSpyScraper
from infrastructure.ollama_client import OllamaLLMClient
from infrastructure.resume_parser import FileResumeParser
from persistence.application_store import JsonApplicationStore
from persistence.candidate_store import JsonCandidateStore
from persistence.json_cache import JsonFileCache
from persistence.resume_library import FileResumeLibrary
from persistence.skipped_job_store import JsonSkippedJobStore
from presentation.pdf_renderer import ReportLabPdfRenderer
from presentation.run_manager import RunManager

_REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = _REPO_ROOT / "data"
CACHE_DIR = _REPO_ROOT / ".cache"
CREDENTIALS_DIR = _REPO_ROOT / "credentials"
BROWSER_PROFILE_DIR = _REPO_ROOT / ".browser_profile"
DIST_DIR = _REPO_ROOT / "frontend" / "dist"


def clean_cache_files(cache_dir: Path, data_dir: Path) -> None:
    """Purge ephemeral extraction cache and legacy SQLite files while preserving records."""
    shutil.rmtree(cache_dir, ignore_errors=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    if data_dir.is_dir():
        for legacy in data_dir.glob("job_agent.db*"):
            if legacy.is_file() or legacy.is_symlink():
                legacy.unlink(missing_ok=True)


class _GraphWithBrowser:
    """Delegates graph calls while owning the browser handle for cancellation."""

    def __init__(self, graph: Any, browser: Any) -> None:
        self._graph = graph
        self.browser = browser

    async def ainvoke(self, payload: Any, config: dict[str, Any]) -> Any:
        return await self._graph.ainvoke(payload, config)

    async def astream(
        self,
        payload: Any,
        config: dict[str, Any],
        *,
        stream_mode: Any = None,
    ) -> AsyncIterator[Any]:
        kwargs: dict[str, Any] = {}
        if stream_mode is not None:
            kwargs["stream_mode"] = stream_mode
        async for chunk in self._graph.astream(payload, config, **kwargs):
            yield chunk


def _credentials() -> Any:
    try:
        from infrastructure.credential_vault import KeyringEncryptedCredentialStore

        return KeyringEncryptedCredentialStore(CREDENTIALS_DIR / "vault.enc")
    except Exception:
        return None


_UNSET: Any = object()


def build_web_app(
    *,
    fake_browser: Any = None,
    dist_dir: Path | None = None,
    test_lane: bool = False,
    data_dir: Path | None = None,
    cache_dir: Path | None = None,
    output_root: Path | None = None,
    llm: Any = None,
    scraper: Any = None,
    parser: Any = None,
    renderer: Any = None,
    email_provisioner: Any = None,
    credentials: Any = _UNSET,
    store_icloud_password_fn: Callable[[str, str], None] | None = None,
    stage_gmail_oauth_keys_fn: Callable[[str], Any] | None = None,
    run_gmail_oauth_flow_fn: Callable[[], Any] | None = None,
    sse_keepalive_seconds: float = 15.0,
) -> Any:
    """Build the FastAPI app with every production adapter wired once."""
    from presentation.web_api import create_app

    resolved_data = Path(data_dir) if data_dir is not None else DATA_DIR
    resolved_cache = Path(cache_dir) if cache_dir is not None else CACHE_DIR
    resolved_output = Path(output_root) if output_root is not None else (resolved_data.parent / "output")

    cache = JsonFileCache(resolved_cache)
    applied = JsonApplicationStore(resolved_data / "applications.json")
    skipped = JsonSkippedJobStore(resolved_data / "skipped_jobs.json")
    candidates = JsonCandidateStore(resolved_data / "candidates.json")
    library = FileResumeLibrary(resolved_data)
    resolved_llm = llm if llm is not None else OllamaLLMClient()
    resolved_renderer = renderer if renderer is not None else ReportLabPdfRenderer()
    resolved_provisioner = email_provisioner if email_provisioner is not None else LocalEmailMcpProvisioner()
    resolved_scraper = scraper if scraper is not None else JobSpyScraper()
    resolved_parser = parser if parser is not None else FileResumeParser()
    resolved_credentials = _credentials() if credentials is _UNSET else credentials

    def graph_factory() -> Any:
        browser = build_browser(
            test_lane=test_lane,
            fake=fake_browser,
            upload_roots=(resolved_output,),
            user_data_dir=BROWSER_PROFILE_DIR,
        )
        graph = build_proper_search_workflow(
            parser=resolved_parser,
            llm=resolved_llm,
            scraper=resolved_scraper,
            package_renderer=resolved_renderer,
            applied_store=applied,
            skipped_store=skipped,
            browser=browser,
            cache=cache,
            credentials=resolved_credentials,
            email_provisioner=resolved_provisioner,
            candidate_store=candidates,
        )
        return _GraphWithBrowser(graph, browser)

    def _default_store_icloud(email: str, app_password: str) -> None:
        service = (
            os.getenv("ICLOUD_KEYRING_SERVICE")
            or getattr(resolved_provisioner, "_icloud_keyring_service", "icloud-mcp")
            or "icloud-mcp"
        ).strip() or "icloud-mcp"
        backend = getattr(resolved_provisioner, "_keyring_backend", None)
        store_icloud_password(service, email, app_password, keyring_backend=backend)

    def _default_stage_gmail_keys(raw_json: str) -> Path:
        dest = getattr(resolved_provisioner, "_gmail_oauth_path", None)
        return stage_gmail_oauth_keys_json(raw_json, dest_path=dest)

    def _default_run_gmail_auth() -> Path:
        oauth_path = getattr(resolved_provisioner, "_gmail_oauth_path", None)
        creds_path = getattr(resolved_provisioner, "_gmail_credentials_path", None)
        return run_gmail_oauth_flow(oauth_path=oauth_path, credentials_path=creds_path)

    manager = RunManager(
        graph_factory=graph_factory,
        resume_library=library,
        output_root=resolved_output,
        llm=resolved_llm,
        test_lane=test_lane,
        clean_cache_fn=lambda: clean_cache_files(resolved_cache, resolved_data),
        reset_candidate_fn=candidates.clear,
        email_provisioner=resolved_provisioner,
    )
    return create_app(
        manager=manager,
        dist_dir=dist_dir or DIST_DIR,
        email_provisioner=resolved_provisioner,
        store_icloud_password_fn=store_icloud_password_fn or _default_store_icloud,
        stage_gmail_oauth_keys_fn=stage_gmail_oauth_keys_fn or _default_stage_gmail_keys,
        run_gmail_oauth_flow_fn=run_gmail_oauth_flow_fn or _default_run_gmail_auth,
        sse_keepalive_seconds=sse_keepalive_seconds,
    )
