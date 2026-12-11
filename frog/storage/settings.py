"""Project-level settings stored in the database."""

from __future__ import annotations

from frog.collection.pseudonymize import (
    METHOD_DESCRIPTION,
    PseudonymizationKeyError,
    Pseudonymizer,
)
from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database

FINGERPRINT_KEY = "pseudonymization_fingerprint"
METHOD_KEY = "pseudonymization_method"


def get_setting(db: Database, key: str) -> str | None:
    row = (
        db.connection()
        .execute("SELECT value FROM settings WHERE key = ?", (key,))
        .fetchone()
    )
    return None if row is None else str(row["value"])


def set_setting(db: Database, key: str, value: str) -> None:
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, value, to_utc_iso(utc_now())),
        )


def ensure_pseudonymization(db: Database, pseudonymizer: Pseudonymizer) -> None:
    """Bind the database to one pseudonymisation key (first use) or verify it."""
    with db.transaction():
        stored = get_setting(db, FINGERPRINT_KEY)
        if stored is None:
            set_setting(db, FINGERPRINT_KEY, pseudonymizer.fingerprint)
            set_setting(db, METHOD_KEY, METHOD_DESCRIPTION)
            return
    if stored != pseudonymizer.fingerprint:
        raise PseudonymizationKeyError(
            "the pseudonymisation key does not match this database "
            f"(database expects fingerprint {stored}, key has "
            f"{pseudonymizer.fingerprint}); restore the original key file"
        )
