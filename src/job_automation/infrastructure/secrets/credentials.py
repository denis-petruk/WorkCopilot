"""Secrets in the system keychain: the NVIDIA key."""

from __future__ import annotations

import keyring

_SERVICE = "job-automation"


class KeyringStore:
    def get(self, ref: str) -> str | None:
        return keyring.get_password(_SERVICE, ref)

    def set(self, ref: str, secret: str) -> None:
        keyring.set_password(_SERVICE, ref, secret)
