"""Exploration: activity over time and the most frequent sources and topics.

All figures come from SQL aggregations over the stored messages, so they
are fast for large datasets. Times are UTC (hour-of-day and weekday too).
Engagement is the latest stored snapshot of each message.
"""

from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import frog
from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database

TELEGRAM_DOMAINS = ("t.me", "telegram.me", "telegram.dog")


class ExploreError(ValueError):
    """Invalid exploration options."""


@dataclass(frozen=True)
class ExploreOptions:
    channel_ids: tuple[int, ...] = ()
    date_from: date | None = None
    date_to: date | None = None
    bucket: str = "day"  # day | week | month
    top: int = 20
    include_comments: bool = False  # messages of linked discussion groups

    def __post_init__(self) -> None:
        if self.bucket not in ("day", "week", "month"):
            raise ExploreError("bucket must be day, week or month")
        if not 1 <= self.top <= 500:
            raise ExploreError("top must be between 1 and 500")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ExploreError("start date after end date")

    def as_dict(self) -> dict[str, Any]:
        return {
            "channel_ids": list(self.channel_ids),
            "date_from": self.date_from.isoformat() if self.date_from else None,
            "date_to": self.date_to.isoformat() if self.date_to else None,
            "bucket": self.bucket,
            "top": self.top,
            "include_comments": self.include_comments,
        }


_BUCKET = {
    "day": "substr(m.date_utc, 1, 10)",
    # ISO-like week label: date of the Monday of that week
    "week": "date(substr(m.date_utc, 1, 10), '-' || ((strftime('%w', m.date_utc) + 6) % 7) || ' days')",
    "month": "substr(m.date_utc, 1, 7)",
}


def _where(options: ExploreOptions) -> tuple[str, list[Any]]:
    parts = ["1 = 1"]
    params: list[Any] = []
    if options.channel_ids:
        parts.append(f"m.channel_id IN ({','.join('?' * len(options.channel_ids))})")
        params.extend(int(c) for c in options.channel_ids)
    elif not options.include_comments:
        parts.append(
            "m.channel_id NOT IN (SELECT discussion_channel_id FROM comment_threads)"
        )
    if options.date_from:
        parts.append("m.date_utc >= ?")
        params.append(f"{options.date_from.isoformat()}T00:00:00.000000Z")
    if options.date_to:
        parts.append("m.date_utc < ?")
        params.append(
            f"{(options.date_to + timedelta(days=1)).isoformat()}T00:00:00.000000Z"
        )
    return " AND ".join(parts), params


