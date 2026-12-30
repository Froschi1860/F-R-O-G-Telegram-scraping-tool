"""Ingest of message observations: versions, engagement snapshots and events.

Operationalisations (see ``docs/baustein-1.md``):

* **Observation**: every time a message is retrieved, one engagement snapshot
  is stored with ``scraped_at`` and the message's age at that moment.
* **Edit**: the content fingerprint changed, or Telegram reports a new
  ``edit_date``. Each edit creates a new row in ``message_versions`` plus an
  ``edited`` event.
* **Deletion**: a previously stored message is no longer returned when its ID
  is requested explicitly while the channel itself is accessible. Recorded as
  ``deleted`` with the interval ``(previous_seen_at, observed_at]``. If the
  message carried a self-destruct timer (``ttl_period``) that has run out, the
  disappearance is recorded as ``expired`` instead.
* **Moderation change**: ``restriction_reason``, ``factcheck`` or
  ``noforwards`` changed (platform intervention, not an author edit).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from datetime import datetime, timedelta

from frog.collection.normalize import NormalizedMessage, canonical_json
from frog.collection.timeutil import parse_iso, to_utc_iso
from frog.storage.database import Database

TIMING_EXACT = "exact"
TIMING_LEGACY = "legacy_upper_bound"

SOURCE_INITIAL = "initial"
SOURCE_REFETCH = "refetch"
SOURCE_RECHECK = "recheck"
SOURCE_LEGACY = "legacy_import"

# Re-check thresholds in hours after publication: 1 h, 6 h, 1 day, 7 days, 30 days.
DEFAULT_RECHECK_HOURS: tuple[float, ...] = (1, 6, 24, 168, 720)


@dataclass
class IngestStats:
    new: int = 0
    refetched: int = 0
    rechecked: int = 0
    edited: int = 0
    reappeared: int = 0
    moderation_changes: int = 0
    deleted: int = 0
    expired: int = 0
    media_downloaded: int = 0
    profiles_new: int = 0
    profiles_changed: int = 0
    # Baustein 2: comments of linked discussion groups, channel snapshots.
    comments_new: int = 0
    comment_threads: int = 0
    comments_rechecked: int = 0
    comments_deleted: int = 0
    channel_snapshot: int = 0

    def merge(self, other: IngestStats) -> None:
        for field in fields(self):
            setattr(
                self, field.name, getattr(self, field.name) + getattr(other, field.name)
            )


_CONTENT_COLUMNS = (
    "message_kind",
    "content_hash",
    "edit_date_utc",
    "text",
    "media_type",
    "grouped_id",
    "post_author",
    "sender_type",
    "sender_peer_id",
    "via_bot_id",
    "reply_to_msg_id",
    "reply_to_top_id",
    "reply_to_peer_type",
    "reply_to_peer_id",
    "service_action",
)


def _content_values(message: NormalizedMessage) -> tuple[object, ...]:
    return tuple(getattr(message, column) for column in _CONTENT_COLUMNS)


def _age_seconds(message: NormalizedMessage, observed_at: datetime) -> int:
    return max(0, int((observed_at - message.date).total_seconds()))


def _insert_version(
    conn: sqlite3.Connection,
    channel_id: int,
    message: NormalizedMessage,
    version: int,
    observed: str,
    run_id: str | None,
) -> None:
    conn.execute(
        "INSERT INTO message_versions (channel_id, message_id, version, observed_at, run_id, "
        "edit_date_utc, content_hash, text, raw_format, raw_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            channel_id,
            message.message_id,
            version,
            observed,
            run_id,
            message.edit_date_utc,
            message.content_hash,
            message.text,
            message.raw_format,
            message.raw_json,
        ),
    )


def _replace_structures(
    conn: sqlite3.Connection, channel_id: int, message: NormalizedMessage
) -> None:
    key = (channel_id, message.message_id)
    for table in (
        "message_forwards",
        "message_urls",
        "message_mentions",
        "message_hashtags",
    ):
        conn.execute(
            f"DELETE FROM {table} WHERE channel_id = ? AND message_id = ?", key
        )
    forward = message.forward
    if forward is not None:
        conn.execute(
            "INSERT INTO message_forwards (channel_id, message_id, from_peer_type, from_peer_id, "
            "from_name, orig_post_id, orig_date_utc, post_author, saved_from_peer_type, "
            "saved_from_peer_id, saved_from_msg_id, imported, psa_type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                *key,
                forward.from_peer_type,
                forward.from_peer_id,
                forward.from_name,
                forward.orig_post_id,
                forward.orig_date_utc,
                forward.post_author,
                forward.saved_from_peer_type,
                forward.saved_from_peer_id,
                forward.saved_from_msg_id,
                int(forward.imported),
                forward.psa_type,
            ),
        )
    conn.executemany(
        "INSERT INTO message_urls (channel_id, message_id, position, source, url, domain, "
        "tg_username, tg_post_id, tg_channel_id, tg_invite) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                *key,
                url.position,
                url.source,
                url.url,
                url.domain,
                url.tg_username,
                url.tg_post_id,
                url.tg_channel_id,
                int(url.tg_invite),
            )
            for url in message.urls
        ],
    )
    conn.executemany(
        "INSERT INTO message_mentions (channel_id, message_id, position, kind, username, "
        "user_id) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (*key, mention.position, mention.kind, mention.username, mention.user_id)
            for mention in message.mentions
        ],
    )
    conn.executemany(
        "INSERT INTO message_hashtags (channel_id, message_id, position, kind, tag) "
        "VALUES (?, ?, ?, ?, ?)",
        [(*key, tag.position, tag.kind, tag.tag) for tag in message.hashtags],
    )
    _upsert_media(conn, channel_id, message)


def _upsert_media(
    conn: sqlite3.Connection, channel_id: int, message: NormalizedMessage
) -> None:
    """Store media metadata; keep download results while the file stays the same."""
    key = (channel_id, message.message_id)
    media = message.media
    if media is None:
        conn.execute(
            "DELETE FROM message_media WHERE channel_id = ? AND message_id = ?", key
        )
        return
    conn.execute(
        "INSERT INTO message_media (channel_id, message_id, category, tg_file_kind, "
        "tg_file_id, mime_type, size_bytes, duration_s, width, height, file_name) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (channel_id, message_id) DO UPDATE SET "
        "category = excluded.category, mime_type = excluded.mime_type, "
        "size_bytes = excluded.size_bytes, duration_s = excluded.duration_s, "
        "width = excluded.width, height = excluded.height, file_name = excluded.file_name, "
        "download_status = CASE WHEN message_media.tg_file_id = excluded.tg_file_id "
        "  AND message_media.tg_file_kind = excluded.tg_file_kind "
        "  THEN message_media.download_status ELSE 'not_requested' END, "
        "sha256 = CASE WHEN message_media.tg_file_id = excluded.tg_file_id "
        "  THEN message_media.sha256 END, "
        "local_path = CASE WHEN message_media.tg_file_id = excluded.tg_file_id "
        "  THEN message_media.local_path END, "
        "downloaded_at = CASE WHEN message_media.tg_file_id = excluded.tg_file_id "
        "  THEN message_media.downloaded_at END, "
        "tg_file_kind = excluded.tg_file_kind, tg_file_id = excluded.tg_file_id",
        (
            *key,
            media.category,
            media.tg_file_kind,
            media.tg_file_id,
            media.mime_type,
            media.size_bytes,
            media.duration_s,
            media.width,
            media.height,
            media.file_name,
        ),
    )


def _insert_event(
    conn: sqlite3.Connection,
    channel_id: int,
    message_id: int,
    event_type: str,
    observed: str,
    run_id: str | None,
    *,
    previous_seen_at: str | None = None,
    detail: dict[str, object] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO message_events (channel_id, message_id, event_type, observed_at, "
        "previous_seen_at, run_id, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            channel_id,
            message_id,
            event_type,
            observed,
            previous_seen_at,
            run_id,
            canonical_json(detail) if detail is not None else None,
        ),
    )


def _insert_snapshot(
    conn: sqlite3.Connection,
    channel_id: int,
    message: NormalizedMessage,
    *,
    run_id: str | None,
    observed_at: datetime,
    source: str,
    timing_quality: str,
) -> None:
    engagement = message.engagement
    conn.execute(
        "INSERT OR IGNORE INTO engagement_snapshots (channel_id, message_id, run_id, scraped_at, "
        "age_seconds, timing_quality, source, views, forwards, replies, reactions_total, "
        "reactions_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            channel_id,
            message.message_id,
            run_id,
            to_utc_iso(observed_at),
            _age_seconds(message, observed_at),
            timing_quality,
            source,
            engagement.views,
            engagement.forwards,
            engagement.replies,
            engagement.reactions_total,
            engagement.reactions_json(),
        ),
    )


def record_observations(
    db: Database,
    channel_id: int,
    messages: Iterable[NormalizedMessage],
    *,
    run_id: str | None,
    observed_at: datetime,
    recheck: bool = False,
    legacy: bool = False,
) -> IngestStats:
    """Store one batch of retrieved messages of a channel atomically.

    The channel row must exist (:func:`frog.storage.channels.ensure_channel`).
    """
    stats = IngestStats()
    observed = to_utc_iso(observed_at)
    timing_quality = TIMING_LEGACY if legacy else TIMING_EXACT
    with db.transaction() as conn:
        for message in messages:
            row = conn.execute(
                "SELECT current_version, content_hash, edit_date_utc, moderation_json, "
                "deleted_detected_at, last_seen_at FROM messages "
                "WHERE channel_id = ? AND message_id = ?",
                (channel_id, message.message_id),
            ).fetchone()
            if row is None:
                source = SOURCE_LEGACY if legacy else SOURCE_INITIAL
                columns = ", ".join(_CONTENT_COLUMNS)
                placeholders = ", ".join("?" for _ in _CONTENT_COLUMNS)
                conn.execute(
                    f"INSERT INTO messages (channel_id, message_id, date_utc, first_seen_at, "
                    f"first_seen_run_id, last_seen_at, current_version, replies_channel_id, "
                    f"moderation_json, ttl_period, {columns}) "
                    f"VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, {placeholders})",
                    (
                        channel_id,
                        message.message_id,
                        message.date_utc,
                        observed,
                        run_id,
                        observed,
                        message.replies_channel_id,
                        message.moderation_json,
                        message.ttl_period,
                        *_content_values(message),
                    ),
                )
                _insert_version(conn, channel_id, message, 1, observed, run_id)
                _replace_structures(conn, channel_id, message)
                stats.new += 1
            else:
                source = SOURCE_RECHECK if recheck else SOURCE_REFETCH
                if legacy:
                    source = SOURCE_LEGACY
                if recheck:
                    stats.rechecked += 1
                else:
                    stats.refetched += 1
                _update_existing(
                    conn, channel_id, message, row, observed, run_id, stats
                )
            _insert_snapshot(
                conn,
                channel_id,
                message,
                run_id=run_id,
                observed_at=observed_at,
                source=source,
                timing_quality=timing_quality,
            )
    return stats


def _update_existing(
    conn: sqlite3.Connection,
    channel_id: int,
    message: NormalizedMessage,
    row: sqlite3.Row,
    observed: str,
    run_id: str | None,
    stats: IngestStats,
) -> None:
    key = (channel_id, message.message_id)
    if row["deleted_detected_at"] is not None:
        conn.execute(
            "UPDATE messages SET deleted_detected_at = NULL, deleted_run_id = NULL, "
            "disappearance_cause = NULL "
            "WHERE channel_id = ? AND message_id = ?",
            key,
        )
        _insert_event(
            conn,
            *key,
            "reappeared",
            observed,
            run_id,
            previous_seen_at=row["last_seen_at"],
            detail={"deleted_detected_at": row["deleted_detected_at"]},
        )
        stats.reappeared += 1

    edit_date_changed = (
        message.edit_date_utc is not None
        and message.edit_date_utc != row["edit_date_utc"]
    )
    if message.content_hash != row["content_hash"] or edit_date_changed:
        version = int(row["current_version"]) + 1
        _insert_version(conn, channel_id, message, version, observed, run_id)
        assignments = ", ".join(f"{column} = ?" for column in _CONTENT_COLUMNS)
        conn.execute(
            f"UPDATE messages SET {assignments}, current_version = ? "
            "WHERE channel_id = ? AND message_id = ?",
            (*_content_values(message), version, *key),
        )
        _replace_structures(conn, channel_id, message)
        _insert_event(
            conn,
            *key,
            "edited",
            observed,
            run_id,
            previous_seen_at=row["last_seen_at"],
            detail={
                "from_version": int(row["current_version"]),
                "to_version": version,
                "previous_edit_date_utc": row["edit_date_utc"],
                "edit_date_utc": message.edit_date_utc,
                "content_changed": message.content_hash != row["content_hash"],
            },
        )
        stats.edited += 1

    if message.moderation_json != row["moderation_json"]:
        conn.execute(
            "UPDATE messages SET moderation_json = ? WHERE channel_id = ? AND message_id = ?",
            (message.moderation_json, *key),
        )
        _insert_event(
            conn,
            *key,
            "moderation_changed",
            observed,
            run_id,
            previous_seen_at=row["last_seen_at"],
            detail={
                "previous": row["moderation_json"],
                "current": message.moderation_json,
            },
        )
        stats.moderation_changes += 1

    conn.execute(
        "UPDATE messages SET last_seen_at = MAX(last_seen_at, ?), replies_channel_id = "
        "COALESCE(?, replies_channel_id), ttl_period = COALESCE(?, ttl_period) "
        "WHERE channel_id = ? AND message_id = ?",
        (observed, message.replies_channel_id, message.ttl_period, *key),
    )


def _ttl_period(
    conn: sqlite3.Connection, channel_id: int, message_id: int
) -> int | None:
    """Self-destruct timer of the current version (column, else raw JSON)."""
    row = conn.execute(
        "SELECT m.ttl_period, v.raw_json FROM messages AS m JOIN message_versions AS v "
        "ON v.channel_id = m.channel_id AND v.message_id = m.message_id "
        "AND v.version = m.current_version WHERE m.channel_id = ? AND m.message_id = ?",
        (channel_id, message_id),
    ).fetchone()
    if row is None:
        return None
    if row["ttl_period"] is not None:
        return int(row["ttl_period"])
    value = json.loads(row["raw_json"]).get("ttl_period")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def record_missing(
    db: Database,
    channel_id: int,
    message_ids: Iterable[int],
    *,
    run_id: str | None,
    observed_at: datetime,
) -> IngestStats:
    """Mark stored messages that were requested by ID but not returned.

    Messages whose self-destruct timer has run out count as ``expired``,
    all others as ``deleted``.
    """
    observed = to_utc_iso(observed_at)
    stats = IngestStats()
    with db.transaction() as conn:
        for message_id in message_ids:
            row = conn.execute(
                "SELECT last_seen_at, date_utc FROM messages WHERE channel_id = ? "
                "AND message_id = ? AND deleted_detected_at IS NULL",
                (channel_id, message_id),
            ).fetchone()
            if row is None:
                continue
            ttl = _ttl_period(conn, channel_id, message_id)
            expired = ttl is not None and (
                parse_iso(row["date_utc"]) + timedelta(seconds=ttl) <= observed_at
            )
            conn.execute(
                "UPDATE messages SET deleted_detected_at = ?, deleted_run_id = ?, "
                "disappearance_cause = ?, ttl_period = COALESCE(ttl_period, ?) "
                "WHERE channel_id = ? AND message_id = ?",
                (
                    observed,
                    run_id,
                    "ttl_expired" if expired else "deleted",
                    ttl,
                    channel_id,
                    message_id,
                ),
            )
            _insert_event(
                conn,
                channel_id,
                message_id,
                "expired" if expired else "deleted",
                observed,
                run_id,
                previous_seen_at=row["last_seen_at"],
                detail={"ttl_period": ttl} if ttl is not None else None,
            )
            if expired:
                stats.expired += 1
            else:
                stats.deleted += 1
    return stats


def due_rechecks(
    db: Database,
    channel_id: int,
    *,
    now: datetime,
    schedule_hours: Sequence[float] = DEFAULT_RECHECK_HOURS,
    limit: int | None = None,
) -> list[int]:
    """IDs of messages that passed a re-check threshold without a snapshot after it.

    A message is due for threshold *h* if it is at least *h* hours old and no
    stored snapshot was taken at an age of *h* hours or more. Most recent
    messages first, so short thresholds are not starved by a backlog.
    """
    hours = sorted({float(hour) for hour in schedule_hours if float(hour) > 0})
    if not hours:
        return []
    # Cut-offs are computed in Python so they share the exact storage format.
    cutoffs = [
        (int(hour * 3600), to_utc_iso(now - timedelta(hours=hour))) for hour in hours
    ]
    schedule = " UNION ALL ".join("SELECT ? AS threshold, ? AS cutoff" for _ in cutoffs)
    sql = (
        f"WITH schedule AS ({schedule}) "
        "SELECT m.message_id FROM messages AS m "
        "WHERE m.channel_id = ? AND m.deleted_detected_at IS NULL AND m.date_utc <= ? "
        "AND EXISTS ("
        "  SELECT 1 FROM schedule AS s "
        "  WHERE m.date_utc <= s.cutoff "
        "  AND NOT EXISTS ("
        "    SELECT 1 FROM engagement_snapshots AS e "
        "    WHERE e.channel_id = m.channel_id AND e.message_id = m.message_id "
        "    AND e.age_seconds >= s.threshold)"
        ") ORDER BY m.date_utc DESC, m.message_id DESC"
    )
    params: list[object] = [value for pair in cutoffs for value in pair]
    params += [channel_id, cutoffs[0][1]]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [int(row[0]) for row in db.connection().execute(sql, params)]


def known_message_ids(db: Database, channel_id: int) -> list[int]:
    rows = db.connection().execute(
        "SELECT message_id FROM messages WHERE channel_id = ? ORDER BY message_id",
        (channel_id,),
    )
    return [int(row[0]) for row in rows]
