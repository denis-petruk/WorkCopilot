"""Keychain-backed Fernet credential vault for ATS logins (owner-only, zero plaintext at rest)."""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from domain.application import AuthScreen, SiteCredential
from domain.text import canonical_site_key, normalize_text

VAULT_SERVICE = "job-agent-credential-vault"
VAULT_USERNAME = "master-key"
_REQUIRES_CREDENTIALS = frozenset({"sign_in", "create_account"})
_PBKDF2_ITERATIONS = 480_000


def _utc_now() -> str:
    return datetime.now(tz=UTC).replace(microsecond=0).isoformat()


class KeyringEncryptedCredentialStore:
    """Fernet-encrypted `SiteCredential` store whose master key lives in the OS keychain."""

    def __init__(
        self,
        vault_path: Path | str = "credentials/vault.enc",
        *,
        keyring_module: Any = None,
        passphrase_provider: Callable[[str], str] | None = None,
    ) -> None:
        self.vault_path = Path(vault_path)
        self.salt_path = self.vault_path.with_suffix(".salt")
        self._keyring = keyring_module
        self._passphrase_provider = passphrase_provider
        self._fernet: Fernet | None = None

    # --- master key handling -------------------------------------------------
    def _resolve_keyring(self) -> Any:
        if self._keyring is None:
            import keyring

            self._keyring = keyring
        return self._keyring

    def _key_from_keyring(self) -> bytes | None:
        try:
            keyring = self._resolve_keyring()
            stored = keyring.get_password(VAULT_SERVICE, VAULT_USERNAME)
            if stored:
                return str(stored).encode("utf-8")
            generated = Fernet.generate_key()
            keyring.set_password(VAULT_SERVICE, VAULT_USERNAME, generated.decode("utf-8"))
            return generated
        except Exception:
            return None

    def _key_from_passphrase(self) -> bytes:
        if self._passphrase_provider is None:
            raise RuntimeError("OS keychain is unavailable for credential vault")
        salt = self._load_or_create_salt()
        passphrase = str(self._passphrase_provider("Credential vault passphrase: ")).strip()
        if not passphrase:
            raise RuntimeError("A non-empty passphrase is required when the OS keychain is unavailable")
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=_PBKDF2_ITERATIONS,
        )
        return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))

    def _load_or_create_salt(self) -> bytes:
        if self.salt_path.is_file():
            return self.salt_path.read_bytes()
        self.salt_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.salt_path.parent, 0o700)
        except OSError:
            pass
        salt = os.urandom(16)
        fd = os.open(self.salt_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(salt)
        return salt

    def _cipher(self) -> Fernet:
        if self._fernet is not None:
            return self._fernet
        key = self._key_from_keyring() or self._key_from_passphrase()
        try:
            self._fernet = Fernet(key)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("Credential vault master key is invalid") from exc
        return self._fernet

    # --- persistence ---------------------------------------------------------
    def _read_entries(self) -> dict[str, list[dict[str, object]]]:
        if not self.vault_path.is_file():
            return {}
        try:
            plaintext = self._cipher().decrypt(self.vault_path.read_bytes())
        except InvalidToken as exc:
            raise RuntimeError("Credential vault could not be decrypted with the current master key") from exc
        payload = json.loads(plaintext.decode("utf-8"))
        raw_entries = payload.get("entries") if isinstance(payload, dict) else None
        return raw_entries if isinstance(raw_entries, dict) else {}

    def _write_entries(self, entries: dict[str, list[dict[str, object]]]) -> None:
        self.vault_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.vault_path.parent, 0o700)
        except OSError:
            pass
        payload = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False).encode("utf-8")
        ciphertext = self._cipher().encrypt(payload)
        tmp = self.vault_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(ciphertext)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, self.vault_path)
        try:
            os.chmod(self.vault_path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _site_key(site_key: str) -> str:
        raw = site_key.strip()
        return canonical_site_key(raw) if "://" in raw else raw.casefold()

    # --- port surface --------------------------------------------------------
    def get(self, site_key: str, email: str | None = None) -> SiteCredential | None:
        """Return the decrypted credential for `site_key` (optionally scoped to `email`), or None."""
        stored = self._read_entries().get(self._site_key(site_key), [])
        if email:
            target = normalize_text(email)
            for raw in stored:
                if normalize_text(str(raw.get("email") or "")) == target:
                    return SiteCredential.model_validate(raw)
            return None
        return SiteCredential.model_validate(stored[0]) if stored else None

    def save(self, credential: SiteCredential) -> Path:
        """Encrypt and upsert `credential`, then return the vault path."""
        site = self._site_key(credential.site_key)
        entries = self._read_entries()
        now = _utc_now()
        stored = entries.get(site, [])
        target = normalize_text(credential.email)
        existing = next(
            (raw for raw in stored if normalize_text(str(raw.get("email") or "")) == target),
            None,
        )
        created_at = str((existing or {}).get("created_at") or credential.created_at or now)
        record = credential.model_copy(
            update={"site_key": site, "created_at": created_at, "updated_at": now}
        ).model_dump(mode="json")
        entries[site] = [raw for raw in stored if normalize_text(str(raw.get("email") or "")) != target]
        entries[site].append(record)
        self._write_entries(entries)
        return self.vault_path

    def delete(self, site_key: str, email: str) -> None:
        """Remove the credential for `email` under `site_key`."""
        site = self._site_key(site_key)
        entries = self._read_entries()
        stored = entries.get(site)
        if not stored:
            return
        target = normalize_text(email)
        remaining = [raw for raw in stored if normalize_text(str(raw.get("email") or "")) != target]
        if len(remaining) == len(stored):
            return
        if remaining:
            entries[site] = remaining
        else:
            del entries[site]
        self._write_entries(entries)

    def needs_credentials(
        self, site_key: str, auth_screen: AuthScreen | str | None
    ) -> tuple[bool, SiteCredential | None]:
        """Decide deterministically whether an auth wall needs a stored credential (no lookup for `none`)."""
        screen = str(auth_screen or "").strip().casefold()
        if screen not in _REQUIRES_CREDENTIALS:
            return False, None
        return True, self.get(site_key)

    def site_keys(self) -> tuple[str, ...]:
        """Return the stored site keys without decrypting any credential payload."""
        return tuple(sorted(self._read_entries()))
