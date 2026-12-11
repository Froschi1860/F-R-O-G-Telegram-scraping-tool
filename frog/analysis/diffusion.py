"""Diffusion: how posts spread through the collected chats by forwarding.

A *cascade* is one original post (channel + post ID) together with all
forwarded copies of it found in the collected chats. Telegram's forward
header always names the **original** channel and post, not the chat a copy
was taken from, so the path of spreading (who forwarded from whom) cannot
be observed; cascades are sets of adopters over time ("star" shape). What
can be measured reliably:

* size (copies) and reach (distinct chats) within the collected chats,
* timing: lag from the original's publication to the first copy, to 50 %
  and 90 % of copies, and duration until the last copy,
* the order of adoption: who spread a post first, who usually comes early.

Limits: only copies in collected chats are seen (Telegram's own forward
count of the original, if FROG collected it, includes all chats and is
reported for comparison); copies deleted before collection are missing;
the time resolution is the message date (seconds).
"""

from __future__ import annotations

import csv
import json
import math
import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import frog
from frog.collection.timeutil import parse_iso, to_utc_iso, utc_now
from frog.storage.database import Database


class DiffusionError(ValueError):
    """Invalid diffusion options."""


@dataclass(frozen=True)
class DiffusionOptions:
    date_from: date | None = None  # publication date of the original
    date_to: date | None = None
    min_size: int = 2
    source_channel_ids: tuple[int, ...] = ()
    include_self: bool = False  # copies in the original channel itself

    def __post_init__(self) -> None:
        if self.min_size < 1:
            raise DiffusionError("min_size must be at least 1")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise DiffusionError("start date after end date")

    def as_dict(self) -> dict[str, Any]:
        return {
            "date_from": self.date_from.isoformat() if self.date_from else None,
            "date_to": self.date_to.isoformat() if self.date_to else None,
            "min_size": self.min_size,
            "source_channel_ids": list(self.source_channel_ids),
            "include_self": self.include_self,
        }


@dataclass
class Copy:
    channel_id: int
    message_id: int
    date_utc: str
    lag_seconds: float
    rank: int = 0
    views: int | None = None


@dataclass
class Cascade:
    source_channel_id: int
    source_post_id: int
    original_date_utc: str
    copies: list[Copy] = field(default_factory=list)
    original_collected: bool = False
    original_forwards_reported: int | None = None  # Telegram's count, all chats
    text: str | None = None

    @property
    def key(self) -> str:
        return f"{self.source_channel_id}:{self.source_post_id}"

    @property
    def size(self) -> int:
        return len(self.copies)

    @property
    def reach(self) -> int:
        return len({c.channel_id for c in self.copies})

    def lag_at(self, share: float) -> float:
        """Seconds until the given share of copies existed (copies sorted)."""
        index = max(0, math.ceil(share * self.size) - 1)  # nearest rank
        return self.copies[min(index, self.size - 1)].lag_seconds

    def summary(self) -> dict[str, Any]:
        lags = [c.lag_seconds for c in self.copies]
        return {
            "cascade": self.key,
            "source_channel_id": self.source_channel_id,
            "source_post_id": self.source_post_id,
            "original_date_utc": self.original_date_utc,
            "original_collected": self.original_collected,
            "original_forwards_reported": self.original_forwards_reported,
            "size": self.size,
            "reach": self.reach,
            "first_spreader": self.copies[0].channel_id,
            "lag_first_h": round(lags[0] / 3600, 3),
            "lag_median_h": round(statistics.median(lags) / 3600, 3),
            "lag_50pct_h": round(self.lag_at(0.5) / 3600, 3),
            "lag_90pct_h": round(self.lag_at(0.9) / 3600, 3),
            "duration_h": round(lags[-1] / 3600, 3),
            "text": (self.text or "")[:500] or None,
        }


@dataclass
class Diffusion:
    cascades: list[Cascade]
    options: DiffusionOptions

    def summary(self) -> dict[str, Any]:
        sizes = [c.size for c in self.cascades]
        first = [c.copies[0].lag_seconds / 3600 for c in self.cascades]
        return {
            "cascades": len(self.cascades),
            "copies": sum(sizes),
            "sources": len({c.source_channel_id for c in self.cascades}),
            "adopting_chats": len(
                {copy.channel_id for c in self.cascades for copy in c.copies}
            ),
            "size_median": statistics.median(sizes) if sizes else None,
            "size_max": max(sizes) if sizes else None,
            "lag_first_median_h": round(statistics.median(first), 3) if first else None,
        }


