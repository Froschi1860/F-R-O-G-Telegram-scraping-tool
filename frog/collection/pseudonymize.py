"""Pseudonymisation of personal identifiers (privacy by design, Art. 25 GDPR).

Concept
-------
* Telegram user IDs are small, enumerable integers. A plain salted hash with a
  known salt can be reversed by brute force over the ID space. FROG therefore
  uses a **keyed hash** (HMAC-SHA256) with a secret 256-bit project key, which
  is the "salt" in the sense of the research data management plan.
* The key is stored **outside** the database in its own file. Sharing the
  database without the key shares pseudonymised data only. Destroying the key
  makes re-identification via FROG impossible (the data stays consistent,
  i.e. the same user keeps the same pseudonym across the dataset).
* The database stores only a fingerprint of the key. Opening a database with
  a different key is refused, so pseudonyms never get mixed.
* Pseudonyms are truncated to 80 bits (20 hex characters). Collisions are
  negligible for any realistic Telegram corpus (birthday bound ~10^12).

What gets pseudonymised: every integer under a ``user_id`` / ``inviter_id``
key and every integer in a ``users`` list (this covers ``PeerUser``, mention
entities, service actions and reaction or replier lists), hidden-sender names
in forward headers, and contact cards shared as media (phone and name are
removed). Channel and group IDs are public entities and are kept.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any

KEY_BYTES = 32
_DIGEST_HEX_CHARS = 20
_PSEUDONYM_RE = re.compile(r"^[una]_[0-9a-f]{%d}$" % _DIGEST_HEX_CHARS)

_USER_ID_KEYS = frozenset({"user_id", "inviter_id"})
_USER_ID_LIST_KEYS = frozenset({"users"})
_CONTACT_KINDS = frozenset({"MessageMediaContact"})
_CONTACT_PII_KEYS = frozenset({"phone_number", "first_name", "last_name", "vcard"})

METHOD_DESCRIPTION = (
    "HMAC-SHA256 keyed hash with a secret 256-bit project key stored outside the "
    "database; pseudonyms truncated to 80 bits"
)


class PseudonymizationKeyError(RuntimeError):
    """The key file is invalid or does not match the database."""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_pseudonym(value: object) -> bool:
    """True if ``value`` already is a FROG pseudonym."""
    return isinstance(value, str) and _PSEUDONYM_RE.match(value) is not None


class Pseudonymizer:
    """Deterministic, keyed pseudonymisation of user identifiers."""

    __slots__ = ("_key",)

    def __init__(self, key: bytes) -> None:
        if len(key) < KEY_BYTES:
            raise PseudonymizationKeyError(
                f"pseudonymisation key must have at least {KEY_BYTES} bytes"
            )
        self._key = bytes(key)

    def __repr__(self) -> str:
        return f"Pseudonymizer(fingerprint={self.fingerprint!r})"

    @classmethod
    def load_or_create(cls, path: str | os.PathLike[str]) -> Pseudonymizer:
        """Load the hex-encoded key from ``path``; create it (mode 0600) if missing."""
        key_path = Path(path)
        if key_path.exists():
            try:
                key = bytes.fromhex(key_path.read_text(encoding="ascii").strip())
            except ValueError as exc:
                raise PseudonymizationKeyError(
                    f"key file {key_path} is not valid hex"
                ) from exc
            return cls(key)
        key = secrets.token_bytes(KEY_BYTES)
        key_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(key.hex())
        return cls(key)

    def _digest(self, namespace: str, value: str) -> str:
        message = f"{namespace}:{value}".encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()[
            :_DIGEST_HEX_CHARS
        ]

    @property
    def fingerprint(self) -> str:
        """Public fingerprint of the key (does not reveal the key)."""
        return self._digest("frog-fingerprint-v1", "key")

    def user(self, user_id: int) -> str:
        """Pseudonym for a Telegram user ID."""
        return "u_" + self._digest("user", str(int(user_id)))

    def name(self, display_name: str) -> str:
        """Pseudonym for a free-text display name (hidden forward senders)."""
        normalised = " ".join(display_name.split()).casefold()
        return "n_" + self._digest("name", normalised)

    def account(self, phone: str) -> str:
        """Pseudonym for a collecting account (phone number) in provenance logs."""
        digits = "".join(ch for ch in phone if ch.isdigit())
        return "a_" + self._digest("account", digits)

    def scrub(self, value: Any) -> Any:
        """Return a deep copy of a JSON-like structure with personal IDs replaced.

        Idempotent: values that already are pseudonyms are left unchanged.
        """
        if isinstance(value, Mapping):
            kind = value.get("_", value.get("type"))
            out: dict[str, Any] = {}
            for key, item in value.items():
                if key in _USER_ID_KEYS and _is_int(item):
                    out[key] = self.user(item)
                elif (
                    key in _USER_ID_LIST_KEYS
                    and isinstance(item, list)
                    and item
                    and all(_is_int(entry) for entry in item)
                ):
                    out[key] = [self.user(entry) for entry in item]
                elif kind in _CONTACT_KINDS and key in _CONTACT_PII_KEYS:
                    out[key] = None
                else:
                    out[key] = self.scrub(item)
            if kind == "MessageFwdHeader":
                self._scrub_hidden_name(out, "from_name", "from_id")
                self._scrub_hidden_name(out, "saved_from_name", "saved_from_id")
            return out
        if isinstance(value, list):
            return [self.scrub(item) for item in value]
        return value

    def _scrub_hidden_name(
        self, header: dict[str, Any], name_key: str, id_key: str
    ) -> None:
        name = header.get(name_key)
        if isinstance(name, str) and name and header.get(id_key) is None:
            if not is_pseudonym(name):
                header[name_key] = self.name(name)
