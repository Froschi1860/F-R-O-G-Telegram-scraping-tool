"""Comment threads (linked discussion groups) and channel snapshots.

Comments themselves are stored as ordinary messages of the discussion group
(``messages.channel_id`` = discussion group), so versions, engagement,
deletions, media and profiles work exactly as for channel posts. This module
keeps the link between a channel post and its thread plus the incremental
state per thread, and the channel-level time series (subscriber counts etc.).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from frog.collection.normalize import canonical_json, to_jsonable
from frog.collection.timeutil import to_utc_iso
from frog.storage.database import Database

THREAD_STATUSES = frozenset({"complete", "limited", "partial", "unavailable"})


@dataclass(frozen=True)
class ThreadState:
    discussion_channel_id: int
    discussion_top_id: int | None
    max_seen_id: int
    replies_reported: int | None
    status: str


def thread_states(
    db: Database, channel_id: int, message_ids: Iterable[int]
) -> dict[int, ThreadState]:
    ids = sorted({int(message_id) for message_id in message_ids})
    states: dict[int, ThreadState] = {}
    conn = db.connection()
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        placeholders = ",".join("?" * len(chunk))
        rows = conn.execute(
            "SELECT message_id, discussion_channel_id, discussion_top_id, max_seen_id, "
            "replies_reported, status FROM comment_threads "
            f"WHERE channel_id = ? AND message_id IN ({placeholders})",
            (channel_id, *chunk),
        )
        for row in rows:
            states[int(row[0])] = ThreadState(
                int(row[1]),
                None if row[2] is None else int(row[2]),
                int(row[3]),
                None if row[4] is None else int(row[4]),
                str(row[5]),
            )
    return states


def record_thread(
    db: Database,
    channel_id: int,
    message_id: int,
    *,
    discussion_channel_id: int,
    discussion_top_id: int | None,
    max_seen_id: int,
    replies_reported: int | None,
    status: str,
    fetched_at: datetime,
    run_id: str | None,
) -> None:
    """Insert or update the state of one comment thread.

    ``max_seen_id`` never decreases; ``discussion_top_id`` is kept once known.
    """
    if status not in THREAD_STATUSES:
        raise ValueError(f"invalid thread status {status!r}")
    at = to_utc_iso(fetched_at)
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO comment_threads (channel_id, message_id, discussion_channel_id, "
            "discussion_top_id, max_seen_id, replies_reported, first_fetched_at, "
            "last_fetched_at, last_run_id, status) VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT (channel_id, message_id) DO UPDATE SET "
            "discussion_channel_id = excluded.discussion_channel_id, "
            "discussion_top_id = COALESCE(comment_threads.discussion_top_id, "
            "excluded.discussion_top_id), "
            "max_seen_id = MAX(comment_threads.max_seen_id, excluded.max_seen_id), "
            "replies_reported = excluded.replies_reported, "
            "last_fetched_at = excluded.last_fetched_at, "
            "last_run_id = excluded.last_run_id, status = excluded.status",
            (
                channel_id,
                message_id,
                discussion_channel_id,
                discussion_top_id,
                max_seen_id,
                replies_reported,
                at,
                at,
                run_id,
                status,
            ),
        )
        conn.execute(
            "UPDATE comment_threads SET comments_stored = ("
            "SELECT COUNT(*) FROM messages AS m "
            "WHERE m.channel_id = comment_threads.discussion_channel_id "
            "AND COALESCE(m.reply_to_top_id, m.reply_to_msg_id) "
            "= comment_threads.discussion_top_id) "
            "WHERE channel_id = ? AND message_id = ?",
            (channel_id, message_id),
        )


def interrupted_threads(db: Database, channel_id: int) -> dict[int, tuple[int, int]]:
    """Threads left 'partial' (abort, flood wait): post ID -> (group, reported count)."""
    rows = db.connection().execute(
        "SELECT message_id, discussion_channel_id, COALESCE(replies_reported, 0) "
        "FROM comment_threads WHERE channel_id = ? AND status = 'partial'",
        (channel_id,),
    )
    return {int(row[0]): (int(row[1]), int(row[2])) for row in rows}


def discussion_groups(db: Database, channel_id: int) -> list[int]:
    """Discussion groups from which comments of this channel were stored."""
    rows = db.connection().execute(
        "SELECT DISTINCT discussion_channel_id FROM comment_threads "
        "WHERE channel_id = ? ORDER BY discussion_channel_id",
        (channel_id,),
    )
    return [int(row[0]) for row in rows]


def comment_ids(db: Database, channel_id: int, discussion_channel_id: int) -> set[int]:
    rows = db.connection().execute(
        "SELECT comment_id FROM v_comments "
        "WHERE post_channel_id = ? AND discussion_channel_id = ?",
        (channel_id, discussion_channel_id),
    )
    return {int(row[0]) for row in rows}


# Channel snapshots -----------------------------------------------------------

_SNAPSHOT_FIELDS = (
    "participants_count",
    "online_count",
    "admins_count",
    "kicked_count",
    "banned_count",
    "linked_chat_id",
    "pinned_msg_id",
    "slowmode_seconds",
    "ttl_period",
    "boosts_applied",
)


def _reactions(full: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Reaction settings: mode ('all', 'some', 'none') and the allowed emojis."""
    available = full.get("available_reactions")
    if not isinstance(available, Mapping):
        return None, None
    kind = str(available.get("_", ""))
    if kind == "ChatReactionsAll":
        return "all", None
    if kind == "ChatReactionsNone":
        return "none", None
    if kind == "ChatReactionsSome":
        allowed = []
        for reaction in available.get("reactions") or []:
            if isinstance(reaction, Mapping):
                allowed.append(
                    reaction.get("emoticon") or f"custom:{reaction.get('document_id')}"
                )
        return "some", canonical_json(allowed)
    return kind or None, None


def record_channel_snapshot(
    db: Database,
    channel_id: int,
    full_chat: Mapping[str, Any],
    *,
    observed_at: datetime,
    run_id: str | None,
) -> int:
    """Store one ``ChannelFull`` observation (``to_dict()`` of the TL object)."""
    data = to_jsonable(full_chat)
    values = [data.get(name) for name in _SNAPSHOT_FIELDS]
    mode, allowed = _reactions(data)
    with db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO channel_snapshots (channel_id, observed_at, run_id, "
            f"{', '.join(_SNAPSHOT_FIELDS)}, reactions_mode, available_reactions_json, "
            f"about, raw_json) VALUES ({','.join('?' * (len(_SNAPSHOT_FIELDS) + 7))})",
            (
                channel_id,
                to_utc_iso(observed_at),
                run_id,
                *values,
                mode,
                allowed,
                data.get("about"),
                canonical_json(data),
            ),
        )
        return int(cursor.lastrowid or 0)
