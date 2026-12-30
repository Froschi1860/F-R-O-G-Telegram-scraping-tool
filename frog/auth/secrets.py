"""API hashes in the operating system's credential store.

Windows: Credential Manager; macOS: Keychain; Linux: Secret Service (GNOME
Keyring, KWallet). The credential store protects secrets with the user's
login, unlike FROG v1.0's file that was encrypted with a key written in the
source code. Where no credential store is usable (e.g. a Linux server without
a desktop session), FROG keeps the hash in its own file as before and says so.

The ``.session`` files in ``AppData/auth`` stay files: Telethon needs them
for its entity cache. They give full access to the Telegram account and must
be protected like a password (disk encryption, no shared folders).
"""

from __future__ import annotations

import threading
from typing import Any, Protocol

SERVICE = "F-R-O-G Telegram API hash"
_PROBE_USER = "frog-availability-check"


class Backend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


def default_backend() -> Backend | None:
    """The system credential store, or None if keyring is not installed."""
    try:
        import keyring
    except ImportError:
        return None
    backend: Backend = keyring.get_keyring()
    return backend


class SecretStore:
    """Stores one API hash per phone number in the credential store."""

    def __init__(self, backend: Backend | None | str = "default") -> None:
        self._backend: Backend | None = (
            default_backend() if backend == "default" else backend  # type: ignore[assignment]
        )
        self._available: bool | None = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        """True if secrets can really be written and read back (checked once)."""
        with self._lock:
            if self._available is None:
                self._available = self._probe()
            return self._available

    def _probe(self) -> bool:
        if self._backend is None:
            return False
        try:
            self._backend.set_password(SERVICE, _PROBE_USER, "ok")
            ok = self._backend.get_password(SERVICE, _PROBE_USER) == "ok"
            self._backend.delete_password(SERVICE, _PROBE_USER)
            return ok
        except Exception:
            return False

    def put(self, phone: str, api_hash: str) -> bool:
        """Store the hash; False if the credential store cannot be used."""
        if not self.available() or self._backend is None:
            return False
        try:
            self._backend.set_password(SERVICE, phone, api_hash)
            return self._backend.get_password(SERVICE, phone) == api_hash
        except Exception:
            return False

    def get(self, phone: str) -> str | None:
        if not self.available() or self._backend is None:
            return None
        try:
            return self._backend.get_password(SERVICE, phone)
        except Exception:
            return None

    def delete(self, phone: str) -> None:
        if not self.available() or self._backend is None:
            return
        try:
            self._backend.delete_password(SERVICE, phone)
        except Exception:
            pass  # nothing stored for this phone


def mask(secret: str | None) -> str:
    """Show only the last four characters of a secret."""
    if not secret:
        return ""
    return "•" * 8 + secret[-4:] if len(secret) > 4 else "•" * len(secret)


def describe(store: SecretStore) -> dict[str, Any]:
    return {
        "secure_store": store.available(),
        "message": (
            "API hashes are kept in the system credential store."
            if store.available()
            else "No system credential store available: API hashes are kept in "
            "FROG's credentials file (AppData). Protect this folder."
        ),
    }
