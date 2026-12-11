"""Channel registry, channel references and the name-ID map."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from frog.collection.timeutil import to_utc_iso
from frog.storage.database import Database


@dataclass(frozen=True)
class ChannelRecord:
    channel_id: int
    username: str | None
    title: str | None
    accessible: bool
    first_seen_at: str
    last_access_at: str | None
    last_scraped_at: str | None
    last_msg_id: int
    legacy_last_access: str | None
    refs: tuple[str, ...]


def ensure_channel(db: Database, channel_id: int, seen_at: datetime) -> None:
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO channels (channel_id, first_seen_at) VALUES (?, ?)",
            (channel_id, to_utc_iso(seen_at)),
        )


def get_channel(db: Database, channel_id: int) -> ChannelRecord | None:
    conn = db.connection()
    row = conn.execute(
        "SELECT * FROM channels WHERE channel_id = ?", (channel_id,)
    ).fetchone()
    if row is None:
        return None
    refs = tuple(
        ref_row["channel_ref"]
        for ref_row in conn.execute(
            "SELECT channel_ref FROM channel_refs WHERE channel_id = ? "
            "ORDER BY first_seen_at, channel_ref",
            (channel_id,),
        )
    )
    return _record(row, refs)


def _record(row: sqlite3.Row, refs: tuple[str, ...]) -> ChannelRecord:
    return ChannelRecord(
        channel_id=int(row["channel_id"]),
        username=row["username"],
        title=row["title"],
        accessible=bool(row["accessible"]),
        first_seen_at=row["first_seen_at"],
        last_access_at=row["last_access_at"],
        last_scraped_at=row["last_scraped_at"],
        last_msg_id=int(row["last_msg_id"]),
        legacy_last_access=row["legacy_last_access"],
        refs=refs,
    )


def channel_exists(db: Database, channel_id: int) -> bool:
    row = (
        db.connection()
        .execute("SELECT 1 FROM channels WHERE channel_id = ?", (channel_id,))
        .fetchone()
    )
    return row is not None


def update_profile(
    db: Database, channel_id: int, *, username: str | None, title: str | None
) -> None:
    with db.transaction() as conn:
        conn.execute(
            "UPDATE channels SET username = COALESCE(?, username), "
            "title = COALESCE(?, title) WHERE channel_id = ?",
            (username, title, channel_id),
        )


def set_accessible(
    db: Database,
    channel_id: int,
    accessible: bool,
    at: datetime,
    *,
    reason: str | None = None,
    run_id: str | None = None,
    detail: str | None = None,
) -> bool:
    """Set accessibility; a change is logged in ``channel_events``. Returns True on change."""
    stamp = to_utc_iso(at)
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT accessible FROM channels WHERE channel_id = ?", (channel_id,)
        ).fetchone()
        if row is None:
            return False
        conn.execute(
            "UPDATE channels SET accessible = ?, last_access_at = ? WHERE channel_id = ?",
            (int(accessible), stamp, channel_id),
        )
        if bool(row["accessible"]) == accessible:
            return False
        conn.execute(
            "INSERT INTO channel_events (channel_id, event_type, reason, observed_at, "
            "run_id, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
            (
                channel_id,
                "accessible" if accessible else "inaccessible",
                reason,
                stamp,
                run_id,
                detail,
            ),
        )
        return True


def add_ref(db: Database, channel_id: int, channel_ref: str, seen_at: datetime) -> None:
    with db.transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO channel_refs (channel_id, channel_ref, first_seen_at) "
            "VALUES (?, ?, ?)",
            (channel_id, channel_ref, to_utc_iso(seen_at)),
        )


def get_watermark(db: Database, channel_id: int) -> int:
    row = (
        db.connection()
        .execute("SELECT last_msg_id FROM channels WHERE channel_id = ?", (channel_id,))
        .fetchone()
    )
    return 0 if row is None else int(row["last_msg_id"])


def set_watermark(db: Database, channel_id: int, last_msg_id: int) -> None:
    with db.transaction() as conn:
        conn.execute(
            "UPDATE channels SET last_msg_id = ? WHERE channel_id = ?",
            (last_msg_id, channel_id),
        )


def mark_scraped(
    db: Database, channel_id: int, at: datetime, *, run_id: str | None = None
) -> None:
    stamp = to_utc_iso(at)
    with db.transaction() as conn:
        set_accessible(db, channel_id, True, at, reason="collected", run_id=run_id)
        conn.execute(
            "UPDATE channels SET last_scraped_at = ? WHERE channel_id = ?",
            (stamp, channel_id),
        )


def delete_messages(db: Database, channel_id: int) -> bool:
    """Delete all messages (and dependent rows) of a channel; keep the channel."""
    with db.transaction() as conn:
        if not channel_exists(db, channel_id):
            return False
        conn.execute("DELETE FROM messages WHERE channel_id = ?", (channel_id,))
        conn.execute(
            "UPDATE channels SET last_msg_id = 0 WHERE channel_id = ?", (channel_id,)
        )
        return True


def delete_channel(db: Database, channel_id: int) -> bool:
    with db.transaction() as conn:
        cursor = conn.execute(
            "DELETE FROM channels WHERE channel_id = ?", (channel_id,)
        )
        return cursor.rowcount > 0


# Name-ID map (references typed by users → channel IDs) ------------------------


def get_mapping(db: Database, channel_ref: str) -> int | None:
    row = (
        db.connection()
        .execute(
            "SELECT channel_id FROM name_id_map WHERE channel_ref = ?", (channel_ref,)
        )
        .fetchone()
    )
    return None if row is None else int(row["channel_id"])


def save_mapping(db: Database, channel_ref: str, channel_id: int, at: datetime) -> None:
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO name_id_map (channel_ref, channel_id, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT (channel_ref) DO UPDATE SET channel_id = excluded.channel_id",
            (channel_ref, channel_id, to_utc_iso(at)),
        )


def delete_mappings(db: Database, channel_id: int) -> int:
    with db.transaction() as conn:
        cursor = conn.execute(
            "DELETE FROM name_id_map WHERE channel_id = ?", (channel_id,)
        )
        return cursor.rowcount


def all_mappings(db: Database) -> list[tuple[str, int]]:
    rows = (
        db.connection()
        .execute("SELECT channel_ref, channel_id FROM name_id_map")
        .fetchall()
    )
    mappings = [(str(row["channel_ref"]), int(row["channel_id"])) for row in rows]
    # Python's str.lower() handles non-ASCII references (SQLite's lower() does not).
    mappings.sort(key=lambda item: (item[0].lower(), item[0]))
    return mappings