def build_cascades(db: Database, options: DiffusionOptions | None = None) -> Diffusion:
    options = options or DiffusionOptions()
    conn = db.connection()
    where: list[str] = [
        "f.from_peer_type = 'channel'",
        "f.orig_post_id IS NOT NULL",
        "f.orig_date_utc IS NOT NULL",
    ]
    params: list[Any] = []
    if not options.include_self:
        where.append("f.channel_id <> f.from_peer_id")
    if options.date_from:
        where.append("f.orig_date_utc >= ?")
        params.append(f"{options.date_from.isoformat()}T00:00:00.000000Z")
    if options.date_to:
        where.append("f.orig_date_utc < ?")
        params.append(
            f"{(options.date_to + timedelta(days=1)).isoformat()}T00:00:00.000000Z"
        )
    if options.source_channel_ids:
        marks = ",".join("?" * len(options.source_channel_ids))
        where.append(f"f.from_peer_id IN ({marks})")
        params.extend(int(c) for c in options.source_channel_ids)
    latest_views = (
        "(SELECT e.views FROM engagement_snapshots AS e WHERE e.channel_id = m.channel_id "
        "AND e.message_id = m.message_id ORDER BY e.scraped_at DESC LIMIT 1)"
    )
    cascades: dict[tuple[int, int], Cascade] = {}
    for row in conn.execute(
        "SELECT f.from_peer_id, f.orig_post_id, f.orig_date_utc, m.channel_id, "
        f"m.message_id, m.date_utc, m.text, {latest_views} AS views "
        "FROM message_forwards AS f JOIN messages AS m USING (channel_id, message_id) "
        f"WHERE {' AND '.join(where)}",
        params,
    ):
        key = (int(row[0]), int(row[1]))
        cascade = cascades.get(key)
        if cascade is None:
            cascade = cascades[key] = Cascade(key[0], key[1], str(row[2]))
        lag = (parse_iso(row["date_utc"]) - parse_iso(row[2])).total_seconds()
        cascade.copies.append(
            Copy(
                int(row["channel_id"]),
                int(row["message_id"]),
                row["date_utc"],
                max(lag, 0.0),
                views=row["views"],
            )
        )
        if cascade.text is None and row["text"]:
            cascade.text = row["text"]
    kept = [c for c in cascades.values() if c.size >= options.min_size]
    for cascade in kept:
        cascade.copies.sort(key=lambda c: (c.lag_seconds, c.channel_id, c.message_id))
        for rank, copy in enumerate(cascade.copies, start=1):
            copy.rank = rank
        original = conn.execute(
            "SELECT m.text, (SELECT e.forwards FROM engagement_snapshots AS e "
            "WHERE e.channel_id = m.channel_id AND e.message_id = m.message_id "
            "ORDER BY e.scraped_at DESC LIMIT 1) FROM messages AS m "
            "WHERE m.channel_id = ? AND m.message_id = ?",
            (cascade.source_channel_id, cascade.source_post_id),
        ).fetchone()
        if original is not None:
            cascade.original_collected = True
            cascade.original_forwards_reported = original[1]
            if original[0]:
                cascade.text = original[0]
    kept.sort(key=lambda c: (-c.size, -c.reach, c.original_date_utc))
    return Diffusion(kept, options)


def adopter_stats(diffusion: Diffusion) -> list[dict[str, Any]]:
    """Per adopting chat: how often and how early it forwards."""
    lags: dict[int, list[float]] = defaultdict(list)
    first: dict[int, int] = defaultdict(int)
    cascades: dict[int, set[str]] = defaultdict(set)
    for cascade in diffusion.cascades:
        for copy in cascade.copies:
            lags[copy.channel_id].append(copy.lag_seconds / 3600)
            cascades[copy.channel_id].add(cascade.key)
        first[cascade.copies[0].channel_id] += 1
    rows = []
    for channel_id, values in lags.items():
        joined = len(cascades[channel_id])
        rows.append(
            {
                "channel_id": channel_id,
                "copies": len(values),
                "cascades": joined,
                "first_spreader": first.get(channel_id, 0),
                "first_share": round(first.get(channel_id, 0) / joined, 4),
                "lag_median_h": round(statistics.median(values), 3),
            }
        )
    rows.sort(key=lambda r: (-r["first_spreader"], r["lag_median_h"], -r["copies"]))
    return rows


def adoption_curve(cascade: Cascade) -> list[tuple[float, int]]:
    """(hours since original, cumulative copies) for a step chart."""
    return [(round(c.lag_seconds / 3600, 4), c.rank) for c in cascade.copies]


