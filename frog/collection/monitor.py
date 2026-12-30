"""Monitoring: collect a fixed set of channels repeatedly at a short interval.

Telegram messages are often deleted within hours. Only a message FROG has
seen can later be recognised as deleted, so continuous monitoring is the
main safeguard against deletion bias. Each cycle is one provenance run
(``config.mode = "monitor"``): new messages are fetched and the hour-based
re-checks (default 1 h, 6 h, 1 d, 7 d, 30 d) are performed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from telethon.errors import FloodWaitError

from frog.collection.collector import (
    ChannelCollectionResult,
    CollectionConfig,
    MessageClient,
    collect_channel,
)
from frog.collection.timeutil import utc_now
from frog.storage.database import Database
from frog.storage.runs import finish_run, start_run

Sleep = Callable[[float], Awaitable[None]]


@dataclass
class MonitorCycleReport:
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    results: list[ChannelCollectionResult] = field(default_factory=list)
    failures: dict[int, str] = field(default_factory=dict)

    @property
    def new_messages(self) -> int:
        return sum(result.stats.new for result in self.results)


async def run_monitor_cycle(
    *,
    db: Database,
    client: MessageClient,
    channel_ids: Sequence[int],
    config: CollectionConfig,
    account_key: str | None = None,
    seeds: Sequence[str] | None = None,
    max_flood_wait_s: float = 300,
    clock: Callable[[], datetime] = utc_now,
    sleep: Sleep = asyncio.sleep,
    should_stop: Callable[[], bool] = lambda: False,
    mode: str = "monitor",
) -> MonitorCycleReport:
    """Collect every channel once; one run in the provenance log.

    ``mode`` is recorded in the run configuration ("monitor" for the CLI and
    GUI monitoring, "background" for runs started by the Task Scheduler).
    """
    started = clock()
    run_id = start_run(
        db,
        run_type="scrape",
        config={**config.to_json_dict(), "mode": mode},
        seeds=list(seeds) if seeds is not None else [str(c) for c in channel_ids],
        accounts=[account_key] if account_key else [],
        started_at=started,
    )
    report = MonitorCycleReport(run_id=run_id, started_at=started)
    stopped = False
    for channel_id in channel_ids:
        if should_stop():
            stopped = True
            break
        try:
            report.results.append(
                await collect_channel(
                    db=db,
                    client=client,
                    channel_id=channel_id,
                    run_id=run_id,
                    account_key=account_key,
                    config=config,
                    should_abort=should_stop,
                    clock=clock,
                )
            )
        except FloodWaitError as exc:
            report.failures[channel_id] = f"FloodWaitError: {exc.seconds} s"
            if exc.seconds > max_flood_wait_s:
                break
            await sleep(float(exc.seconds))
        except Exception as exc:  # recorded per channel in scrape_run_channels
            report.failures[channel_id] = f"{type(exc).__name__}: {exc}"
    report.finished_at = clock()
    if stopped:
        status = "aborted"
    elif report.failures:
        status = "completed_with_errors"
    else:
        status = "completed"
    finish_run(db, run_id, status=status, finished_at=report.finished_at)
    return report


async def run_monitor(
    *,
    db: Database,
    client: MessageClient,
    channel_ids: Sequence[int],
    config: CollectionConfig,
    interval_minutes: float,
    cycles: int | None = None,
    account_key: str | None = None,
    seeds: Sequence[str] | None = None,
    clock: Callable[[], datetime] = utc_now,
    sleep: Sleep = asyncio.sleep,
    should_stop: Callable[[], bool] = lambda: False,
    on_cycle: Callable[[MonitorCycleReport], None] | None = None,
) -> list[MonitorCycleReport]:
    """Repeat :func:`run_monitor_cycle`; cycles start ``interval_minutes`` apart.

    If a cycle takes longer than the interval, the next one starts right away.
    """
    if interval_minutes <= 0:
        raise ValueError("interval_minutes must be positive")
    reports: list[MonitorCycleReport] = []
    while not should_stop():
        report = await run_monitor_cycle(
            db=db,
            client=client,
            channel_ids=channel_ids,
            config=config,
            account_key=account_key,
            seeds=seeds,
            clock=clock,
            sleep=sleep,
            should_stop=should_stop,
        )
        reports.append(report)
        if on_cycle is not None:
            on_cycle(report)
        if cycles is not None and len(reports) >= cycles:
            break
        finished = report.finished_at or clock()
        elapsed = (finished - report.started_at).total_seconds()
        await sleep(max(0.0, interval_minutes * 60 - elapsed))
    return reports