def overview(db: Database, options: ExploreOptions | None = None) -> dict[str, Any]:
    options = options or ExploreOptions()
    conn = db.connection()
    where, params = _where(options)
    base = f"FROM messages AS m WHERE {where}"

    totals_row = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT m.channel_id), MIN(m.date_utc), MAX(m.date_utc), "
        "SUM(m.deleted_detected_at IS NOT NULL), SUM(m.current_version > 1), "
        "SUM(m.media_type IS NOT NULL), SUM(m.text IS NOT NULL AND m.text <> ''), "
        "SUM(EXISTS (SELECT 1 FROM message_forwards AS f WHERE f.channel_id = m.channel_id "
        "AND f.message_id = m.message_id)), "
        "SUM(EXISTS (SELECT 1 FROM message_urls AS u WHERE u.channel_id = m.channel_id "
        "AND u.message_id = m.message_id)) "
        f"{base}",
        params,
    ).fetchone()
    totals = {
        "messages": int(totals_row[0]),
        "chats": int(totals_row[1]),
        "first_utc": totals_row[2],
        "last_utc": totals_row[3],
        "deleted": int(totals_row[4] or 0),
        "edited": int(totals_row[5] or 0),
        "with_media": int(totals_row[6] or 0),
        "with_text": int(totals_row[7] or 0),
        "forwarded": int(totals_row[8] or 0),
        "with_links": int(totals_row[9] or 0),
    }

    views_by_bucket: dict[str, list[int]] = defaultdict(list)
    activity_rows = conn.execute(
        f"SELECT {_BUCKET[options.bucket]} AS period, COUNT(*), "
        "SUM(EXISTS (SELECT 1 FROM message_forwards AS f WHERE f.channel_id = m.channel_id "
        "AND f.message_id = m.message_id)), SUM(m.deleted_detected_at IS NOT NULL) "
        f"{base} GROUP BY period ORDER BY period",
        params,
    ).fetchall()
    for row in conn.execute(
        f"SELECT {_BUCKET[options.bucket]} AS period, "
        "(SELECT e.views FROM engagement_snapshots AS e WHERE e.channel_id = m.channel_id "
        "AND e.message_id = m.message_id ORDER BY e.scraped_at DESC LIMIT 1) AS views "
        f"{base}",
        params,
    ):
        if row[1] is not None:
            views_by_bucket[str(row[0])].append(int(row[1]))
    activity = [
        {
            "period": str(r[0]),
            "messages": int(r[1]),
            "forwarded": int(r[2] or 0),
            "deleted": int(r[3] or 0),
            "views_median": (
                statistics.median(views_by_bucket[str(r[0])])
                if views_by_bucket.get(str(r[0]))
                else None
            ),
        }
        for r in activity_rows
    ]

    hours = [0] * 24
    for row in conn.execute(
        f"SELECT CAST(substr(m.date_utc, 12, 2) AS INTEGER), COUNT(*) {base} GROUP BY 1",
        params,
    ):
        hours[int(row[0])] = int(row[1])
    weekdays = [0] * 7  # Monday = 0
    for row in conn.execute(
        f"SELECT (CAST(strftime('%w', m.date_utc) AS INTEGER) + 6) % 7, COUNT(*) {base} "
        "GROUP BY 1",
        params,
    ):
        weekdays[int(row[0])] = int(row[1])

    def top(sql: str, extra: Sequence[Any] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in conn.execute(sql, [*params, *extra, options.top])]

    domain_filter = ",".join("?" * len(TELEGRAM_DOMAINS))
    domains = top(
        "SELECT u.domain AS domain, COUNT(DISTINCT u.channel_id || ':' || u.message_id) "
        "AS messages, COUNT(DISTINCT u.channel_id) AS chats FROM message_urls AS u "
        f"JOIN messages AS m USING (channel_id, message_id) WHERE {where} "
        f"AND u.domain IS NOT NULL AND u.domain NOT IN ({domain_filter}) "
        "GROUP BY u.domain ORDER BY messages DESC, u.domain LIMIT ?",
        TELEGRAM_DOMAINS,
    )
    hashtags = top(
        "SELECT h.tag AS tag, h.kind AS kind, COUNT(DISTINCT h.channel_id || ':' || "
        "h.message_id) AS messages, COUNT(DISTINCT h.channel_id) AS chats "
        "FROM message_hashtags AS h JOIN messages AS m USING (channel_id, message_id) "
        f"WHERE {where} GROUP BY h.tag, h.kind ORDER BY messages DESC, h.tag LIMIT ?"
    )
    sources = top(
        "SELECT f.from_peer_id AS channel_id, "
        "(SELECT COALESCE(p.title, '@' || p.username) FROM peer_profiles AS p "
        "WHERE p.peer_type <> 'user' AND p.peer_id = f.from_peer_id) AS title, "
        "COUNT(*) AS messages, COUNT(DISTINCT f.channel_id) AS chats "
        "FROM message_forwards AS f JOIN messages AS m USING (channel_id, message_id) "
        f"WHERE {where} AND f.from_peer_type = 'channel' AND f.from_peer_id IS NOT NULL "
        "GROUP BY f.from_peer_id ORDER BY messages DESC LIMIT ?"
    )
    mentions = top(
        "SELECT lower(mm.username) AS username, COUNT(DISTINCT mm.channel_id || ':' || "
        "mm.message_id) AS messages, COUNT(DISTINCT mm.channel_id) AS chats "
        "FROM message_mentions AS mm JOIN messages AS m USING (channel_id, message_id) "
        f"WHERE {where} AND mm.kind = 'username' GROUP BY lower(mm.username) "
        "ORDER BY messages DESC LIMIT ?"
    )
    media = [
        {"media_type": str(r[0]), "messages": int(r[1])}
        for r in conn.execute(
            f"SELECT m.media_type, COUNT(*) {base} AND m.media_type IS NOT NULL "
            "GROUP BY m.media_type ORDER BY 2 DESC",
            params,
        )
    ]
    return {
        "totals": totals,
        "activity": activity,
        "hours_utc": hours,
        "weekdays": weekdays,
        "domains": domains,
        "hashtags": hashtags,
        "forward_sources": sources,
        "mentions": mentions,
        "media": media,
        "bucket": options.bucket,
    }