def chat_titles(db: Database) -> dict[int, str]:
    titles: dict[int, str] = {}
    for row in db.connection().execute(
        "SELECT peer_id, COALESCE(title, '@' || username) FROM peer_profiles "
        "WHERE peer_type <> 'user'"
    ):
        if row[1]:
            titles[int(row[0])] = str(row[1])
    for row in db.connection().execute(
        "SELECT channel_id, COALESCE(title, '@' || username) FROM channels"
    ):
        if row[1]:
            titles[int(row[0])] = str(row[1])
    return titles


def _csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if row.get(c) is None else row[c] for c in columns])


CASCADE_COLUMNS = [
    "cascade",
    "source_channel_id",
    "source_title",
    "source_post_id",
    "original_date_utc",
    "original_collected",
    "original_forwards_reported",
    "size",
    "reach",
    "first_spreader",
    "first_spreader_title",
    "lag_first_h",
    "lag_median_h",
    "lag_50pct_h",
    "lag_90pct_h",
    "duration_h",
    "text",
]
COPY_COLUMNS = [
    "cascade",
    "rank",
    "channel_id",
    "title",
    "message_id",
    "date_utc",
    "lag_h",
    "views",
]
ADOPTER_COLUMNS = [
    "channel_id",
    "title",
    "copies",
    "cascades",
    "first_spreader",
    "first_share",
    "lag_median_h",
]

README = """# F-R-O-G diffusion export

Created {created} (UTC) with F-R-O-G {version}.

* `cascades.csv` – one row per original post that was forwarded into the
  collected chats: size (copies), reach (chats), lags in hours from the
  original's publication to the first copy, to 50 % and 90 % of copies,
  and to the last copy (duration); Telegram's own forward count of the
  original if FROG collected it (all chats, for comparison).
* `cascade_copies.csv` – every copy with its adoption rank and lag.
* `adopters.csv` – per forwarding chat: copies, cascades joined, how often
  it was the first spreader, median lag.

Telegram's forward header names the original channel, not the chat a copy
was taken from: spreading paths are not observable, only who adopted a post
and when. Only copies in collected chats are included.

Options: {options}

Summary: {summary}
"""


def export_diffusion(
    db: Database,
    diffusion: Diffusion,
    output_root: str | Path,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> Path:
    root = Path(output_root)
    if not root.is_dir():
        raise FileNotFoundError(f"output directory {root} does not exist")
    created = clock()
    folder = root / f"frog_diffusion_{created:%Y%m%dT%H%M%SZ}"
    counter = 2
    while folder.exists():
        folder = root / f"frog_diffusion_{created:%Y%m%dT%H%M%SZ}_{counter}"
        counter += 1
    folder.mkdir()
    titles = chat_titles(db)
    cascades = []
    copies = []
    for cascade in diffusion.cascades:
        row = cascade.summary()
        row["source_title"] = titles.get(cascade.source_channel_id)
        row["first_spreader_title"] = titles.get(row["first_spreader"])
        cascades.append(row)
        for copy in cascade.copies:
            copies.append(
                {
                    "cascade": cascade.key,
                    "rank": copy.rank,
                    "channel_id": copy.channel_id,
                    "title": titles.get(copy.channel_id),
                    "message_id": copy.message_id,
                    "date_utc": copy.date_utc,
                    "lag_h": round(copy.lag_seconds / 3600, 4),
                    "views": copy.views,
                }
            )
    adopters = [
        {**row, "title": titles.get(row["channel_id"])}
        for row in adopter_stats(diffusion)
    ]
    _csv(folder / "cascades.csv", cascades, CASCADE_COLUMNS)
    _csv(folder / "cascade_copies.csv", copies, COPY_COLUMNS)
    _csv(folder / "adopters.csv", adopters, ADOPTER_COLUMNS)
    summary = diffusion.summary()
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "format": "frog-diffusion/1",
                "created_at": to_utc_iso(created),
                "tool_version": frog.__version__,
                "options": diffusion.options.as_dict(),
                "summary": summary,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (folder / "README.md").write_text(
        README.format(
            created=to_utc_iso(created),
            version=frog.__version__,
            options=json.dumps(diffusion.options.as_dict()),
            summary=json.dumps(summary),
        ),
        encoding="utf-8",
    )
    return folder


def cascade_detail(diffusion: Diffusion, key: str) -> dict[str, Any] | None:
    for cascade in diffusion.cascades:
        if cascade.key == key:
            return {
                **cascade.summary(),
                "copies": [asdict(c) for c in cascade.copies],
                "curve": adoption_curve(cascade),
            }
    return None
