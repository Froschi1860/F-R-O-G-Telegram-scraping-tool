"""Data-quality indicators for ephemeral Telegram data.

Per channel FROG reports

* **ID coverage**: message IDs of a channel or supergroup are consecutive.
  IDs between the lowest and highest observed ID that were never observed
  were deleted before collection (or not collected yet).
* **Collection lag**: time between publication and first observation. The
  longer the lag, the more deletions happened before FROG could see them.
* **Disappearances** after observation (deleted vs. expired self-destruct
  timers), split by message type.
* **Reconstructable messages** ("digital zombies"): forwarded copies of
  missing messages found in other collected channels.

Only messages with exact observation times are used for the lag (imports
from FROG v1.0 only have upper bounds).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from statistics import median
from typing import Any

from frog.collection.timeutil import parse_iso
from frog.storage.database import Database


@dataclass(frozen=True)
class ChannelQuality:
    channel_id: int
    username: str | None
    observed_messages: int
    min_message_id: int | None
    max_message_id: int | None
    id_span: int
    never_observed_ids: int
    id_coverage: float | None
    deleted_after_observation: int
    expired_after_observation: int
    deleted_text: int
    deleted_media: int
    deleted_forwards: int
    lag_messages: int
    lag_median_hours: float | None
    lag_p90_hours: float | None
    reconstructable_never_observed: int
    reconstructable_deleted: int

    def as_row(self) -> dict[str, Any]:
        return asdict(self)


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[index]


def channel_quality(
    db: Database, channel_ids: Iterable[int] | None = None
) -> list[ChannelQuality]:
    conn = db.connection()
    if channel_ids is None:
        ids = [
            int(r[0])
            for r in conn.execute("SELECT channel_id FROM channels ORDER BY 1")
        ]
    else:
        ids = sorted({int(channel_id) for channel_id in channel_ids})
    results: list[ChannelQuality] = []
    for channel_id in ids:
        username_row = conn.execute(
            "SELECT username FROM channels WHERE channel_id = ?", (channel_id,)
        ).fetchone()
        base = conn.execute(
            "SELECT COUNT(*) AS n, MIN(message_id) AS lo, MAX(message_id) AS hi, "
            "SUM(disappearance_cause = 'deleted') AS deleted, "
            "SUM(disappearance_cause = 'ttl_expired') AS expired, "
            "SUM(disappearance_cause = 'deleted' AND media_type IS NULL "
            "    AND message_kind = 'message') AS deleted_text, "
            "SUM(disappearance_cause = 'deleted' AND media_type IS NOT NULL) AS deleted_media "
            "FROM messages WHERE channel_id = ?",
            (channel_id,),
        ).fetchone()
        deleted_forwards = conn.execute(
            "SELECT COUNT(*) FROM messages AS m JOIN message_forwards AS f "
            "USING (channel_id, message_id) WHERE m.channel_id = ? "
            "AND m.disappearance_cause = 'deleted'",
            (channel_id,),
        ).fetchone()[0]
        lags = [
            (
                parse_iso(row["first_seen_at"]) - parse_iso(row["date_utc"])
            ).total_seconds()
            / 3600
            for row in conn.execute(
                "SELECT m.first_seen_at, m.date_utc FROM messages AS m "
                "LEFT JOIN scrape_runs AS r ON r.run_id = m.first_seen_run_id "
                "WHERE m.channel_id = ? AND COALESCE(r.run_type, '') != 'legacy_import'",
                (channel_id,),
            )
        ]
        lags = [max(lag, 0.0) for lag in lags]
        reconstructable = {
            str(row[0]): int(row[1])
            for row in conn.execute(
                "SELECT original_status, COUNT(DISTINCT message_id) "
                "FROM v_reconstructable_messages WHERE channel_id = ? GROUP BY 1",
                (channel_id,),
            )
        }
        observed = int(base["n"])
        lo, hi = base["lo"], base["hi"]
        span = int(hi - lo + 1) if observed else 0
        results.append(
            ChannelQuality(
                channel_id=channel_id,
                username=username_row["username"] if username_row else None,
                observed_messages=observed,
                min_message_id=lo,
                max_message_id=hi,
                id_span=span,
                never_observed_ids=span - observed if observed else 0,
                id_coverage=(observed / span) if span else None,
                deleted_after_observation=int(base["deleted"] or 0),
                expired_after_observation=int(base["expired"] or 0),
                deleted_text=int(base["deleted_text"] or 0),
                deleted_media=int(base["deleted_media"] or 0),
                deleted_forwards=int(deleted_forwards),
                lag_messages=len(lags),
                lag_median_hours=median(lags) if lags else None,
                lag_p90_hours=_quantile(lags, 0.9),
                # Only originals inside the collected ID range count as gaps.
                reconstructable_never_observed=reconstructable.get(
                    "missing_in_range", 0
                ),
                reconstructable_deleted=reconstructable.get("deleted", 0)
                + reconstructable.get("expired", 0),
            )
        )
    return results


def quality_markdown(qualities: Iterable[ChannelQuality]) -> str:
    """Paragraph for the methods section, summarising all given channels."""
    items = [q for q in qualities if q.observed_messages]
    if not items:
        return ""
    observed = sum(q.observed_messages for q in items)
    span = sum(q.id_span for q in items)
    never = sum(q.never_observed_ids for q in items)
    deleted = sum(q.deleted_after_observation for q in items)
    expired = sum(q.expired_after_observation for q in items)
    zombies = sum(
        q.reconstructable_never_observed + q.reconstructable_deleted for q in items
    )
    medians = [q.lag_median_hours for q in items if q.lag_median_hours is not None]
    lag_text = (
        f"the median time between publication and first collection was "
        f"{median(medians):.1f} hours (median of channel medians)"
        if medians
        else "collection lag could not be determined (no exact observation times)"
    )
    return (
        f"Across {len(items)} channel(s), {observed} messages were observed within an ID "
        f"range of {span} IDs; {never} IDs ({never / span:.1%}) were never observed, "
        "i.e. deleted before collection or not collected. After observation, "
        f"{deleted} messages were deleted and {expired} self-destructing messages "
        f"expired; {lag_text}. Forwarded copies in the collected data allow the "
        f"reconstruction of {zombies} missing messages."
    )
