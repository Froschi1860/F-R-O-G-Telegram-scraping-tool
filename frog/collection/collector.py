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
import hashlib
import mimetypes
from pathlib import Path
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Protocol

from telethon import errors as tg_errors
from telethon.errors import ChannelPrivateError, FloodWaitError, RPCError
from telethon.tl.functions.channels import GetFullChannelRequest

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
    DEFAULT_RECHECK_HOURS,
    IngestStats,
    due_rechecks,
    known_message_ids,
    record_missing,
    record_observations,
)
from frog.collection.media import MEDIA_CATEGORIES
from frog.storage.media import find_downloaded, pending_media, set_media_status
from frog.storage import comments as comment_store
from frog.storage.profiles import record_profiles
from frog.storage.runs import finish_channel, start_channel

TELEGRAM_IDS_PER_REQUEST = 100
DEFAULT_MEDIA_CATEGORIES: tuple[str, ...] = (
    "photo",
    "video",
    "video_note",
    "gif",
    "voice",
    "audio",
)

# Errors meaning the channel (or its username) no longer exists for us.
NOT_FOUND_ERRORS: tuple[type[BaseException], ...] = tuple(
    error
    for error in (
        getattr(tg_errors, "ChannelInvalidError", None),
        getattr(tg_errors, "UsernameNotOccupiedError", None),
        getattr(tg_errors, "UsernameInvalidError", None),
        getattr(tg_errors, "ChannelPublicGroupNaError", None),
    )
    if isinstance(error, type)
)


class MessageClient(Protocol):
    """The subset of ``telethon.TelegramClient`` used by the collector."""

    async def get_entity(self, entity: Any) -> Any: ...

    async def get_messages(self, entity: Any, *args: Any, **kwargs: Any) -> Any: ...

    async def download_media(self, message: Any, *args: Any, **kwargs: Any) -> Any: ...

    async def __call__(self, request: Any) -> Any: ...


@dataclass(frozen=True)
class CollectionConfig:
    batch_size: int = 100
    start_date: date | None = None
    end_date: date | None = None
    max_messages: int = 0
    force_full: bool = False
    recheck_hours: tuple[float, ...] = DEFAULT_RECHECK_HOURS
    full_recheck: bool = False
    max_rechecks_per_channel: int = 5000
    date_bounds_timezone: str = "UTC"
    collect_profiles: bool = True
    media_download: bool = False
    media_categories: tuple[str, ...] = DEFAULT_MEDIA_CATEGORIES
    media_max_mb: float = 20.0
    media_dir: str | None = None
    # Baustein 2
    collect_channel_stats: bool = True
    collect_comments: bool = False
    comments_max_posts: int = 100
    comments_max_per_thread: int = 0
    recheck_comments: bool = True

    def __post_init__(self) -> None:
        if not 1 <= self.batch_size <= TELEGRAM_IDS_PER_REQUEST:
            raise ValueError("batch_size must be between 1 and 100")
        if (
            self.max_messages < 0
            or self.max_rechecks_per_channel < 0
            or self.comments_max_per_thread < 0
        ):
            raise ValueError("limits must not be negative")
        if self.comments_max_posts < 1:
            raise ValueError("comments_max_posts must be at least 1")
        if any(hour <= 0 for hour in self.recheck_hours):
            raise ValueError("recheck_hours must be positive")
        unknown = set(self.media_categories) - MEDIA_CATEGORIES
        if unknown:
            raise ValueError(f"unknown media categories: {sorted(unknown)}")
        if self.media_max_mb <= 0:
            raise ValueError("media_max_mb must be positive")
        if self.media_download and not self.media_dir:
            raise ValueError("media_download needs a media_dir")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must not be after end_date")

    def to_json_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["start_date"] = self.start_date.isoformat() if self.start_date else None
        data["end_date"] = self.end_date.isoformat() if self.end_date else None
        data["recheck_hours"] = list(self.recheck_hours)
        data["media_categories"] = list(self.media_categories)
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
            recheck_hours=_recheck_hours(cfg),
            full_recheck=bool(cfg.get("full_recheck", False)),
            max_rechecks_per_channel=int(cfg.get("max_rechecks_per_channel", 5000)),
            date_bounds_timezone=str(cfg.get("date_bounds_timezone", "UTC")),
            collect_profiles=bool(cfg.get("collect_profiles", True)),
            media_download=bool(cfg.get("media_download", False)),
            media_categories=tuple(
                cfg.get("media_categories", DEFAULT_MEDIA_CATEGORIES)
            ),
            media_max_mb=float(cfg.get("media_max_mb", 20.0)),
            media_dir=cfg.get("media_dir"),
            collect_channel_stats=bool(cfg.get("collect_channel_stats", True)),
            collect_comments=bool(cfg.get("collect_comments", False)),
            comments_max_posts=int(cfg.get("comments_max_posts", 100)),
            comments_max_per_thread=int(cfg.get("comments_max_per_thread", 0)),
            recheck_comments=bool(cfg.get("recheck_comments", True)),
        )


