"""Collection of one channel: new messages, scheduled re-checks, deletions.

The collector depends only on a minimal client protocol (``get_entity`` and
``get_messages``, as in Telethon), so tests can use a fake client and the
logic runs unchanged in the GUI, a CLI or a server job.

Watermark semantics (``channels.last_msg_id``): incremental runs only fetch
messages newer than the watermark. Unlike v1.0, an **aborted** fetch never
advances the watermark, so interrupted runs leave no silent gaps. Intentional
limits (start date, maximum number of messages) do advance it, as documented
in v1.0; use ``force_full`` to fill older ranges later.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Protocol

from telethon.errors import ChannelPrivateError, FloodWaitError

from frog.collection.normalize import (
    RAW_FORMAT_TELETHON,
    MessageNormalizationError,
    NormalizedMessage,
    normalize_message,
    tl_kind,
)
from frog.collection.profiles import (
    PeerProfile,
    profile_from_entity,
    profiles_from_messages,
)
from frog.collection.timeutil import day_bounds_utc, ensure_utc, utc_now
from frog.storage import channels as channel_store
from frog.storage.database import Database
from frog.storage.messages import (
    DEFAULT_RECHECK_DAYS,
    IngestStats,
    due_rechecks,
    known_message_ids,
    record_missing,
    record_observations,
)
from frog.storage.profiles import record_profiles
from frog.storage.runs import finish_channel, start_channel

TELEGRAM_IDS_PER_REQUEST = 100


class MessageClient(Protocol):
    """The subset of ``telethon.TelegramClient`` used by the collector."""

    async def get_entity(self, entity: Any) -> Any: ...

    async def get_messages(self, entity: Any, *args: Any, **kwargs: Any) -> Any: ...


@dataclass(frozen=True)
class CollectionConfig:
    batch_size: int = 100
    start_date: date | None = None
    end_date: date | None = None
    max_messages: int = 0
    force_full: bool = False
    recheck_days: tuple[int, ...] = DEFAULT_RECHECK_DAYS
    full_recheck: bool = False
    max_rechecks_per_channel: int = 5000
    date_bounds_timezone: str = "UTC"
    collect_profiles: bool = True

    def __post_init__(self) -> None:
        if not 1 <= self.batch_size <= TELEGRAM_IDS_PER_REQUEST:
            raise ValueError("batch_size must be between 1 and 100")
        if self.max_messages < 0 or self.max_rechecks_per_channel < 0:
            raise ValueError("limits must not be negative")
        if any(day <= 0 for day in self.recheck_days):
            raise ValueError("recheck_days must be positive")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must not be after end_date")

    def to_json_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["start_date"] = self.start_date.isoformat() if self.start_date else None
        data["end_date"] = self.end_date.isoformat() if self.end_date else None
        data["recheck_days"] = list(self.recheck_days)
        return data

    @classmethod
    def from_legacy_cfg(cls, cfg: Mapping[str, Any]) -> CollectionConfig:
        """Translate ``ScrapeHandler.cfg()`` (GUI settings) into a config."""
        force_full = bool(cfg.get("force_full", False))
        return cls(
            batch_size=int(cfg.get("limit", 100) or 100),
            start_date=None if force_full else cfg.get("start_date"),
            end_date=None if force_full else cfg.get("offset_date"),
            max_messages=0 if force_full else int(cfg.get("total_count_limit", 0) or 0),
            force_full=force_full,
            recheck_days=tuple(
                int(day) for day in cfg.get("recheck_days", DEFAULT_RECHECK_DAYS)
            ),
            full_recheck=bool(cfg.get("full_recheck", False)),
            max_rechecks_per_channel=int(cfg.get("max_rechecks_per_channel", 5000)),
            date_bounds_timezone=str(cfg.get("date_bounds_timezone", "UTC")),
            collect_profiles=bool(cfg.get("collect_profiles", True)),
        )


@dataclass
class ChannelCollectionResult:
    channel_id: int
    status: str
    stop_reason: str | None
    watermark_before: int
    watermark_after: int
    stats: IngestStats = field(default_factory=IngestStats)
    skipped: int = 0


def _normalize_batch(
    batch: Sequence[Any],
) -> tuple[list[NormalizedMessage], int]:
    normalized: list[NormalizedMessage] = []
    skipped = 0
    for message in batch:
        if message is None:
            continue
        raw = message.to_dict() if hasattr(message, "to_dict") else message
        if tl_kind(raw) == "MessageEmpty":
            continue
        try:
            normalized.append(normalize_message(raw, raw_format=RAW_FORMAT_TELETHON))
        except MessageNormalizationError:
            skipped += 1
    return normalized, skipped


async def collect_channel(
    *,
    db: Database,
    client: MessageClient,
    channel_id: int,
    run_id: str,
    account_key: str | None,
    config: CollectionConfig,
    should_abort: Callable[[], bool] = lambda: False,
    clock: Callable[[], datetime] = utc_now,
) -> ChannelCollectionResult:
    """Fetch new messages and perform due re-checks for one channel.

    ``ChannelPrivateError`` and ``FloodWaitError`` are recorded in the run log
    and re-raised, so the caller keeps its account handling.
    """
    started = clock()
    channel_store.ensure_channel(db, channel_id, started)
    watermark_before = channel_store.get_watermark(db, channel_id)
    run_row = start_channel(
        db,
        run_id,
        channel_id,
        account_key=account_key,
        started_at=started,
        watermark_before=watermark_before,
    )
    result = ChannelCollectionResult(
        channel_id=channel_id,
        status="running",
        stop_reason=None,
        watermark_before=watermark_before,
        watermark_after=watermark_before,
    )
    try:
        entity = await client.get_entity(channel_id)
        channel_store.update_profile(
            db,
            channel_id,
            username=getattr(entity, "username", None),
            title=getattr(entity, "title", None),
        )
        channel_profile = (
            profile_from_entity(entity) if config.collect_profiles else None
        )
        if channel_profile is not None:
            _store_profiles(db, [channel_profile], run_id, clock(), result)
        observed_ids = await _fetch_new(
            db,
            client,
            entity,
            channel_id,
            run_id,
            config,
            watermark_before,
            should_abort,
            clock,
            result,
        )
        if result.stop_reason != "aborted":
            await _recheck(
                db,
                client,
                entity,
                channel_id,
                run_id,
                config,
                observed_ids,
                clock,
                result,
            )
    except ChannelPrivateError as exc:
        channel_store.set_accessible(db, channel_id, False, clock())
        _finish(db, run_row, result, "private", clock(), type(exc).__name__, str(exc))
        raise
    except FloodWaitError as exc:
        _finish(
            db, run_row, result, "flood_wait", clock(), type(exc).__name__, str(exc)
        )
        raise
    except asyncio.CancelledError:
        result.stop_reason = "aborted"
        _finish(db, run_row, result, "aborted", clock(), "CancelledError", None)
        raise
    except Exception as exc:
        _finish(db, run_row, result, "failed", clock(), type(exc).__name__, str(exc))
        raise

    finished = clock()
    channel_store.mark_scraped(db, channel_id, finished)
    status = "aborted" if result.stop_reason == "aborted" else "completed"
    if status == "completed":
        result.watermark_after = max(watermark_before, result.watermark_after)
        channel_store.set_watermark(db, channel_id, result.watermark_after)
    else:
        result.watermark_after = watermark_before
    _finish(db, run_row, result, status, finished, None, None)
    return result


def _finish(
    db: Database,
    run_row: int,
    result: ChannelCollectionResult,
    status: str,
    finished: datetime,
    error_type: str | None,
    error_message: str | None,
) -> None:
    result.status = status
    finish_channel(
        db,
        run_row,
        status=status,
        finished_at=finished,
        stats=result.stats,
        watermark_after=(
            result.watermark_after if status == "completed" else result.watermark_before
        ),
        stop_reason=result.stop_reason,
        error_type=error_type,
        error_message=error_message,
    )


async def _fetch_new(
    db: Database,
    client: MessageClient,
    entity: Any,
    channel_id: int,
    run_id: str,
    config: CollectionConfig,
    watermark: int,
    should_abort: Callable[[], bool],
    clock: Callable[[], datetime],
    result: ChannelCollectionResult,
) -> set[int]:
    """Page backwards from the newest message; persist every batch immediately."""
    min_id = 0 if config.force_full else watermark
    lower: datetime | None = None
    upper: datetime | None = None
    if config.start_date is not None:
        lower = day_bounds_utc(config.start_date, config.date_bounds_timezone)[0]
    if config.end_date is not None:
        upper = day_bounds_utc(config.end_date, config.date_bounds_timezone)[1]
    observed: set[int] = set()
    offset_id = 0
    fetched = 0
    max_seen = 0
    while True:
        if should_abort():
            result.stop_reason = "aborted"
            break
        batch = await client.get_messages(
            entity,
            limit=config.batch_size,
            offset_date=upper,
            offset_id=offset_id,
            min_id=min_id,
        )
        scraped_at = clock()
        if not batch:
            result.stop_reason = "exhausted"
            break
        messages = list(batch)
        offset_id = int(messages[-1].id)
        reached_lower = False
        if lower is not None:
            kept = [
                m for m in messages if m.date is None or ensure_utc(m.date) >= lower
            ]
            reached_lower = len(kept) < len(messages)
            messages = kept
        if config.max_messages:
            messages = messages[: max(config.max_messages - fetched, 0)]
        normalized, skipped = _normalize_batch(messages)
        result.skipped += skipped
        if normalized:
            result.stats.merge(
                record_observations(
                    db, channel_id, normalized, run_id=run_id, observed_at=scraped_at
                )
            )
        if config.collect_profiles:
            _store_profiles(
                db, profiles_from_messages(messages), run_id, scraped_at, result
            )
        for message in messages:
            observed.add(int(message.id))
            max_seen = max(max_seen, int(message.id))
        fetched += len(messages)
        if reached_lower:
            result.stop_reason = "start_date"
            break
        if config.max_messages and fetched >= config.max_messages:
            result.stop_reason = "max_messages"
            break
    result.watermark_after = max(watermark, max_seen)
    return observed


async def _recheck(
    db: Database,
    client: MessageClient,
    entity: Any,
    channel_id: int,
    run_id: str,
    config: CollectionConfig,
    already_observed: set[int],
    clock: Callable[[], datetime],
    result: ChannelCollectionResult,
) -> None:
    """Re-request stored messages by ID: engagement snapshots, edits, deletions."""
    if config.full_recheck:
        candidates = known_message_ids(db, channel_id)
    else:
        candidates = due_rechecks(
            db,
            channel_id,
            now=clock(),
            schedule_days=config.recheck_days,
            limit=config.max_rechecks_per_channel + len(already_observed),
        )
    ids = [
        message_id for message_id in candidates if message_id not in already_observed
    ]
    if config.max_rechecks_per_channel:
        ids = ids[: config.max_rechecks_per_channel]
    for start in range(0, len(ids), TELEGRAM_IDS_PER_REQUEST):
        chunk = ids[start : start + TELEGRAM_IDS_PER_REQUEST]
        response = await client.get_messages(entity, ids=chunk)
        observed_at = clock()
        returned = list(response) if isinstance(response, (list, tuple)) else [response]
        found: list[Any] = []
        missing: list[int] = []
        for message_id, message in zip(
            chunk, returned + [None] * (len(chunk) - len(returned))
        ):
            if message is None or tl_kind(_as_dict(message)) == "MessageEmpty":
                missing.append(message_id)
            else:
                found.append(message)
        normalized, skipped = _normalize_batch(found)
        result.skipped += skipped
        if normalized:
            result.stats.merge(
                record_observations(
                    db,
                    channel_id,
                    normalized,
                    run_id=run_id,
                    observed_at=observed_at,
                    recheck=True,
                )
            )
        if config.collect_profiles:
            _store_profiles(
                db, profiles_from_messages(found), run_id, observed_at, result
            )
        if missing:
            result.stats.deleted += record_missing(
                db, channel_id, missing, run_id=run_id, observed_at=observed_at
            )


def _store_profiles(
    db: Database,
    profiles: list[PeerProfile],
    run_id: str,
    observed_at: datetime,
    result: ChannelCollectionResult,
) -> None:
    if not profiles:
        return
    stats = record_profiles(db, profiles, run_id=run_id, observed_at=observed_at)
    result.stats.profiles_new += stats.new
    result.stats.profiles_changed += stats.changed


def _as_dict(message: Any) -> Any:
    return message.to_dict() if hasattr(message, "to_dict") else message
