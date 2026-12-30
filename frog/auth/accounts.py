"""Read the accounts saved in the GUI (for background runs).

The credentials file is the GUI's TinyDB file. Its encryption key has been
part of the source code since FROG v1.0, so the file only obscures its
content; the API hash itself is kept in the system credential store since
Baustein 2 (see :mod:`frog.auth.secrets`). This module only reads.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from frog.auth.secrets import SecretStore

# FROG v1.0 file key (kept for compatibility, not a secret).
CREDENTIALS_FILE_KEY = "sDFDf18f1ef16s1df1gh1zj819156r1844daf151SF41dfsFD"


@dataclass(frozen=True)
class Account:
    phone: str
    api_id: int
    api_hash: str
    flood_wait_until: datetime | None

    def session_path(self, auth_dir: str) -> str:
        return os.path.join(auth_dir, self.phone + ".session")


def _documents(path: str) -> list[dict[str, Any]]:
    from tinydb import TinyDB
    from tinydb_encrypted_jsonstorage import EncryptedJSONStorage

    if not os.path.exists(path):
        return []
    database = TinyDB(
        path=path, storage=EncryptedJSONStorage, encryption_key=CREDENTIALS_FILE_KEY
    )
    try:
        return [dict(doc) for doc in database.table("credentials").all()]
    finally:
        database.close()


def load_accounts(path: str, secrets: SecretStore) -> list[Account]:
    accounts: list[Account] = []
    for doc in _documents(path):
        api_hash = (
            secrets.get(doc["phone"]) or ""
            if doc.get("api_hash_store") == "keyring"
            else doc.get("api_hash", "")
        )
        try:
            api_id = int(doc.get("api_id", ""))
        except ValueError:
            continue
        if not api_hash:
            continue
        flood = doc.get("flood_wait") or ""
        accounts.append(
            Account(
                phone=str(doc["phone"]),
                api_id=api_id,
                api_hash=str(api_hash),
                flood_wait_until=datetime.fromisoformat(flood) if flood else None,
            )
        )
    return accounts
