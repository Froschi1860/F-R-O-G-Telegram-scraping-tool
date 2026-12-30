"""Download bookkeeping for message media (files themselves live outside the DB)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from frog.collection.timeutil import to_utc_iso
from frog.storage.database import Database


@dataclass(frozen=True)
class PendingMedia:
    category: str
    tg_file_kind: str
    tg_file_id: int
    mime_type: str | None
    size_bytes: int | None


def pending_media(
    db: Database, channel_id: int, message_id: int
) -> PendingMedia | None:
    """Media of a message that has not been handled yet (no download decision)."""
    row = (
        db.connection()
        .execute(
            "SELECT category, tg_file_kind, tg_file_id, mime_type, size_bytes FROM message_media "
            "WHERE channel_id = ? AND message_id = ? AND download_status = 'not_requested'",
            (channel_id, message_id),
        )
        .fetchone()
    )
    if row is None:
        return None
    return PendingMedia(
        str(row["category"]),
        str(row["tg_file_kind"]),
        int(row["tg_file_id"]),
        row["mime_type"],
        row["size_bytes"],
    )


def find_downloaded(
    db: Database, tg_file_kind: str, tg_file_id: int
) -> tuple[str, str] | None:
    """``(sha256, local_path)`` if the same Telegram file was already stored."""
    row = (
        db.connection()
        .execute(
            "SELECT sha256, local_path FROM message_media WHERE tg_file_kind = ? AND tg_file_id = ? "
            "AND download_status = 'downloaded' LIMIT 1",
            (tg_file_kind, tg_file_id),
        )
        .fetchone()
    )
    return None if row is None else (str(row["sha256"]), str(row["local_path"]))


def set_media_status(
    db: Database,
    channel_id: int,
    message_id: int,
    status: str,
    *,
    at: datetime | None = None,
    sha256: str | None = None,
    local_path: str | None = None,
    error: str | None = None,
) -> None:
    with db.transaction() as conn:
        conn.execute(
            "UPDATE message_media SET download_status = ?, sha256 = ?, local_path = ?, "
            "downloaded_at = ?, error = ? WHERE channel_id = ? AND message_id = ?",
            (
                status,
                sha256,
                local_path,
                to_utc_iso(at) if at is not None and status == "downloaded" else None,
                error,
                channel_id,
                message_id,
            ),
        )
