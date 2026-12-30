"""Live progress of a scraper job, for the GUI.

The numbers come from the collector itself (every stored batch, every
re-check chunk) and are kept in memory only. The authoritative record of a
run stays in the SQLite tables ``scrape_runs`` and ``scrape_run_channels``.
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from typing import Any

from frog.collection.timeutil import to_utc_iso, utc_now

# Counters taken from the collector's IngestStats.
COUNTERS = (
    "new",
    "rechecked",
    "edited",
    "deleted",
    "expired",
    "media_downloaded",
    "comments_new",
)


@dataclass
class _Live:
    channel_id: int
    started_at: str
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(COUNTERS, 0))


@dataclass
class _Job:
    run_id: str | None
    mode: str
    started_at: str
    total_channels: int
    finished_at: str | None = None
    status: str = "running"
    channels_completed: int = 0
    channels_failed: int = 0
    channels_not_found: int = 0
    channels_aborted: int = 0
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(COUNTERS, 0))
    live: dict[str, _Live] = field(default_factory=dict)


class JobProgress:
    """Thread-safe counters for the current (or most recent) scraper job."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._job: _Job | None = None

    def start(self, run_id: str | None, total_channels: int, mode: str) -> None:
        with self._lock:
            self._job = _Job(
                run_id=run_id,
                mode=mode,
                started_at=to_utc_iso(utc_now()),
                total_channels=total_channels,
            )

    def add_channels(self, count: int) -> None:
        """Channels added to a running job ("Add to running scraper")."""
        with self._lock:
            if self._job is not None and self._job.status == "running":
                self._job.total_channels += count

    def channel_started(self, worker: str, channel_id: int) -> None:
        with self._lock:
            if self._job is not None:
                self._job.live[worker] = _Live(channel_id, to_utc_iso(utc_now()))

    def channel_update(self, worker: str, stats: Any) -> None:
        """Running totals of the channel a worker is collecting right now."""
        with self._lock:
            if self._job is None or worker not in self._job.live:
                return
            live = self._job.live[worker]
            for name in COUNTERS:
                live.counts[name] = int(getattr(stats, name, 0))

    def channel_finished(self, worker: str, outcome: str, stats: Any = None) -> None:
        """outcome: completed | failed | aborted | not_found."""
        with self._lock:
            job = self._job
            if job is None:
                return
            if stats is not None:
                self._job.live.setdefault(worker, _Live(0, job.started_at))
                for name in COUNTERS:
                    job.live[worker].counts[name] = int(getattr(stats, name, 0))
            live = job.live.pop(worker, None)
            if live is not None:
                for name in COUNTERS:
                    job.counts[name] += live.counts[name]
            attribute = f"channels_{outcome}"
            setattr(job, attribute, getattr(job, attribute) + 1)

    def finish(self, status: str) -> None:
        with self._lock:
            if self._job is None or self._job.status != "running":
                return
            for live in self._job.live.values():
                for name in COUNTERS:
                    self._job.counts[name] += live.counts[name]
            self._job.live.clear()
            self._job.status = status
            self._job.finished_at = to_utc_iso(utc_now())

    def snapshot(self) -> dict[str, Any] | None:
        """Plain dict for the API; totals include channels still in progress."""
        with self._lock:
            if self._job is None:
                return None
            job = self._job
            data = asdict(job)
            totals = dict(job.counts)
            for live in job.live.values():
                for name in COUNTERS:
                    totals[name] += live.counts[name]
            data["totals"] = totals
            data["channels_done"] = (
                job.channels_completed
                + job.channels_failed
                + job.channels_not_found
                + job.channels_aborted
            )
            data["live"] = [
                {"worker": worker, **asdict(live)} for worker, live in job.live.items()
            ]
            return data
