"""Retention and erasure: storage limitation and data subject requests.

Nothing here runs automatically. Every action is chosen by the researcher,
can be previewed (counts only, nothing changed) and is logged in
``data_management_log`` (accountability, Art. 5(2) GDPR). After an action the
database file is rewritten (``VACUUM`` with ``secure_delete``), so erased
content does not survive in free pages of the file or in the WAL journal.

Actions
-------
``erase_deleted_content``
    Messages (and comments) that disappeared from Telegram and were detected
    at least N days ago: text, all versions' text and raw JSON, links,
    mentions, hashtags and downloaded media files are erased. Kept: that the
    message existed, its timestamps, engagement figures and the deletion event,
    so deletion analyses remain possible.
``strip_raw_json``
    Raw Telegram JSON of message versions, profile versions and channel
    snapshots observed at least N days ago is replaced by an erasure marker.
    All structured columns stay.
``minimise_user_profiles``
    Names, usernames, phone numbers and photo IDs of user profiles last seen
    at least N days ago are removed (bots keep their public names); IDs and
    account flags stay.
``delete_media_files``
    Downloaded media files older than N days are deleted from disk; metadata
    and the SHA-256 hash stay.
``erase_user``
    Everything stored about one Telegram user (data subject request): text of
    their messages and comments, sender ID, profile and all versions, mentions,
    forward and reply references, their media files, and raw JSON of any
    message that contains the ID.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import frog
from frog.collection.pseudonymize import Pseudonymizer
from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database

ERASED_RAW_JSON = '{"_frog_erased":true}'
ACTIONS = (
    "erase_deleted_content",
    "strip_raw_json",
    "minimise_user_profiles",
    "delete_media_files",
    "erase_user",
)


class RetentionError(ValueError):
    """Invalid retention parameters."""


@dataclass(frozen=True)
class RetentionAction:
    kind: str
    older_than_days: int = 0
    user_id: int | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ACTIONS:
            raise RetentionError(f"unknown action {self.kind!r}")
        if self.older_than_days < 0:
            raise RetentionError("older_than_days must not be negative")
        if (self.kind == "erase_user") != (self.user_id is not None):
            raise RetentionError("erase_user needs exactly one user ID")


@dataclass
class RetentionResult:
    action: RetentionAction
    applied: bool
    counts: dict[str, int] = field(default_factory=dict)
    files_deleted: int = 0
    bytes_freed: int = 0
    log_id: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.kind,
            "older_than_days": self.action.older_than_days,
            "applied": self.applied,
            "counts": self.counts,
            "files_deleted": self.files_deleted,
            "bytes_freed": self.bytes_freed,
            "log_id": self.log_id,
        }


# One step: label, SQL that counts the affected rows, SQL that changes them.
Step = tuple[str, str, str]


def _steps(action: RetentionAction) -> list[Step]:
    marker = ERASED_RAW_JSON
    if action.kind == "erase_deleted_content":
        target = (
            "SELECT channel_id, message_id FROM messages WHERE "
            "deleted_detected_at IS NOT NULL AND deleted_detected_at <= :cutoff "
            "AND content_erased_at IS NULL"
        )
        keyed = f"(channel_id, message_id) IN ({target})"
        return [
            (
                "message_versions",
                f"SELECT COUNT(*) FROM message_versions WHERE {keyed}",
                f"UPDATE message_versions SET text = NULL, raw_json = '{marker}' "
                f"WHERE {keyed}",
            ),
            (
                "message_urls",
                f"SELECT COUNT(*) FROM message_urls WHERE {keyed}",
                f"DELETE FROM message_urls WHERE {keyed}",
            ),
            (
                "message_mentions",
                f"SELECT COUNT(*) FROM message_mentions WHERE {keyed}",
                f"DELETE FROM message_mentions WHERE {keyed}",
            ),
            (
                "message_hashtags",
                f"SELECT COUNT(*) FROM message_hashtags WHERE {keyed}",
                f"DELETE FROM message_hashtags WHERE {keyed}",
            ),
            (
                "media_file_names",
                f"SELECT COUNT(*) FROM message_media WHERE {keyed} "
                "AND file_name IS NOT NULL",
                f"UPDATE message_media SET file_name = NULL WHERE {keyed}",
            ),
            (
                "messages",
                f"SELECT COUNT(*) FROM ({target})",
                "UPDATE messages SET text = NULL, content_erased_at = :now "
                f"WHERE {keyed}",
            ),
        ]
    if action.kind == "strip_raw_json":
        return [
            (
                "message_versions",
                "SELECT COUNT(*) FROM message_versions WHERE observed_at <= :cutoff "
                f"AND raw_json <> '{marker}'",
                f"UPDATE message_versions SET raw_json = '{marker}' "
                f"WHERE observed_at <= :cutoff AND raw_json <> '{marker}'",
            ),
            (
                "peer_profile_versions",
                "SELECT COUNT(*) FROM peer_profile_versions WHERE observed_at <= :cutoff "
                f"AND raw_json <> '{marker}'",
                f"UPDATE peer_profile_versions SET raw_json = '{marker}' "
                f"WHERE observed_at <= :cutoff AND raw_json <> '{marker}'",
            ),
            (
                "channel_snapshots",
                "SELECT COUNT(*) FROM channel_snapshots WHERE observed_at <= :cutoff "
                f"AND raw_json <> '{marker}'",
                f"UPDATE channel_snapshots SET raw_json = '{marker}' "
                f"WHERE observed_at <= :cutoff AND raw_json <> '{marker}'",
            ),
        ]
    if action.kind == "minimise_user_profiles":
        personal = (
            "username IS NOT NULL OR usernames_json IS NOT NULL OR first_name IS NOT "
            "NULL OR last_name IS NOT NULL OR phone IS NOT NULL OR photo_id IS NOT NULL"
        )
        users = (
            "SELECT peer_id FROM peer_profiles WHERE peer_type = 'user' "
            "AND COALESCE(is_bot, 0) = 0 AND last_seen_at <= :cutoff"
        )
        clear = (
            "username = NULL, usernames_json = NULL, first_name = NULL, "
            "last_name = NULL, phone = NULL, photo_id = NULL"
        )
        return [
            (
                "peer_profile_versions",
                "SELECT COUNT(*) FROM peer_profile_versions WHERE peer_type = 'user' "
                f"AND peer_id IN ({users}) AND ({personal} OR raw_json <> '{marker}')",
                f"UPDATE peer_profile_versions SET {clear}, raw_json = '{marker}' "
                f"WHERE peer_type = 'user' AND peer_id IN ({users})",
            ),
            (
                "peer_profiles",
                f"SELECT COUNT(*) FROM peer_profiles WHERE peer_type = 'user' "
                f"AND peer_id IN ({users}) AND ({personal})",
                f"UPDATE peer_profiles SET {clear} WHERE peer_type = 'user' "
                f"AND peer_id IN ({users})",
            ),
        ]
    if action.kind == "delete_media_files":
        return []  # files only, see _media_targets
    # erase_user
    own = (
        "SELECT channel_id, message_id FROM messages WHERE sender_type = 'user' "
        "AND sender_peer_id = :user"
    )
    keyed = f"(channel_id, message_id) IN ({own})"
    # Raw JSON is stored canonically (no spaces): match the ID only as a whole
    # JSON value, e.g. "user_id":501, or inside a list [501,502].
    like = " OR ".join(
        f"raw_json LIKE '%{before}' || :user || '{after}%'"
        for before in (":", "[", ",")
        for after in (",", "}", "]")
    )
    return [
        (
            "message_versions_of_user",
            f"SELECT COUNT(*) FROM message_versions WHERE {keyed}",
            f"UPDATE message_versions SET text = NULL, raw_json = '{marker}' "
            f"WHERE {keyed}",
        ),
        (
            "raw_json_mentioning_user",
            f"SELECT COUNT(*) FROM message_versions WHERE {like}",
            f"UPDATE message_versions SET raw_json = '{marker}' WHERE {like}",
        ),
        (
            "derived_rows_of_user_messages",
            f"SELECT (SELECT COUNT(*) FROM message_urls WHERE {keyed}) + "
            f"(SELECT COUNT(*) FROM message_mentions WHERE {keyed}) + "
            f"(SELECT COUNT(*) FROM message_hashtags WHERE {keyed})",
            f"DELETE FROM message_urls WHERE {keyed}; "
            f"DELETE FROM message_mentions WHERE {keyed}; "
            f"DELETE FROM message_hashtags WHERE {keyed}",
        ),
        (
            "mentions_of_user",
            "SELECT COUNT(*) FROM message_mentions WHERE user_id = :user",
            "DELETE FROM message_mentions WHERE user_id = :user",
        ),
        (
            "forwards_from_user",
            "SELECT COUNT(*) FROM message_forwards WHERE (from_peer_type = 'user' "
            "AND from_peer_id = :user) OR (saved_from_peer_type = 'user' "
            "AND saved_from_peer_id = :user)",
            "UPDATE message_forwards SET from_peer_id = NULL, from_name = NULL "
            "WHERE from_peer_type = 'user' AND from_peer_id = :user; "
            "UPDATE message_forwards SET saved_from_peer_id = NULL "
            "WHERE saved_from_peer_type = 'user' AND saved_from_peer_id = :user",
        ),
        (
            "replies_to_user",
            "SELECT COUNT(*) FROM messages WHERE reply_to_peer_type = 'user' "
            "AND reply_to_peer_id = :user",
            "UPDATE messages SET reply_to_peer_id = NULL "
            "WHERE reply_to_peer_type = 'user' AND reply_to_peer_id = :user",
        ),
        (
            "peer_profile_versions",
            "SELECT COUNT(*) FROM peer_profile_versions WHERE peer_type = 'user' "
            "AND peer_id = :user",
            "DELETE FROM peer_profile_versions WHERE peer_type = 'user' "
            "AND peer_id = :user",
        ),
        (
            "peer_profiles",
            "SELECT COUNT(*) FROM peer_profiles WHERE peer_type = 'user' "
            "AND peer_id = :user",
            "DELETE FROM peer_profiles WHERE peer_type = 'user' AND peer_id = :user",
        ),
        (
            "media_file_names",
            f"SELECT COUNT(*) FROM message_media WHERE {keyed} "
            "AND file_name IS NOT NULL",
            f"UPDATE message_media SET file_name = NULL WHERE {keyed}",
        ),
        (
            "messages_of_user",
            f"SELECT COUNT(*) FROM ({own})",
            "UPDATE messages SET text = NULL, sender_peer_id = NULL, "
            "content_erased_at = :now WHERE sender_type = 'user' "
            "AND sender_peer_id = :user",
        ),
    ]


def _media_targets(action: RetentionAction) -> str | None:
    """Rows of message_media whose local file is removed by this action."""
    if action.kind == "erase_deleted_content":
        return (
            "(channel_id, message_id) IN (SELECT channel_id, message_id FROM messages "
            "WHERE deleted_detected_at IS NOT NULL AND deleted_detected_at <= :cutoff "
            "AND content_erased_at IS NULL)"
        )
    if action.kind == "delete_media_files":
        return "downloaded_at <= :cutoff"
    if action.kind == "erase_user":
        return (
            "(channel_id, message_id) IN (SELECT channel_id, message_id FROM messages "
            "WHERE sender_type = 'user' AND sender_peer_id = :user)"
        )
    return None


def _params(action: RetentionAction, now: datetime) -> dict[str, Any]:
    cutoff = now - timedelta(days=action.older_than_days)
    return {
        "cutoff": to_utc_iso(cutoff),
        "now": to_utc_iso(now),
        "user": action.user_id,
    }


def run_retention(
    db: Database,
    action: RetentionAction,
    *,
    apply: bool,
    media_dir: str | Path | None = None,
    pseudonymizer: Pseudonymizer | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> RetentionResult:
    """Preview (``apply=False``) or carry out one retention action."""
    now = clock()
    params = _params(action, now)
    result = RetentionResult(action=action, applied=apply)
    conn = db.connection()
    steps = _steps(action)
    media_where = _media_targets(action)
    for label, count_sql, _ in steps:
        result.counts[label] = int(conn.execute(count_sql, params).fetchone()[0])
    files: list[tuple[int, int, str | None, str | None]] = []
    if media_where is not None:
        files = [
            (int(r[0]), int(r[1]), r[2], r[3])
            for r in conn.execute(
                "SELECT channel_id, message_id, local_path, sha256 FROM message_media "
                f"WHERE download_status = 'downloaded' AND {media_where}",
                params,
            )
        ]
        result.counts["media_files"] = len(files)
    if not apply:
        return result

    conn.execute("PRAGMA secure_delete = ON")  # overwrite freed pages
    with db.transaction() as tx:
        if files:
            for channel_id, message_id, _path, _sha in files:
                tx.execute(
                    "UPDATE message_media SET download_status = 'erased', "
                    "local_path = NULL, error = ? WHERE channel_id = ? "
                    "AND message_id = ?",
                    (
                        f"erased by {action.kind} at {params['now']}",
                        channel_id,
                        message_id,
                    ),
                )
        for _label, _count_sql, change_sql in steps:
            for statement in change_sql.split("; "):
                needed = {k: v for k, v in params.items() if f":{k}" in statement}
                tx.execute(statement, needed)
        affected = {**result.counts}
        log_params: dict[str, Any] = {"older_than_days": action.older_than_days}
        if action.user_id is not None:
            # The log must not re-introduce the erased identifier.
            log_params["user"] = (
                pseudonymizer.user(action.user_id)
                if pseudonymizer is not None
                else "erased user (ID not logged)"
            )
        cursor = tx.execute(
            "INSERT INTO data_management_log (action, parameters_json, performed_at, "
            "affected_json, tool_version, note) VALUES (?, ?, ?, ?, ?, ?)",
            (
                action.kind,
                json.dumps(log_params, sort_keys=True),
                params["now"],
                json.dumps(affected, sort_keys=True),
                frog.__version__,
                action.note,
            ),
        )
        result.log_id = int(cursor.lastrowid or 0)

    # Delete files only after the database no longer points to them, and only
    # if no other message still uses the same file (files are deduplicated).
    if files and media_dir is not None:
        root = Path(media_dir)
        for _channel, _message, local_path, sha in files:
            if not local_path:
                continue
            still_used = conn.execute(
                "SELECT 1 FROM message_media WHERE sha256 = ? "
                "AND download_status = 'downloaded' LIMIT 1",
                (sha,),
            ).fetchone()
            target = root / local_path
            if still_used is None and target.is_file():
                result.bytes_freed += target.stat().st_size
                target.unlink()
                result.files_deleted += 1
    compact(db)
    return result


def compact(db: Database) -> None:
    """Rewrite the database file so erased content is physically gone."""
    conn = db.connection()
    conn.execute("PRAGMA secure_delete = ON")
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def management_log(db: Database) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in db.connection().execute(
            "SELECT * FROM data_management_log ORDER BY action_id DESC"
        )
    ]


def resolve_user(db: Database, reference: str) -> int | None:
    """User ID from a numeric ID or a @username seen in stored profiles."""
    text = reference.strip()
    if text.lstrip("-").isdigit():
        return int(text)
    name = text.lstrip("@").lower()
    row = (
        db.connection()
        .execute(
            "SELECT peer_id FROM peer_profiles WHERE peer_type = 'user' "
            "AND lower(username) = ? UNION SELECT peer_id FROM peer_profile_versions "
            "WHERE peer_type = 'user' AND lower(username) = ? LIMIT 1",
            (name, name),
        )
        .fetchone()
    )
    return None if row is None else int(row[0])