def chat_list(db: Database) -> list[dict[str, Any]]:
    """Chats with stored messages, largest first; discussion groups flagged."""
    rows = (
        db.connection()
        .execute(
            "SELECT m.channel_id AS channel_id, COUNT(*) AS messages, "
            "(SELECT COALESCE(p.title, '@' || p.username) FROM peer_profiles AS p "
            "WHERE p.peer_type <> 'user' AND p.peer_id = m.channel_id) AS title, "
            "EXISTS (SELECT 1 FROM comment_threads AS t "
            "WHERE t.discussion_channel_id = m.channel_id) AS discussion_group "
            "FROM messages AS m GROUP BY m.channel_id ORDER BY messages DESC, m.channel_id"
        )
        .fetchall()
    )
    return [
        {**dict(row), "discussion_group": bool(row["discussion_group"])} for row in rows
    ]


README = """# F-R-O-G exploration export

Created {created} with F-R-O-G {version}. Options: `{options}`.
All times are UTC. Totals: `{totals}`.

| File | Content |
|---|---|
| `activity.csv` | posts per {bucket} (all, forwarded, deleted, median views of the latest snapshot) |
| `hours_utc.csv` | posts per hour of day (UTC) |
| `weekdays.csv` | posts per weekday (UTC, Monday first) |
| `domains.csv` | most linked web domains (Telegram links left out) |
| `hashtags.csv` | most frequent hashtags and cashtags |
| `forward_sources.csv` | channels whose posts were forwarded most often |
| `mentions.csv` | most frequent @mentions |
| `media.csv` | posts per media type |

"messages" counts posts, "chats" the number of chats in which they occur.
"""

WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def _csv(path: Path, rows: Sequence[dict[str, Any]], columns: Sequence[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(columns), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def export_overview(
    db: Database,
    options: ExploreOptions,
    output_root: str | Path,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> Path:
    """Write all overview tables as CSV, with manifest and README."""
    root = Path(output_root)
    if not root.is_dir():
        raise FileNotFoundError(f"output directory {root} does not exist")
    created = clock()
    folder = root / f"frog_explore_{created:%Y%m%dT%H%M%SZ}"
    counter = 2
    while folder.exists():
        folder = root / f"frog_explore_{created:%Y%m%dT%H%M%SZ}_{counter}"
        counter += 1
    folder.mkdir()
    data = overview(db, options)
    _csv(
        folder / "activity.csv",
        data["activity"],
        ("period", "messages", "forwarded", "deleted", "views_median"),
    )
    _csv(
        folder / "hours_utc.csv",
        [{"hour": h, "messages": n} for h, n in enumerate(data["hours_utc"])],
        ("hour", "messages"),
    )
    _csv(
        folder / "weekdays.csv",
        [
            {"weekday": WEEKDAYS[d], "messages": n}
            for d, n in enumerate(data["weekdays"])
        ],
        ("weekday", "messages"),
    )
    _csv(folder / "domains.csv", data["domains"], ("domain", "messages", "chats"))
    _csv(
        folder / "hashtags.csv", data["hashtags"], ("tag", "kind", "messages", "chats")
    )
    _csv(
        folder / "forward_sources.csv",
        data["forward_sources"],
        ("channel_id", "title", "messages", "chats"),
    )
    _csv(folder / "mentions.csv", data["mentions"], ("username", "messages", "chats"))
    _csv(folder / "media.csv", data["media"], ("media_type", "messages"))
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "format": "frog-explore/1",
                "created_at": to_utc_iso(created),
                "tool_version": frog.__version__,
                "options": options.as_dict(),
                "totals": data["totals"],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (folder / "README.md").write_text(
        README.format(
            created=to_utc_iso(created),
            version=frog.__version__,
            options=json.dumps(options.as_dict()),
            totals=json.dumps(data["totals"]),
            bucket=options.bucket,
        ),
        encoding="utf-8",
    )
    return folder
