"""Loopback-only FastAPI surface over RunManager; the browser never sees paths or secrets."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from presentation.redaction import configure_logging, redact_secrets
from presentation.run_manager import RunConflict, RunManager, StaleInterrupt
from presentation.web_contracts import (
    EmailSetupResult,
    GmailOAuthKeysRequest,
    IcloudPasswordRequest,
    MaintenanceResult,
    RunRequest,
    RunSnapshot,
)

_ALLOWED_HOSTS = ["127.0.0.1", "localhost"]


class AnswerBody(BaseModel):
    """One browser answer bound to a stage."""

    model_config = ConfigDict(extra="forbid")

    stage: str
    value: Any



class EventAckBody(BaseModel):
    """Highest event sequence processed by the client."""

    model_config = ConfigDict(extra="forbid")
    seq: int = Field(ge=0, strict=True)

def _guard_mutation(request: Any) -> None:
    """Refuse cross-origin mutations even though the app is loopback-only."""
    from fastapi import HTTPException

    origin = request.headers.get("origin", "")
    host = request.headers.get("host", "")
    fetch_site = request.headers.get("sec-fetch-site", "")
    if not origin or not host or origin.rstrip("/") != f"http://{host}" or fetch_site != "same-origin":
        raise HTTPException(
            status_code=403,
            detail="Cross-origin mutations are not allowed",
            headers={"Cache-Control": "no-store"},
        )


def _sse_frame(seq: int, frame: Mapping[str, Any]) -> str:
    kind = str(frame.get("kind") or "message")
    data = json.dumps(dict(frame), ensure_ascii=False, separators=(",", ":"))
    return f"id: {seq}\nevent: {kind}\ndata: {data}\n\n"


def _resolve_static(dist_dir: Path, relative: str) -> Path | None:
    """Return a contained regular file inside dist_dir, or None."""
    if not dist_dir.is_dir():
        return None
    try:
        candidate = (dist_dir / relative).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not candidate.is_file() or not candidate.is_relative_to(dist_dir.resolve()):
        return None
    return candidate


def _register_redaction_secret(secret: str) -> None:
    """Register a runtime secret with any active root SecretRedactionFilter."""
    if not secret:
        return
    root_logger = logging.getLogger()
    for flt in root_logger.filters:
        register = getattr(flt, "register_secret", None)
        if callable(register):
            register(secret)


def _email_setup_result(provisioner: Any, *, default_ready: bool) -> EmailSetupResult:
    """Inspect Gmail MCP readiness without exposing raw secrets."""
    if provisioner is not None and hasattr(provisioner, "inspect"):
        status = provisioner.inspect("gmail-setup@gmail.com")
        return EmailSetupResult(
            ready=bool(getattr(status, "ready", default_ready)),
            provider=str(getattr(status, "provider", "gmail") or "gmail"),
            missing=[str(item)[:100] for item in list(getattr(status, "missing", []) or [])[:20]],
            instructions=[
                redact_secrets(str(item))[:300]
                for item in list(getattr(status, "instructions", []) or [])[:20]
            ],
        )
    if default_ready:
        return EmailSetupResult(ready=True, provider="gmail", missing=[], instructions=[])
    return EmailSetupResult(
        ready=False,
        provider="gmail",
        missing=["gmail_oauth_token"],
        instructions=["Authorize Gmail OAuth to complete Gmail verification setup."],
    )


def _parse_web_port(raw: str | None) -> int:
    """Validate JOB_AGENT_WEB_PORT strictly as an integer in 1..65535."""
    if raw is None or raw == "":
        return 8765
    try:
        port = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid JOB_AGENT_WEB_PORT={raw!r}: expected an integer in 1..65535") from exc
    if port < 1 or port > 65535:
        raise ValueError(f"Invalid JOB_AGENT_WEB_PORT={raw!r}: expected an integer in 1..65535")
    return port


def create_app(
    *,
    manager: RunManager,
    dist_dir: Path,
    email_provisioner: Any = None,
    store_icloud_password_fn: Callable[[str, str], None] | None = None,
    stage_gmail_oauth_keys_fn: Callable[[str], Any] | None = None,
    run_gmail_oauth_flow_fn: Callable[[], Any] | None = None,
    sse_keepalive_seconds: float = 15.0,
) -> Any:
    """Build the FastAPI app for one local run manager (FastAPI imported lazily)."""
    from fastapi import FastAPI, HTTPException, Request, Response
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
    from starlette.middleware.trustedhost import TrustedHostMiddleware

    # Route annotations are evaluated by FastAPI against this module's globals.
    globals().update({"Request": Request, "Response": Response})

    provisioner = email_provisioner if email_provisioner is not None else getattr(manager, "email_provisioner", None)

    def _default_store_icloud(email: str, app_password: str) -> None:
        from infrastructure.email_mcp_router import store_icloud_password

        service = (
            os.getenv("ICLOUD_KEYRING_SERVICE")
            or getattr(provisioner, "_icloud_keyring_service", "icloud-mcp")
            or "icloud-mcp"
        ).strip() or "icloud-mcp"
        backend = getattr(provisioner, "_keyring_backend", None)
        store_icloud_password(service, email, app_password, keyring_backend=backend)

    def _default_stage_gmail_keys(raw_json: str) -> Any:
        from infrastructure.email_mcp_router import stage_gmail_oauth_keys_json

        dest = getattr(provisioner, "_gmail_oauth_path", None)
        return stage_gmail_oauth_keys_json(raw_json, dest_path=dest)

    def _default_run_gmail_auth() -> Any:
        from infrastructure.email_mcp_router import run_gmail_oauth_flow

        oauth_path = getattr(provisioner, "_gmail_oauth_path", None)
        creds_path = getattr(provisioner, "_gmail_credentials_path", None)
        return run_gmail_oauth_flow(oauth_path=oauth_path, credentials_path=creds_path)

    store_icloud = store_icloud_password_fn or _default_store_icloud
    stage_gmail_keys = stage_gmail_oauth_keys_fn or _default_stage_gmail_keys
    run_gmail_auth = run_gmail_oauth_flow_fn or _default_run_gmail_auth

    @asynccontextmanager
    async def lifespan(_app: Any) -> AsyncIterator[None]:
        try:
            yield
        finally:
            shutdown = getattr(manager, "shutdown", None)
            if callable(shutdown):
                await shutdown()

    root = Path(dist_dir).resolve()
    app = FastAPI(title="job-agent-web", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_ALLOWED_HOSTS)
    app.state.manager = manager
    app.state.dist_dir = root

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Any, exc: Any) -> Any:
        sanitized: list[dict[str, Any]] = []
        for err in exc.errors():
            entry = {key: value for key, value in err.items() if key not in {"input", "ctx"}}
            if "msg" in entry:
                entry["msg"] = redact_secrets(str(entry["msg"]))[:300]
            sanitized.append(entry)
        return JSONResponse(
            status_code=422,
            content={"detail": sanitized},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/preflight")
    def preflight() -> dict[str, Any]:
        return manager.preflight()

    @app.get("/api/resumes")
    def resumes() -> list[dict[str, Any]]:
        return [summary.model_dump(mode="json") for summary in manager.resumes()]

    @app.post("/api/maintenance/clean", response_model=MaintenanceResult)
    async def maintenance_clean(request: Request) -> Response:
        _guard_mutation(request)
        try:
            result = manager.clean_cache()
        except RunConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @app.post("/api/maintenance/reset-candidate", response_model=MaintenanceResult)
    async def maintenance_reset_candidate(request: Request) -> Response:
        _guard_mutation(request)
        try:
            result = manager.reset_candidate()
        except RunConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(content=result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @app.post("/api/email-setup/icloud-password", status_code=204)
    async def email_setup_icloud_password(body: IcloudPasswordRequest, request: Request) -> Response:
        _guard_mutation(request)
        _register_redaction_secret(body.app_password)
        try:
            await asyncio.to_thread(store_icloud, body.email, body.app_password)
        except ValueError as exc:
            detail = redact_secrets(str(exc), extra_secrets=(body.app_password,))[:300]
            raise HTTPException(status_code=422, detail=detail, headers={"Cache-Control": "no-store"}) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="OS Keychain is unavailable",
                headers={"Cache-Control": "no-store"},
            ) from exc
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.post("/api/email-setup/gmail-oauth-keys", response_model=EmailSetupResult)
    async def email_setup_gmail_oauth_keys(body: GmailOAuthKeysRequest, request: Request) -> Response:
        _guard_mutation(request)
        try:
            await asyncio.to_thread(stage_gmail_keys, body.oauth_keys_json)
        except ValueError as exc:
            detail = redact_secrets(str(exc))[:300]
            raise HTTPException(status_code=422, detail=detail, headers={"Cache-Control": "no-store"}) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Failed to stage Gmail OAuth keys",
                headers={"Cache-Control": "no-store"},
            ) from exc
        result = _email_setup_result(provisioner, default_ready=False)
        return JSONResponse(content=result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @app.post("/api/email-setup/gmail-auth", response_model=EmailSetupResult)
    async def email_setup_gmail_auth(request: Request) -> Response:
        _guard_mutation(request)
        try:
            await asyncio.to_thread(run_gmail_auth)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=503,
                detail="Gmail OAuth client keys are not configured",
                headers={"Cache-Control": "no-store"},
            ) from exc
        except Exception as exc:
            detail = (
                "Gmail OAuth flow timed out"
                if isinstance(exc, TimeoutError) or type(exc).__name__ == "TimeoutExpired"
                else "Gmail OAuth flow failed"
            )
            raise HTTPException(
                status_code=503,
                detail=detail,
                headers={"Cache-Control": "no-store"},
            ) from exc
        result = _email_setup_result(provisioner, default_ready=True)
        return JSONResponse(content=result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @app.post("/api/runs", status_code=201)
    async def start_run(body: RunRequest, request: Request) -> dict[str, Any]:
        _guard_mutation(request)
        try:
            snapshot = await manager.start(body)
        except RunConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown résumé") from exc
        return {"run_id": snapshot.run_id, "snapshot": snapshot.model_dump(mode="json")}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> RunSnapshot:
        try:
            return manager.snapshot(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown run") from exc

    @app.post("/api/runs/{run_id}/interrupts/{interrupt_id}")
    async def answer(run_id: str, interrupt_id: str, body: AnswerBody, request: Request) -> Response:
        _guard_mutation(request)
        try:
            await manager.answer(run_id, interrupt_id, body.stage, body.value)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown run") from exc
        except StaleInterrupt as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)[:200]) from exc
        return Response(status_code=204)

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel(run_id: str, request: Request) -> Response:
        _guard_mutation(request)
        try:
            await manager.cancel(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown run") from exc
        return Response(status_code=204)

    @app.post("/api/runs/{run_id}/events/ack")
    async def acknowledge_events(run_id: str, body: EventAckBody, request: Request) -> Response:
        _guard_mutation(request)
        try:
            manager.acknowledge(run_id, body.seq)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown run") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(status_code=204)

    @app.get("/api/runs/{run_id}/events")
    async def events(run_id: str, request: Request) -> StreamingResponse:
        try:
            manager.snapshot(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown run") from exc
        last_header = request.headers.get("last-event-id", "")
        cursor = int(last_header) if last_header.isdigit() else None

        async def stream() -> AsyncIterator[str]:
            seen = cursor
            while True:
                frames = list(manager.events(run_id, seen))
                for seq, frame in frames:
                    yield _sse_frame(seq, frame)
                    seen = seq
                try:
                    status = manager.snapshot(run_id).status
                except KeyError:
                    return
                if status not in {"running", "waiting"}:
                    tail = list(manager.events(run_id, seen))
                    for seq, frame in tail:
                        yield _sse_frame(seq, frame)
                        seen = seq
                    return
                if await request.is_disconnected():
                    return
                waiter = getattr(manager, "wait_for_update", None)
                if callable(waiter):
                    try:
                        updated = await waiter(run_id, timeout=sse_keepalive_seconds, after_seq=seen)
                    except TypeError:
                        updated = await waiter(run_id, timeout=sse_keepalive_seconds)
                    except KeyError:
                        return
                    if not updated:
                        if await request.is_disconnected():
                            return
                        yield ": keepalive\n\n"
                else:
                    await asyncio.sleep(0.05)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/runs/{run_id}/artifacts/{artifact_id}")
    def artifact(run_id: str, artifact_id: str) -> FileResponse:
        try:
            if manager.snapshot(run_id).run_id != run_id:
                raise KeyError(artifact_id)
            path, filename = manager.artifact(artifact_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown artifact") from exc
        return FileResponse(
            path,
            media_type="application/pdf",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "Content-Disposition": f'inline; filename="{filename}"',
            },
        )

    @app.get("/")
    def index() -> Response:
        page = _resolve_static(root, "index.html")
        if page is None:
            return HTMLResponse(
                "<!doctype html><title>job-agent-web</title><p>Front-end build not found.</p>",
                headers={"Cache-Control": "no-store"},
            )
        return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-store"})

    @app.get("/{asset_path:path}")
    def asset(asset_path: str) -> Response:
        page = _resolve_static(root, asset_path) or _resolve_static(root, "index.html")
        if page is None:
            raise HTTPException(status_code=404, detail="Not found")
        media = "application/octet-stream"
        if page.suffix == ".html":
            media = "text/html"
        elif page.suffix == ".js":
            media = "text/javascript"
        elif page.suffix == ".css":
            media = "text/css"
        elif page.suffix == ".svg":
            media = "image/svg+xml"
        return FileResponse(page, media_type=media, headers={"Cache-Control": "no-store"})

    return app


def web_main(argv: Sequence[str] | None = None) -> int:
    """Zero-flag launcher; any argument or invalid port exits 2 without binding."""
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        print("usage: job-agent (no arguments; set JOB_AGENT_WEB_PORT to change the port)", file=sys.stderr)
        return 2
    try:
        port = _parse_web_port(os.getenv("JOB_AGENT_WEB_PORT"))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    configure_logging()
    lane = os.getenv("JOB_AGENT_TEST_LANE") == "1"
    print(f"job-agent: http://127.0.0.1:{port}")
    if lane:
        print("TEST LANE: synthetic browser only; no live ATS will be touched")
    import uvicorn

    from presentation.composition import build_web_app

    app = build_web_app(test_lane=lane)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
    return 0


__all__ = ["AnswerBody", "EventAckBody", "create_app", "web_main"]