def _recheck_hours(cfg: Mapping[str, Any]) -> tuple[float, ...]:
    if "recheck_hours" in cfg:
        return tuple(float(hour) for hour in cfg["recheck_hours"])
    if "recheck_days" in cfg:  # settings of the first Baustein-1 draft
        return tuple(float(day) * 24 for day in cfg["recheck_days"])
    return DEFAULT_RECHECK_HOURS


@dataclass
class ChannelCollectionResult:
    channel_id: int
    status: str
    stop_reason: str | None
    watermark_before: int
    watermark_after: int
    stats: IngestStats = field(default_factory=IngestStats)
    skipped: int = 0
    # Set when the user aborted at any stage (fetch, re-checks, media downloads).
    aborted: bool = False
    # Posts with comments seen in this run: post ID -> (discussion group,
    # ID of the latest comment or None, reported number of comments).
    comment_candidates: dict[int, tuple[int, int | None, int]] = field(
        default_factory=dict
    )
    # Why an optional step was skipped, e.g. {"channel_snapshot": "flood_wait 30s"}.
    skipped_steps: dict[str, str] = field(default_factory=dict)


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
    on_progress: Callable[[ChannelCollectionResult], None] = lambda result: None,
) -> ChannelCollectionResult:
    """Fetch new messages and perform due re-checks for one channel.

    ``on_progress`` is called with the running result after every stored batch
    and every re-check chunk (for live progress displays).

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
        if config.collect_channel_stats:
            await _snapshot_channel(
                db, client, entity, channel_id, run_id, config, clock, result
            )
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
            on_progress,
        )
        if not result.aborted:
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
                should_abort,
                on_progress,
            )
        if config.collect_comments and not result.aborted:
            await _collect_comments(
                db,
                client,
                entity,
                channel_id,
                run_id,
                config,
                should_abort,
                clock,
                result,
                on_progress,
            )
    except ChannelPrivateError as exc:
        channel_store.set_accessible(
            db,
            channel_id,
            False,
            clock(),
            reason="private",
            run_id=run_id,
            detail=type(exc).__name__,
        )
        _finish(db, run_row, result, "private", clock(), type(exc).__name__, str(exc))
        raise
    except NOT_FOUND_ERRORS as exc:
        channel_store.set_accessible(
            db,
            channel_id,
            False,
            clock(),
            reason="not_found",
            run_id=run_id,
            detail=type(exc).__name__,
        )
        _finish(db, run_row, result, "failed", clock(), type(exc).__name__, str(exc))
        raise
    except FloodWaitError as exc:
        _finish(
            db, run_row, result, "flood_wait", clock(), type(exc).__name__, str(exc)
        )
        raise
    except asyncio.CancelledError:
        result.stop_reason = "aborted"
        result.aborted = True
        _finish(db, run_row, result, "aborted", clock(), "CancelledError", None)
        raise
    except Exception as exc:
        _finish(db, run_row, result, "failed", clock(), type(exc).__name__, str(exc))
        raise

    finished = clock()
    channel_store.mark_scraped(db, channel_id, finished, run_id=run_id)
    status = "aborted" if result.aborted else "completed"
    # The watermark depends only on the fetch of new messages: an abort during
    # re-checks or media downloads leaves no gap in the message history.
    if result.stop_reason != "aborted":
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
            result.watermark_after
            if status in ("completed", "aborted") and result.stop_reason != "aborted"
            else result.watermark_before
        ),
        stop_reason=result.stop_reason,
        error_type=error_type,
        error_message=error_message,
        skipped_steps=result.skipped_steps or None,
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
    on_progress: Callable[[ChannelCollectionResult], None] = lambda result: None,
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
            result.aborted = True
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
        _note_comment_threads(result, messages)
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
        await _download_media(
            db, client, channel_id, messages, config, clock, result, should_abort
        )
        if result.aborted:
            for message in messages:
                observed.add(int(message.id))
                max_seen = max(max_seen, int(message.id))
            fetched += len(messages)
            # Older batches were not fetched yet: treat as aborted fetch (no gap).
            result.stop_reason = "aborted"
            break
        for message in messages:
            observed.add(int(message.id))
            max_seen = max(max_seen, int(message.id))
        fetched += len(messages)
        on_progress(result)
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
    should_abort: Callable[[], bool] = lambda: False,
    on_progress: Callable[[ChannelCollectionResult], None] = lambda result: None,
) -> None:
    """Re-request stored messages by ID: engagement snapshots, edits, deletions."""
    if config.full_recheck:
        candidates = known_message_ids(db, channel_id)
    else:
        candidates = due_rechecks(
            db,
            channel_id,
            now=clock(),
            schedule_hours=config.recheck_hours,
            limit=config.max_rechecks_per_channel + len(already_observed),
        )
    ids = [
        message_id for message_id in candidates if message_id not in already_observed
    ]
    if config.max_rechecks_per_channel:
        ids = ids[: config.max_rechecks_per_channel]
    for start in range(0, len(ids), TELEGRAM_IDS_PER_REQUEST):
        if should_abort():
            result.aborted = True
            return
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
        _note_comment_threads(result, found)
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
        await _download_media(
            db, client, channel_id, found, config, clock, result, should_abort
        )
        if missing:
            result.stats.merge(
                record_missing(
                    db, channel_id, missing, run_id=run_id, observed_at=observed_at
                )
            )
        on_progress(result)


async def _download_media(
    db: Database,
    client: MessageClient,
    channel_id: int,
    messages: Sequence[Any],
    config: CollectionConfig,
    clock: Callable[[], datetime],
    result: ChannelCollectionResult,
    should_abort: Callable[[], bool] = lambda: False,
) -> None:
    """Optional local copies of media files (opt-in, filtered by type and size).

    Files are stored once per content (``<media_dir>/<sha[:2]>/<sha256><ext>``);
    the same Telegram file in other messages or channels is not downloaded again.
    """
    if not config.media_download or config.media_dir is None:
        return
    root = Path(config.media_dir)
    limit = int(config.media_max_mb * 1024 * 1024)
    for message in messages:
        if should_abort():
            result.aborted = True
            return
        if message is None:
            continue
        message_id = int(message.id)
        media = pending_media(db, channel_id, message_id)
        if media is None:
            continue
        if media.category not in config.media_categories:
            set_media_status(db, channel_id, message_id, "skipped_type")
            continue
        if media.size_bytes is not None and media.size_bytes > limit:
            set_media_status(db, channel_id, message_id, "skipped_size")
            continue
        known = find_downloaded(db, media.tg_file_kind, media.tg_file_id)
        if known is not None:
            set_media_status(
                db,
                channel_id,
                message_id,
                "downloaded",
                at=clock(),
                sha256=known[0],
                local_path=known[1],
            )
            continue
        try:
            data = await client.download_media(message, file=bytes)
        except FloodWaitError:
            raise
        except Exception as exc:  # network, file reference expired, ...
            set_media_status(
                db,
                channel_id,
                message_id,
                "failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            continue
        if not isinstance(data, (bytes, bytearray)) or not data:
            set_media_status(db, channel_id, message_id, "unavailable")
            continue
        if len(data) > limit:
            set_media_status(db, channel_id, message_id, "skipped_size")
            continue
        digest = hashlib.sha256(data).hexdigest()
        extension = mimetypes.guess_extension(media.mime_type or "") or ".bin"
        relative = Path(digest[:2]) / f"{digest}{extension}"
        target = root / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(target.suffix + ".part")
            temporary.write_bytes(bytes(data))
            temporary.replace(target)
        set_media_status(
            db,
            channel_id,
            message_id,
            "downloaded",
            at=clock(),
            sha256=digest,
            local_path=relative.as_posix(),
        )
        result.stats.media_downloaded += 1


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


# Baustein 2: channel snapshots and comments ----------------------------------


async def _snapshot_channel(
    db: Database,
    client: MessageClient,
    entity: Any,
    channel_id: int,
    run_id: str,
    config: CollectionConfig,
    clock: Callable[[], datetime],
    result: ChannelCollectionResult,
) -> None:
    """One ``channels.getFullChannel`` per channel and run (subscribers etc.).

    Optional: a flood wait or another API error skips the snapshot and is
    noted in the run log, the collection of messages continues.
    """
    try:
        full = await client(GetFullChannelRequest(entity))
    except FloodWaitError as exc:
        result.skipped_steps["channel_snapshot"] = f"flood_wait {exc.seconds}s"
        return
    except RPCError as exc:
        result.skipped_steps["channel_snapshot"] = type(exc).__name__
        return
    full_chat = getattr(full, "full_chat", None)
    if full_chat is None:
        return
    data = full_chat.to_dict() if hasattr(full_chat, "to_dict") else dict(full_chat)
    observed = clock()
    comment_store.record_channel_snapshot(
        db, channel_id, data, observed_at=observed, run_id=run_id
    )
    result.stats.channel_snapshot += 1
    if config.collect_profiles:
        profiles = [
            profile
            for chat in getattr(full, "chats", None) or []
            if (profile := profile_from_entity(chat)) is not None
        ]
        _store_profiles(db, profiles, run_id, observed, result)


def _note_comment_threads(
    result: ChannelCollectionResult, messages: Sequence[Any]
) -> None:
    """Remember posts that have a comment thread with at least one comment."""
    for message in messages:
        replies = getattr(message, "replies", None)
        if message is None or replies is None or not getattr(replies, "comments", None):
            continue
        group = getattr(replies, "channel_id", None)
        count = int(getattr(replies, "replies", 0) or 0)
        if group is None or count <= 0:
            continue
        max_id = getattr(replies, "max_id", None)
        result.comment_candidates[int(message.id)] = (
            int(group),
            None if max_id is None else int(max_id),
            count,
        )


def _due_threads(
    db: Database, channel_id: int, result: ChannelCollectionResult, limit: int
) -> list[tuple[int, int, int | None, int]]:
    """Threads with comments not stored yet, newest posts first."""
    candidates = dict(result.comment_candidates)
    # Threads interrupted in an earlier run continue even if their post was
    # not fetched or re-checked in this run.
    for post_id, (group, count) in comment_store.interrupted_threads(
        db, channel_id
    ).items():
        candidates.setdefault(post_id, (group, None, count))
    states = comment_store.thread_states(db, channel_id, candidates)
    due: list[tuple[int, int, int | None, int]] = []
    for post_id, (group, max_id, count) in sorted(candidates.items(), reverse=True):
        state = states.get(post_id)
        if state is None:
            due.append((post_id, group, max_id, count))
        elif state.status == "unavailable" and state.replies_reported == count:
            continue
        elif max_id is not None and max_id > state.max_seen_id:
            due.append((post_id, group, max_id, count))
        elif max_id is None and count != state.replies_reported:
            due.append((post_id, group, max_id, count))
        elif state.status == "partial":
            due.append((post_id, group, max_id, count))
    return due[:limit]


async def _collect_comments(
    db: Database,
    client: MessageClient,
    entity: Any,
    channel_id: int,
    run_id: str,
    config: CollectionConfig,
    should_abort: Callable[[], bool],
    clock: Callable[[], datetime],
    result: ChannelCollectionResult,
    on_progress: Callable[[ChannelCollectionResult], None],
) -> None:
    """Fetch new comments of due threads, then re-check stored comments.

    Comments are paged newest first down to the thread's watermark
    (``max_seen_id``). As for channel posts, the watermark only advances when
    the thread was read completely or stopped at the configured per-thread
    limit, never after an abort or a flood wait.
    """
    fetched_by_group: dict[int, set[int]] = {}
    known_groups: set[int] = set()
    for post_id, group, _max_id, count in _due_threads(
        db, channel_id, result, config.comments_max_posts
    ):
        if should_abort():
            result.aborted = True
            return
        if group not in known_groups:
            channel_store.ensure_channel(db, group, clock())
            known_groups.add(group)
        state = comment_store.thread_states(db, channel_id, [post_id]).get(post_id)
        watermark = state.max_seen_id if state else 0
        top_id = state.discussion_top_id if state else None
        offset_id = 0
        max_seen = watermark
        fetched = 0
        status = "complete"
        try:
            while True:
                if should_abort():
                    result.aborted = True
                    status = "partial"
                    break
                batch = await client.get_messages(
                    entity,
                    limit=TELEGRAM_IDS_PER_REQUEST,
                    reply_to=post_id,
                    offset_id=offset_id,
                    min_id=watermark,
                )
                messages = [m for m in list(batch or []) if m is not None]
                if not messages:
                    break
                observed_at = clock()
                if config.comments_max_per_thread:
                    messages = messages[: config.comments_max_per_thread - fetched]
                normalized, skipped = _normalize_batch(messages)
                result.skipped += skipped
                if normalized:
                    stats = record_observations(
                        db, group, normalized, run_id=run_id, observed_at=observed_at
                    )
                    result.stats.comments_new += stats.new
                if config.collect_profiles:
                    _store_profiles(
                        db,
                        profiles_from_messages(messages),
                        run_id,
                        observed_at,
                        result,
                    )
                await _download_media(
                    db, client, group, messages, config, clock, result, should_abort
                )
                chat = getattr(messages[0], "chat", None)
                if chat is not None and getattr(chat, "id", None) == group:
                    channel_store.update_profile(
                        db,
                        group,
                        username=getattr(chat, "username", None),
                        title=getattr(chat, "title", None),
                    )
                for item in normalized:
                    if top_id is None:
                        top_id = item.reply_to_top_id or item.reply_to_msg_id
                for message in messages:
                    max_seen = max(max_seen, int(message.id))
                    fetched_by_group.setdefault(group, set()).add(int(message.id))
                fetched += len(messages)
                offset_id = min(int(message.id) for message in messages)
                on_progress(result)
                if result.aborted:
                    status = "partial"
                    break
                if config.comments_max_per_thread and (
                    fetched >= config.comments_max_per_thread
                ):
                    status = "limited"
                    break
        except FloodWaitError as exc:
            # Keep what was stored; the thread continues in the next run.
            _store_thread(
                db,
                channel_id,
                post_id,
                group,
                top_id,
                watermark,
                count,
                "partial",
                clock(),
                run_id,
            )
            result.skipped_steps["comments"] = f"flood_wait {exc.seconds}s"
            return
        except RPCError as exc:
            _store_thread(
                db,
                channel_id,
                post_id,
                group,
                top_id,
                watermark,
                count,
                "unavailable",
                clock(),
                run_id,
            )
            result.skipped_steps.setdefault("comments", type(exc).__name__)
            continue
        new_watermark = max_seen if status in ("complete", "limited") else watermark
        _store_thread(
            db,
            channel_id,
            post_id,
            group,
            top_id,
            new_watermark,
            count,
            status,
            clock(),
            run_id,
        )
        result.stats.comment_threads += 1
        if result.aborted:
            return
    if config.recheck_comments and not result.aborted:
        await _recheck_comments(
            db,
            client,
            channel_id,
            run_id,
            config,
            fetched_by_group,
            should_abort,
            clock,
            result,
            on_progress,
        )


def _store_thread(
    db: Database,
    channel_id: int,
    post_id: int,
    group: int,
    top_id: int | None,
    watermark: int,
    count: int,
    status: str,
    at: datetime,
    run_id: str,
) -> None:
    comment_store.record_thread(
        db,
        channel_id,
        post_id,
        discussion_channel_id=group,
        discussion_top_id=top_id,
        max_seen_id=watermark,
        replies_reported=count,
        status=status,
        fetched_at=at,
        run_id=run_id,
    )


async def _recheck_comments(
    db: Database,
    client: MessageClient,
    channel_id: int,
    run_id: str,
    config: CollectionConfig,
    fetched_by_group: dict[int, set[int]],
    should_abort: Callable[[], bool],
    clock: Callable[[], datetime],
    result: ChannelCollectionResult,
    on_progress: Callable[[ChannelCollectionResult], None],
) -> None:
    """Re-check stored comments on the engagement schedule (edits, deletions)."""
    for group in comment_store.discussion_groups(db, channel_id):
        if should_abort():
            result.aborted = True
            return
        try:
            group_entity = await client.get_entity(group)
        except FloodWaitError as exc:
            result.skipped_steps["comment_rechecks"] = f"flood_wait {exc.seconds}s"
            return
        except (RPCError, ValueError) as exc:
            result.skipped_steps["comment_rechecks"] = type(exc).__name__
            continue
        sub = ChannelCollectionResult(
            channel_id=group,
            status="running",
            stop_reason=None,
            watermark_before=0,
            watermark_after=0,
        )
        try:
            await _recheck(
                db,
                client,
                group_entity,
                group,
                run_id,
                config,
                fetched_by_group.get(group, set()),
                clock,
                sub,
                should_abort,
                lambda _sub: on_progress(result),
            )
        except FloodWaitError as exc:
            result.skipped_steps["comment_rechecks"] = f"flood_wait {exc.seconds}s"
            return
        finally:
            result.stats.comments_rechecked += sub.stats.rechecked
            result.stats.comments_deleted += sub.stats.deleted + sub.stats.expired
            result.stats.profiles_new += sub.stats.profiles_new
            result.stats.profiles_changed += sub.stats.profiles_changed
            result.stats.media_downloaded += sub.stats.media_downloaded
            result.skipped += sub.skipped
        if sub.aborted:
            result.aborted = True
            return
