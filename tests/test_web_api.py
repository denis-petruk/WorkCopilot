"""Phase 21-22: routes, origin/host guards, SSE replay, artifact headers, static dist."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from domain.application import EmailSetupStatus
from domain.tailoring import ResumeSummary
from presentation.run_manager import RunConflict, StaleInterrupt
from presentation.web_api import create_app
from presentation.web_contracts import MaintenanceResult, RunRequest, RunSnapshot, UsageView

BASE = "http://127.0.0.1"
HEADERS = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}


class _Manager:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.status = "done"
        self.answer_calls: list[tuple[str, str, str, Any]] = []
        self.cancelled: list[str] = []
        self.acknowledged: list[int] = []
        self.clean_calls = 0
        self.reset_calls = 0
        self.conflict_maintenance = False
        self.shutdown_calls = 0
        self.updated = asyncio.Event()
        self.frames: list[tuple[int, dict[str, Any]]] = [
            (1, {"kind": "started", "seq": 1}),
            (2, {"kind": "interrupt", "seq": 2}),
        ]
        self.artifact_path = tmp_path / "resume.pdf"
        self.artifact_path.write_bytes(b"%PDF-1.4")

    def resumes(self) -> list[ResumeSummary]:
        return [
            ResumeSummary(
                resume_id="0123456789abcdef",
                filename="resume.pdf",
                size_bytes=8,
                modified_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        ]

    def preflight(self) -> dict[str, Any]:
        return {"ollama": True, "playwright": False, "models": {}, "num_ctx": 8192, "test_lane": False}

    def clean_cache(self) -> MaintenanceResult:
        if self.conflict_maintenance:
            raise RunConflict("A run is already active")
        self.clean_calls += 1
        return MaintenanceResult(cleaned=True, candidate_reset=False)

    def reset_candidate(self) -> MaintenanceResult:
        if self.conflict_maintenance:
            raise RunConflict("A run is already active")
        self.reset_calls += 1
        return MaintenanceResult(cleaned=True, candidate_reset=True)

    async def shutdown(self) -> None:
        self.shutdown_calls += 1

    async def start(self, request: RunRequest) -> RunSnapshot:
        if request.resume_id == "ffffffffffffffff":
            raise RunConflict("already active")
        return RunSnapshot(run_id="run1", status="waiting", quota=request.quota, usage=UsageView())

    def snapshot(self, run_id: str) -> RunSnapshot:
        if run_id != "run1":
            raise KeyError(run_id)
        return RunSnapshot(run_id="run1", status=self.status, quota=5)  # type: ignore[arg-type]

    async def answer(self, run_id: str, interrupt_id: str, stage: str, value: Any) -> None:
        if run_id != "run1":
            raise KeyError(run_id)
        if interrupt_id == "stale":
            raise StaleInterrupt("stale")
        if stage not in {"review_submission", "approve_review_job", "collect_single_field", "configure_email_mcp"}:
            raise ValueError("bad stage")
        self.answer_calls.append((run_id, interrupt_id, stage, value))

    async def cancel(self, run_id: str) -> None:
        if run_id != "run1":
            raise KeyError(run_id)
        self.cancelled.append(run_id)

    def acknowledge(self, run_id: str, seq: int) -> None:
        if run_id != "run1":
            raise KeyError(run_id)
        if seq > 2:
            raise ValueError("invalid acknowledgement")
        self.acknowledged.append(seq)

    def events(self, run_id: str, last: int | None = None) -> Any:
        if run_id != "run1":
            raise KeyError(run_id)
        return iter([frame for frame in self.frames if last is None or frame[0] > last])

    async def wait_for_update(
        self, run_id: str, timeout: float = 15.0, *, after_seq: int | None = None
    ) -> bool:
        if run_id != "run1":
            raise KeyError(run_id)
        latest = self.frames[-1][0] if self.frames else 0
        if after_seq is not None and latest > after_seq:
            return True
        if self.updated.is_set():
            self.updated.clear()
            return True
        try:
            await asyncio.wait_for(self.updated.wait(), timeout=timeout)
        except TimeoutError:
            return False
        self.updated.clear()
        return True

    def artifact(self, artifact_id: str) -> tuple[Path, str]:
        if artifact_id != "a" * 22:
            raise KeyError(artifact_id)
        return self.artifact_path, "resume.pdf"


@pytest.fixture()
def app(tmp_path: Path) -> Any:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>app</title>", encoding="utf-8")
    assets = dist / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("console.log('app')", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("SECRET", encoding="utf-8")
    return create_app(manager=_Manager(tmp_path), dist_dir=dist)


def _client(app: Any) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url=BASE)


def test_preflight_and_resumes(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            preflight = await client.get("/api/preflight")
            assert preflight.status_code == 200
            assert preflight.json()["num_ctx"] == 8192
            resumes = await client.get("/api/resumes")
            assert resumes.status_code == 200
            assert str(app.state.dist_dir) not in resumes.text
            assert "resume.pdf" in resumes.text

    asyncio.run(scenario())


def test_start_requires_same_origin(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            body = {"resume_id": "0123456789abcdef"}
            assert (await client.post("/api/runs", json=body)).status_code == 403
            foreign = {**HEADERS, "Origin": "http://evil.test"}
            assert (await client.post("/api/runs", json=body, headers=foreign)).status_code == 403
            assert (await client.post("/api/runs", json=body, headers={"Origin": BASE})).status_code == 403
            ok = await client.post("/api/runs", json=body, headers=HEADERS)
            assert ok.status_code == 201
            assert ok.json()["run_id"] == "run1"
            conflict = await client.post(
                "/api/runs", json={"resume_id": "ffffffffffffffff"}, headers=HEADERS
            )
            assert conflict.status_code == 409

    asyncio.run(scenario())


def test_run_request_rejects_transport_fields(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            for field, value in (
                ("test_lane", True),
                ("headless", True),
                ("output_dir", "/tmp"),
            ):
                response = await client.post(
                    "/api/runs",
                    json={"resume_id": "0123456789abcdef", field: value},
                    headers=HEADERS,
                )
                assert response.status_code == 422

    asyncio.run(scenario())


def test_unknown_run_is_404(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            assert (await client.get("/api/runs/missing")).status_code == 404
            assert (await client.get("/api/runs/missing/events")).status_code == 404

    asyncio.run(scenario())


def test_interrupt_answer_conflict_and_validation(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            ok = await client.post(
                "/api/runs/run1/interrupts/i1",
                json={"stage": "review_submission", "value": "retry"},
                headers=HEADERS,
            )
            assert ok.status_code == 204
            stale = await client.post(
                "/api/runs/run1/interrupts/stale",
                json={"stage": "review_submission", "value": "retry"},
                headers=HEADERS,
            )
            assert stale.status_code == 409
            invalid = await client.post(
                "/api/runs/run1/interrupts/i1",
                json={"stage": "submit", "value": "retry"},
                headers=HEADERS,
            )
            assert invalid.status_code == 422

    asyncio.run(scenario())


def test_cancel_requires_origin(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            assert (await client.post("/api/runs/run1/cancel")).status_code == 403
            assert (await client.post("/api/runs/run1/cancel", headers=HEADERS)).status_code == 204
            assert app.state.manager.cancelled == ["run1"]

    asyncio.run(scenario())


def test_sse_frames_and_replay(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            response = await client.get("/api/runs/run1/events")
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert "event: started" in response.text
            assert "id: 1" in response.text
            replay = await client.get("/api/runs/run1/events", headers={"Last-Event-ID": "1"})
            assert "event: started" not in replay.text
            assert "event: interrupt" in replay.text

    asyncio.run(scenario())


def test_artifact_headers_and_unknown(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            response = await client.get(f"/api/runs/run1/artifacts/{'a' * 22}")
            assert response.status_code == 200
            assert response.headers["content-type"] == "application/pdf"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["content-disposition"].startswith("inline")
            assert (await client.get("/api/runs/run1/artifacts/nope")).status_code == 404

    asyncio.run(scenario())


def test_static_dist_and_traversal(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            index = await client.get("/")
            assert index.status_code == 200 and "app" in index.text
            asset = await client.get("/assets/app.js")
            assert asset.status_code == 200
            assert "javascript" in asset.headers["content-type"]
            unknown = await client.get("/unknown/route")
            assert unknown.status_code == 200 and "<title>app</title>" in unknown.text
            traversal = await client.get("/%2e%2e/secret.txt")
            assert "SECRET" not in traversal.text

    asyncio.run(scenario())


def test_no_cors_headers(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            response = await client.get("/api/preflight")
            assert "access-control-allow-origin" not in response.headers

    asyncio.run(scenario())


def test_capability_scan(app: Any) -> None:
    paths = [getattr(route, "path", "") for route in app.routes]
    assert not any("submit" in path or "click" in path or "evaluate" in path for path in paths)


def test_event_ack_requires_same_origin_and_valid_cursor(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            path = "/api/runs/run1/events/ack"
            assert (await client.post(path, json={"seq": 1})).status_code == 403
            assert (await client.post(path, json={"seq": -1}, headers=HEADERS)).status_code == 422
            assert (await client.post(path, json={"seq": 3}, headers=HEADERS)).status_code == 422
            assert (await client.post(path, json={"seq": 1}, headers=HEADERS)).status_code == 204
            assert app.state.manager.acknowledged == [1]

    asyncio.run(scenario())


def test_sse_stays_open_across_waiting_emits_keepalive_and_drains_terminal(tmp_path: Path) -> None:
    manager = _Manager(tmp_path)
    manager.status = "waiting"
    dist = tmp_path / "dist"
    dist.mkdir()
    app = create_app(manager=manager, dist_dir=dist, sse_keepalive_seconds=0.02)

    async def scenario() -> None:
        async def drive_transitions() -> None:
            # Allow at least one keepalive timeout while waiting.
            await asyncio.sleep(0.05)
            manager.frames.append((3, {"kind": "progress", "seq": 3}))
            manager.status = "running"
            manager.updated.set()
            await asyncio.sleep(0.01)
            manager.frames.append((4, {"kind": "done", "seq": 4}))
            manager.status = "done"
            manager.updated.set()

        driver = asyncio.create_task(drive_transitions())
        try:
            async with _client(app) as client:
                response = await client.get("/api/runs/run1/events")
                assert response.status_code == 200
                text = response.text
                assert "event: started" in text
                assert "event: interrupt" in text
                assert ": keepalive\n\n" in text
                assert "event: progress" in text
                assert "event: done" in text
                assert "id: 4" in text
        finally:
            await driver

    asyncio.run(scenario())


def test_lifespan_invokes_manager_shutdown(tmp_path: Path) -> None:
    manager = _Manager(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    app = create_app(manager=manager, dist_dir=dist)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            assert manager.shutdown_calls == 0
        assert manager.shutdown_calls == 1

    asyncio.run(scenario())


def test_maintenance_routes_require_same_origin_and_respect_active_conflict(app: Any) -> None:
    async def scenario() -> None:
        async with _client(app) as client:
            for path in ("/api/maintenance/clean", "/api/maintenance/reset-candidate"):
                assert (await client.post(path)).status_code == 403
                foreign = {**HEADERS, "Origin": "http://evil.test"}
                assert (await client.post(path, headers=foreign)).status_code == 403

            clean_resp = await client.post("/api/maintenance/clean", headers=HEADERS)
            assert clean_resp.status_code == 200
            assert clean_resp.headers["cache-control"] == "no-store"
            assert clean_resp.json() == {"cleaned": True, "candidate_reset": False}
            assert app.state.manager.clean_calls == 1

            reset_resp = await client.post("/api/maintenance/reset-candidate", headers=HEADERS)
            assert reset_resp.status_code == 200
            assert reset_resp.headers["cache-control"] == "no-store"
            assert reset_resp.json() == {"cleaned": True, "candidate_reset": True}
            assert app.state.manager.reset_calls == 1

            app.state.manager.conflict_maintenance = True
            assert (await client.post("/api/maintenance/clean", headers=HEADERS)).status_code == 409
            assert (await client.post("/api/maintenance/reset-candidate", headers=HEADERS)).status_code == 409

    asyncio.run(scenario())


def test_email_setup_icloud_password_write_only_no_store_and_redaction(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    stored: list[tuple[str, str]] = []
    fail_keychain = False

    def store_fn(email: str, password: str) -> None:
        if fail_keychain:
            raise RuntimeError(f"Keychain locked while saving {password}")
        stored.append((email, password))

    manager = _Manager(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    app = create_app(manager=manager, dist_dir=dist, store_icloud_password_fn=store_fn)
    secret_pw = "zxqv-plmn-kjhg-fdsa"

    async def scenario() -> None:
        nonlocal fail_keychain
        with caplog.at_level(logging.DEBUG):
            async with _client(app) as client:
                payload = {"email": "alex@icloud.com", "app_password": secret_pw}
                assert (await client.post("/api/email-setup/icloud-password", json=payload)).status_code == 403
                assert (
                    await client.post(
                        "/api/email-setup/icloud-password",
                        json={**payload, "unexpected": "x"},
                        headers=HEADERS,
                    )
                ).status_code == 422

                ok = await client.post("/api/email-setup/icloud-password", json=payload, headers=HEADERS)
                assert ok.status_code == 204
                assert ok.headers["cache-control"] == "no-store"
                assert ok.content == b""
                assert stored == [("alex@icloud.com", secret_pw)]
                # Secret never entered manager events or logs.
                assert secret_pw not in str(manager.frames)
                assert secret_pw not in caplog.text

                fail_keychain = True
                unavailable = await client.post(
                    "/api/email-setup/icloud-password",
                    json={"email": "alex@icloud.com", "app_password": "custom-unformatted-secret"},
                    headers=HEADERS,
                )
                assert unavailable.status_code == 503
                assert unavailable.headers["cache-control"] == "no-store"
                assert "custom-unformatted-secret" not in unavailable.text
                assert unavailable.json()["detail"] == "OS Keychain is unavailable"

    asyncio.run(scenario())


def test_email_setup_gmail_oauth_keys_and_auth_routes(tmp_path: Path) -> None:
    staged: list[str] = []
    auth_calls = 0
    auth_should_fail = False
    ready_state = False

    class _FakeProvisioner:
        def inspect(self, email: str | None, override: Any = None) -> EmailSetupStatus:
            if ready_state:
                return EmailSetupStatus(provider="gmail", email=email or "", ready=True)
            return EmailSetupStatus(
                provider="gmail",
                email=email or "",
                ready=False,
                missing=["gmail_oauth_token"],
                instructions=["Authorize Gmail OAuth to complete Gmail verification setup."],
            )

    def stage_fn(raw_json: str) -> Path:
        if "installed" not in raw_json:
            raise ValueError("Invalid Google OAuth client keys JSON")
        staged.append(raw_json)
        return tmp_path / "gcp-oauth.keys.json"

    def auth_fn() -> Path:
        nonlocal auth_calls, ready_state
        auth_calls += 1
        if auth_should_fail:
            raise TimeoutError("OAuth timed out")
        ready_state = True
        return tmp_path / "credentials.json"

    manager = _Manager(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    app = create_app(
        manager=manager,
        dist_dir=dist,
        email_provisioner=_FakeProvisioner(),
        stage_gmail_oauth_keys_fn=stage_fn,
        run_gmail_oauth_flow_fn=auth_fn,
    )

    async def scenario() -> None:
        nonlocal auth_should_fail
        valid_json = '{"installed":{"client_id":"cid","client_secret":"GOCSPX-secret"}}'
        async with _client(app) as client:
            assert (
                await client.post("/api/email-setup/gmail-oauth-keys", json={"oauth_keys_json": valid_json})
            ).status_code == 403
            assert (await client.post("/api/email-setup/gmail-auth")).status_code == 403

            bad = await client.post(
                "/api/email-setup/gmail-oauth-keys",
                json={"oauth_keys_json": '{"wrong":1}'},
                headers=HEADERS,
            )
            assert bad.status_code == 422

            oversized = await client.post(
                "/api/email-setup/gmail-oauth-keys",
                json={"oauth_keys_json": "x" * 65_537},
                headers=HEADERS,
            )
            assert oversized.status_code == 422

            ok_keys = await client.post(
                "/api/email-setup/gmail-oauth-keys",
                json={"oauth_keys_json": valid_json},
                headers=HEADERS,
            )
            assert ok_keys.status_code == 200
            assert ok_keys.headers["cache-control"] == "no-store"
            assert ok_keys.json()["ready"] is False
            assert ok_keys.json()["missing"] == ["gmail_oauth_token"]
            assert "GOCSPX-secret" not in ok_keys.text
            assert staged == [valid_json]

            auth_should_fail = True
            failed_auth = await client.post("/api/email-setup/gmail-auth", headers=HEADERS)
            assert failed_auth.status_code == 503

            auth_should_fail = False
            ok_auth = await client.post("/api/email-setup/gmail-auth", headers=HEADERS)
            assert ok_auth.status_code == 200
            assert ok_auth.headers["cache-control"] == "no-store"
            assert ok_auth.json()["ready"] is True
            assert ok_auth.json()["missing"] == []
            assert auth_calls == 2

    asyncio.run(scenario())


def test_validation_error_422_strips_input_and_sets_no_store(tmp_path: Path) -> None:
    manager = _Manager(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    app = create_app(manager=manager, dist_dir=dist)

    oversized_password = "SUPER-SECRET-ICLOUD-PW-" + ("z" * 260)
    oversized_oauth = '{"installed":{"client_secret":"GOCSPX-topsecret-' + ("a" * 65_600) + '"}}'

    async def scenario() -> None:
        async with _client(app) as client:
            resp_pw = await client.post(
                "/api/email-setup/icloud-password",
                json={"email": "alex@icloud.com", "app_password": oversized_password},
                headers=HEADERS,
            )
            assert resp_pw.status_code == 422
            assert resp_pw.headers["cache-control"] == "no-store"
            assert "SUPER-SECRET-ICLOUD-PW" not in resp_pw.text
            assert all("input" not in err and "ctx" not in err for err in resp_pw.json()["detail"])

            resp_extra_pw = await client.post(
                "/api/email-setup/icloud-password",
                json={"email": "alex@icloud.com", "app_password": "abcd-efgh-ijkl-mnop", "extra": 1},
                headers=HEADERS,
            )
            assert resp_extra_pw.status_code == 422
            assert resp_extra_pw.headers["cache-control"] == "no-store"
            assert "abcd-efgh-ijkl-mnop" not in resp_extra_pw.text

            resp_oauth = await client.post(
                "/api/email-setup/gmail-oauth-keys",
                json={"oauth_keys_json": oversized_oauth},
                headers=HEADERS,
            )
            assert resp_oauth.status_code == 422
            assert resp_oauth.headers["cache-control"] == "no-store"
            assert "GOCSPX-topsecret" not in resp_oauth.text
            assert all("input" not in err and "ctx" not in err for err in resp_oauth.json()["detail"])

    asyncio.run(scenario())


def test_email_setup_errors_set_no_store_and_never_leak_filesystem_paths(tmp_path: Path) -> None:
    def fail_icloud(_email: str, _password: str) -> None:
        raise OSError("/Users/example/Library/Keychains/login.keychain-db locked")

    def fail_stage(_raw_json: str) -> Path:
        raise OSError("Permission denied: /Users/example/.gmail-mcp/gcp-oauth.keys.json")

    def fail_auth() -> Path:
        raise FileNotFoundError("Google OAuth keys file not found: /Users/example/.gmail-mcp/gcp-oauth.keys.json")

    manager = _Manager(tmp_path)
    dist = tmp_path / "dist"
    dist.mkdir()
    app = create_app(
        manager=manager,
        dist_dir=dist,
        store_icloud_password_fn=fail_icloud,
        stage_gmail_oauth_keys_fn=fail_stage,
        run_gmail_oauth_flow_fn=fail_auth,
    )

    async def scenario() -> None:
        async with _client(app) as client:
            r_icloud = await client.post(
                "/api/email-setup/icloud-password",
                json={"email": "alex@icloud.com", "app_password": "abcd-efgh-ijkl-mnop"},
                headers=HEADERS,
            )
            assert r_icloud.status_code == 503
            assert r_icloud.headers["cache-control"] == "no-store"
            assert "/Users/" not in r_icloud.text
            assert "Keychains" not in r_icloud.text

            r_keys = await client.post(
                "/api/email-setup/gmail-oauth-keys",
                json={"oauth_keys_json": '{"installed":{"client_id":"cid"}}'},
                headers=HEADERS,
            )
            assert r_keys.status_code == 503
            assert r_keys.headers["cache-control"] == "no-store"
            assert "/Users/" not in r_keys.text
            assert ".gmail-mcp" not in r_keys.text

            r_auth = await client.post("/api/email-setup/gmail-auth", headers=HEADERS)
            assert r_auth.status_code == 503
            assert r_auth.headers["cache-control"] == "no-store"
            assert "/Users/" not in r_auth.text
            assert ".gmail-mcp" not in r_auth.text

    asyncio.run(scenario())
