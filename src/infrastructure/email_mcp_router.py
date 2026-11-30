"""Provider-routing provisioner and Keychain/OAuth setup helpers for Gmail and iCloud MCP."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from email.utils import parseaddr
from pathlib import Path
from typing import Any

try:
    import keyring
except ImportError:  # pragma: no cover
    keyring = None  # type: ignore[assignment]

from application.ports import VerificationEmailReader
from domain.application import EmailMcpConfig, EmailSetupStatus
from domain.text import detect_email_provider
from infrastructure.gmail_mcp_client import (
    GmailMcpVerificationReader,
    resolve_gmail_credentials_path,
    resolve_gmail_mcp_command,
    resolve_gmail_oauth_path,
)
from infrastructure.icloud_mcp_client import ICloudMcpVerificationReader, resolve_icloud_mcp_command


def _clean_email_address(email: str | None) -> str:
    """Extract the bare email address from optional display-name syntax."""
    raw = str(email or "").strip()
    if "<" in raw and ">" in raw:
        _, parsed = parseaddr(raw)
        return parsed.strip()
    return raw


def _is_valid_json_dict(path: Path) -> bool:
    """Return True when `path` exists and decodes as a JSON object."""
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(data, dict)


def _ensure_private_parent(target: Path) -> None:
    """Create parent directory for credential files with restrictive permissions when newly created or `.gmail-mcp`."""
    created = not target.parent.exists()
    target.parent.mkdir(parents=True, exist_ok=True)
    if created or target.parent.name == ".gmail-mcp":
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass


def store_icloud_password(
    service: str,
    email: str,
    password: str,
    *,
    keyring_backend: Any | None = None,
) -> None:
    """Store an Apple app-specific password in the OS Keychain without echoing or returning it."""
    clean_service = (service or "").strip()
    if not clean_service:
        raise ValueError("Keychain service name must not be empty")
    clean_email = _clean_email_address(email)
    if not clean_email or "@" not in clean_email:
        raise ValueError("A valid iCloud email address is required")
    clean_password = password.strip() if isinstance(password, str) else ""
    if not clean_password:
        raise ValueError("iCloud app-specific password must not be empty")

    backend = keyring_backend if keyring_backend is not None else keyring
    if backend is None:
        raise RuntimeError("OS keyring backend is unavailable")
    backend.set_password(clean_service, clean_email, clean_password)


MAX_GMAIL_OAUTH_JSON_BYTES = 65_536


def stage_gmail_oauth_keys_json(
    raw_json: str,
    dest_path: str | Path | None = None,
) -> Path:
    """Validate a Google OAuth desktop/web client JSON payload and write it atomically with `0o600` permissions."""
    if not isinstance(raw_json, str):
        raise ValueError("Google OAuth client keys JSON must be a string")
    if len(raw_json.encode("utf-8")) > MAX_GMAIL_OAUTH_JSON_BYTES:
        raise ValueError(f"Google OAuth client keys JSON exceeds {MAX_GMAIL_OAUTH_JSON_BYTES} bytes")
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid Google OAuth JSON: {exc}") from exc
    if not isinstance(payload, dict) or not any(isinstance(payload.get(k), dict) for k in ("installed", "web")):
        raise ValueError(
            "Invalid Google OAuth client keys JSON (expected 'installed' or 'web' object)"
        )

    target = resolve_gmail_oauth_path(dest_path)
    _ensure_private_parent(target)
    tmp = target.with_suffix(f"{target.suffix}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(raw_json)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def stage_gmail_oauth_keys(
    source_path: str | Path,
    dest_path: str | Path | None = None,
) -> Path:
    """Validate and copy Google OAuth desktop/web client JSON into `~/.gmail-mcp/` with `0o600` permissions."""
    src = Path(source_path).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f"Google OAuth keys file not found: {src}")

    raw_text = src.read_text(encoding="utf-8")
    return stage_gmail_oauth_keys_json(raw_text, dest_path=dest_path)


def run_gmail_oauth_flow(
    oauth_path: str | Path | None = None,
    credentials_path: str | Path | None = None,
    *,
    runner: Callable[..., Any] | None = None,
    timeout: float | None = 300.0,
) -> Path:
    """Run `@gongrzhe/server-gmail-autoauth-mcp auth` interactively and enforce `0o600` on credentials."""
    resolved_oauth = resolve_gmail_oauth_path(oauth_path)
    if not resolved_oauth.is_file():
        raise FileNotFoundError(f"Google OAuth keys file not found: {resolved_oauth}")
    if not _is_valid_json_dict(resolved_oauth):
        raise ValueError(f"Invalid JSON in Google OAuth keys file: {resolved_oauth}")

    resolved_creds = resolve_gmail_credentials_path(credentials_path)
    _ensure_private_parent(resolved_creds)

    cmd, args = resolve_gmail_mcp_command()
    env = dict(os.environ)
    env["GMAIL_OAUTH_PATH"] = str(resolved_oauth)
    env["GMAIL_CREDENTIALS_PATH"] = str(resolved_creds)

    sub_runner = runner if runner is not None else subprocess.run
    result = sub_runner([cmd, *args, "auth"], env=env, check=False, timeout=timeout)
    returncode = getattr(result, "returncode", 0)
    if returncode != 0:
        raise RuntimeError(f"Gmail MCP OAuth flow failed with exit code {returncode}")
    if not _is_valid_json_dict(resolved_creds):
        raise RuntimeError(f"Gmail OAuth completed, but valid credentials JSON was not found at {resolved_creds}")
    try:
        os.chmod(resolved_creds, 0o600)
    except OSError:
        pass
    return resolved_creds


class LocalEmailMcpProvisioner:
    """Inspects Gmail/iCloud MCP readiness from local Keychain/OAuth state and builds readers."""

    def __init__(
        self,
        *,
        keyring_backend: Any | None = None,
        icloud_keyring_service: str = "icloud-mcp",
        gmail_oauth_path: str | Path | None = None,
        gmail_credentials_path: str | Path | None = None,
    ) -> None:
        self._keyring_backend = keyring_backend
        self._icloud_keyring_service = icloud_keyring_service
        self._gmail_oauth_path = gmail_oauth_path
        self._gmail_credentials_path = gmail_credentials_path

    def _get_keyring(self) -> Any | None:
        return self._keyring_backend if self._keyring_backend is not None else keyring

    def _inspect_icloud(self, email: str, override: EmailMcpConfig | None) -> EmailSetupStatus:
        service = (
            override.icloud_keyring_service
            if override is not None
            else (os.getenv("ICLOUD_KEYRING_SERVICE") or self._icloud_keyring_service)
        ).strip() or "icloud-mcp"

        missing: list[str] = []
        instructions: list[str] = []

        try:
            resolve_icloud_mcp_command()
        except RuntimeError as exc:
            missing.append("icloud_mcp_command")
            instructions.append(str(exc))

        has_password = bool((os.getenv("ICLOUD_APP_PASSWORD") or "").strip())
        if not has_password:
            backend = self._get_keyring()
            if backend is not None:
                try:
                    secret = backend.get_password(service, email)
                    if not (secret and str(secret).strip()) and email != email.casefold():
                        secret = backend.get_password(service, email.casefold())
                    has_password = bool(secret and str(secret).strip())
                except Exception as exc:
                    instructions.append(f"Could not query OS Keychain service '{service}': {exc}")

        if not has_password:
            missing.append("icloud_app_password")
            instructions.append(
                f"Save an Apple app-specific password for {email} in OS Keychain "
                f"(service '{service}') or configure ICLOUD_APP_PASSWORD."
            )

        if missing:
            return EmailSetupStatus(
                provider="icloud",
                email=email,
                ready=False,
                missing=missing,
                instructions=instructions,
            )

        return EmailSetupStatus(
            provider="icloud",
            email=email,
            ready=True,
            config=EmailMcpConfig(
                provider="icloud",
                email=email,
                icloud_keyring_service=service,
            ),
        )

    def _inspect_gmail(self, email: str, override: EmailMcpConfig | None) -> EmailSetupStatus:
        oauth_path = resolve_gmail_oauth_path(
            (override.gmail_oauth_path if override is not None else None) or self._gmail_oauth_path
        )
        creds_path = resolve_gmail_credentials_path(
            (override.gmail_credentials_path if override is not None else None) or self._gmail_credentials_path
        )

        missing: list[str] = []
        instructions: list[str] = []

        try:
            resolve_gmail_mcp_command()
        except RuntimeError as exc:
            missing.append("gmail_mcp_command")
            instructions.append(str(exc))

        if not _is_valid_json_dict(oauth_path):
            missing.append("gmail_oauth_keys")
            instructions.append(
                "Upload or provide your Google Cloud OAuth client keys JSON to configure Gmail verification."
            )

        if not _is_valid_json_dict(creds_path):
            missing.append("gmail_oauth_token")
            instructions.append(
                "Authorize Gmail OAuth to complete Gmail verification setup."
            )

        if missing:
            return EmailSetupStatus(
                provider="gmail",
                email=email,
                ready=False,
                missing=missing,
                instructions=instructions,
            )

        return EmailSetupStatus(
            provider="gmail",
            email=email,
            ready=True,
            config=EmailMcpConfig(
                provider="gmail",
                email=email,
                gmail_oauth_path=str(oauth_path),
                gmail_credentials_path=str(creds_path),
            ),
        )

    def inspect(self, email: str | None, override: EmailMcpConfig | None = None) -> EmailSetupStatus:
        """Inspect readiness of the Gmail or iCloud MCP backend for `email` (or explicit `override`)."""
        raw_email = override.email if override is not None else email
        target_email = _clean_email_address(raw_email)
        provider = detect_email_provider(target_email)

        if provider == "unsupported":
            return EmailSetupStatus(
                provider="unsupported",
                email=target_email,
                ready=False,
                missing=["supported_email"],
                instructions=[
                    "Only Gmail (@gmail.com/@googlemail.com) and iCloud (@icloud.com/@me.com/@mac.com) "
                    "accounts are supported for automated ATS email confirmation. Provide a Gmail or iCloud "
                    "email address, or skip email setup."
                ],
            )

        if override is not None and override.provider != provider:
            return EmailSetupStatus(
                provider=override.provider,
                email=target_email,
                ready=False,
                missing=["supported_email"],
                instructions=[
                    f"Email '{target_email}' belongs to {provider}, which does not match "
                    f"provider '{override.provider}'."
                ],
            )

        if provider == "icloud":
            return self._inspect_icloud(target_email, override)
        return self._inspect_gmail(target_email, override)

    def build_reader(self, config: EmailMcpConfig) -> VerificationEmailReader:
        """Construct the provider-specific read-only `VerificationEmailReader` from `config`."""
        clean_email = _clean_email_address(config.email)
        if config.provider == "icloud":
            return ICloudMcpVerificationReader(
                username=clean_email,
                keyring_service=config.icloud_keyring_service,
            )
        if config.provider == "gmail":
            return GmailMcpVerificationReader(
                email=clean_email,
                oauth_path=config.gmail_oauth_path or self._gmail_oauth_path,
                credentials_path=config.gmail_credentials_path or self._gmail_credentials_path,
            )
        raise ValueError(f"Unsupported email MCP provider: {config.provider}")
