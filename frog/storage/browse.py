"""Read-only queries for the Data View: paginated, searchable message browser.

Everything is computed in SQLite, so the GUI stays fast with millions of
messages: one page of rows is transferred at a time, full-text search uses
the FTS5 index (``messages_fts``), and engagement figures are the latest
stored snapshot of each message.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from frog.storage.database import Database

MAX_PAGE_SIZE = 200
SORTS = {
    "date_desc": "m.date_utc DESC, m.message_id DESC",
    "date_asc": "m.date_utc ASC, m.message_id ASC",
    "views_desc": "views IS NULL, views DESC, m.date_utc DESC",
    "forwards_desc": "forwards IS NULL, forwards DESC, m.date_utc DESC",
    "reactions_desc": "reactions_total IS NULL, reactions_total DESC, m.date_utc DESC",
    "relevance": "rank, m.date_utc DESC",
}
STATES = ("all", "deleted", "edited", "with_media", "forwarded", "comments")
SNIPPET_START, SNIPPET_END = "⁣[[", "]]⁣"  # marks hits, escaped by the GUI


class BrowseQueryError(ValueError):
    """Invalid browse parameters or search syntax."""


_TOKEN = re.compile(r'"[^"]*"|\S+')
_OPERATORS = {"OR", "AND", "NOT"}


def fts_query(text: str) -> str:
    """Translate a search box entry into a safe FTS5 query.

    * words are combined with AND: ``impfung pflicht``
    * "quoted text" searches a phrase
    * a trailing * searches a prefix: ``impf*``
    * OR / NOT (upper case) between words work as in FTS5
    * everything else is quoted, so punctuation never causes syntax errors
    """
    parts: list[str] = []
    for token in _TOKEN.findall(text.strip()):
        if token in _OPERATORS:
            if parts and parts[-1] not in _OPERATORS:
                parts.append(token)
            continue
        prefix = token.endswith("*") and not token.startswith('"')
        word = (
            token.strip('"').rstrip("*") if not token.startswith('"') else token[1:-1]
        )
        word = word.replace('"', '""').strip()
        if not word:
            continue
        parts.append(f'"{word}"' + ("*" if prefix else ""))
    while parts and parts[-1] in _OPERATORS:
        parts.pop()
    if not parts:
        raise BrowseQueryError("empty search")
    return " ".join(parts)


@dataclass(frozen=True)
class BrowseRequest:
    channel_ids: Sequence[int] = ()
    search: str | None = None
    date_from: date | None = None
    date_to: date | None = None  # inclusive (whole day, UTC)
    state: str = "all"
    sort: str = "date_desc"
    page: int = 1
    page_size: int = 50

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise BrowseQueryError(f"unknown filter {self.state!r}")
        if self.sort not in SORTS:
            raise BrowseQueryError(f"unknown sort order {self.sort!r}")
        if self.sort == "relevance" and not self.search:
            raise BrowseQueryError("sorting by relevance needs a search term")
        if self.page < 1 or not 1 <= self.page_size <= MAX_PAGE_SIZE:
            raise BrowseQueryError(f"page >= 1 and page size 1..{MAX_PAGE_SIZE}")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise BrowseQueryError("start date after end date")


@dataclass(frozen=True)
class BrowsePage:
    total: int
    page: int
    page_size: int
    rows: list[dict[str, Any]]

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // self.page_size))

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "page": self.page,
            "page_size": self.page_size,
            "pages": self.pages,
            "rows": self.rows,
        }


_LATEST = (
    "SELECT {col} FROM engagement_snapshots AS e WHERE e.channel_id = m.channel_id "
    "AND e.message_id = m.message_id ORDER BY e.scraped_at DESC LIMIT 1"
)


def browse_messages(db: Database, request: BrowseRequest) -> BrowsePage:
    where: list[str] = []
    params: list[Any] = []
    join = ""
    snippet = "NULL"
    rank = "0"
    if request.search:
        join = "JOIN messages_fts AS f ON f.rowid = m.row_id"
        where.append("messages_fts MATCH ?")
        params.append(fts_query(request.search))
        snippet = (
            f"snippet(messages_fts, 0, '{SNIPPET_START}', '{SNIPPET_END}', ' … ', 24)"
        )
        rank = "f.rank"
    if request.channel_ids:
        ids = [int(channel_id) for channel_id in request.channel_ids]
        where.append(f"m.channel_id IN ({','.join('?' * len(ids))})")
        params.extend(ids)
    if request.date_from:
        where.append("m.date_utc >= ?")
        params.append(f"{request.date_from.isoformat()}T00:00:00.000000Z")
    if request.date_to:
        where.append("m.date_utc < ?")
        params.append(
            f"{(request.date_to + timedelta(days=1)).isoformat()}T00:00:00.000000Z"
        )
    state_filters = {
        "deleted": "m.deleted_detected_at IS NOT NULL",
        "edited": "m.current_version > 1",
        "with_media": "m.media_type IS NOT NULL",
        "forwarded": "EXISTS (SELECT 1 FROM message_forwards AS fw "
        "WHERE fw.channel_id = m.channel_id AND fw.message_id = m.message_id)",
        "comments": "EXISTS (SELECT 1 FROM comment_threads AS t "
        "WHERE t.discussion_channel_id = m.channel_id AND t.discussion_top_id = "
        "COALESCE(m.reply_to_top_id, m.reply_to_msg_id))",
    }
    if request.state in state_filters:
        where.append(state_filters[request.state])
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    conn = db.connection()
    try:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) FROM messages AS m {join} {clause}", params
            ).fetchone()[0]
        )
        offset = (request.page - 1) * request.page_size
        rows = conn.execute(
            "SELECT m.channel_id, c.title AS channel_title, c.username AS channel_username, "
            "m.message_id, m.date_utc, m.message_kind, m.text, m.media_type, "
            "m.current_version, m.deleted_detected_at, m.disappearance_cause, "
            "m.sender_type, m.sender_peer_id, m.post_author, "
            f"({_LATEST.format(col='views')}) AS views, "
            f"({_LATEST.format(col='forwards')}) AS forwards, "
            f"({_LATEST.format(col='replies')}) AS replies, "
            f"({_LATEST.format(col='reactions_total')}) AS reactions_total, "
            f"{snippet} AS snippet, {rank} AS rank "
            f"FROM messages AS m {join} "
            "LEFT JOIN channels AS c ON c.channel_id = m.channel_id "
            f"{clause} ORDER BY {SORTS[request.sort]} LIMIT ? OFFSET ?",
            [*params, request.page_size, offset],
        ).fetchall()
    except sqlite3.OperationalError as exc:  # e.g. FTS5 syntax
        raise BrowseQueryError(str(exc)) from exc
    return BrowsePage(
        total=total,
        page=request.page,
        page_size=request.page_size,
        rows=[{k: row[k] for k in row.keys() if k != "rank"} for row in rows],
    )


def message_detail(
    db: Database, channel_id: int, message_id: int
) -> dict[str, Any] | None:
    """Everything stored about one message, for the details dialog."""
    conn = db.connection()
    message = conn.execute(
        "SELECT * FROM messages WHERE channel_id = ? AND message_id = ?",
        (channel_id, message_id),
    ).fetchone()
    if message is None:
        return None

    def rows(sql: str) -> list[dict[str, Any]]:
        return [dict(r) for r in conn.execute(sql, (channel_id, message_id))]

    detail: dict[str, Any] = {"message": dict(message)}
    detail["versions"] = rows(
        "SELECT version, observed_at, edit_date_utc, text FROM message_versions "
        "WHERE channel_id = ? AND message_id = ? ORDER BY version"
    )
    detail["engagement"] = rows(
        "SELECT scraped_at, age_seconds, timing_quality, views, forwards, replies, "
        "reactions_total, reactions_json FROM engagement_snapshots "
        "WHERE channel_id = ? AND message_id = ? ORDER BY scraped_at"
    )
    detail["events"] = rows(
        "SELECT event_type, observed_at, previous_seen_at, detail_json FROM message_events "
        "WHERE channel_id = ? AND message_id = ? ORDER BY observed_at"
    )
    detail["forward"] = rows(
        "SELECT * FROM message_forwards WHERE channel_id = ? AND message_id = ?"
    )
    detail["urls"] = rows(
        "SELECT url, domain FROM message_urls WHERE channel_id = ? AND message_id = ? "
        "ORDER BY position"
    )
    detail["media"] = rows(
        "SELECT category, mime_type, size_bytes, duration_s, download_status, local_path "
        "FROM message_media WHERE channel_id = ? AND message_id = ?"
    )
    detail["comment_thread"] = rows(
        "SELECT discussion_channel_id, replies_reported, comments_stored, status "
        "FROM comment_threads WHERE channel_id = ? AND message_id = ?"
    )
    detail["comment_of"] = rows(
        "SELECT post_channel_id, post_message_id FROM v_comments "
        "WHERE discussion_channel_id = ? AND comment_id = ?"
    )
    return detail


def channel_overview(db: Database) -> list[dict[str, Any]]:
    """One row per stored channel/group for the channel filter and summary."""
    rows = db.connection().execute(
        "SELECT c.channel_id, c.username, c.title, c.accessible, c.last_scraped_at, "
        "(SELECT COUNT(*) FROM messages AS m WHERE m.channel_id = c.channel_id) "
        "AS messages, "
        "(SELECT COUNT(*) FROM messages AS m WHERE m.channel_id = c.channel_id "
        "AND m.deleted_detected_at IS NOT NULL) AS deleted, "
        "(SELECT MIN(date_utc) FROM messages AS m WHERE m.channel_id = c.channel_id) "
        "AS first_message_utc, "
        "(SELECT MAX(date_utc) FROM messages AS m WHERE m.channel_id = c.channel_id) "
        "AS last_message_utc, "
        "(SELECT participants_count FROM channel_snapshots AS s "
        "WHERE s.channel_id = c.channel_id ORDER BY observed_at DESC LIMIT 1) "
        "AS subscribers, "
        "EXISTS (SELECT 1 FROM comment_threads AS t "
        "WHERE t.discussion_channel_id = c.channel_id) AS is_discussion_group "
        "FROM channels AS c ORDER BY COALESCE(c.title, c.username, c.channel_id)"
    )
    return [dict(row) for row in rows]
