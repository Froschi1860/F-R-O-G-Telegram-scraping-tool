"""Monitoring while FROG is closed: one collection cycle per background run.

The GUI saves a *background job* (channels, interval, end date, measurement
settings) and registers a Windows scheduled task. At every interval Windows
starts ``F-R-O-G.exe --background-run`` without a window. That process:

1. takes the installation's run lock (if the GUI is collecting right now, the
   run is skipped and logged; the next interval tries again),
2. picks the first saved account that is logged in and not in a flood wait,
3. collects every channel once (new messages, re-checks, comments, ... as set
   in the job) into the same database, as one provenance run with
   ``mode = "background"``,
4. writes one line to ``AppData/background.log`` and exits.

Nothing runs between intervals, so no program stays open in the background.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from telethon.errors import FloodWaitError

from frog import app_paths
from frog.auth.accounts import Account, load_accounts
from frog.auth.secrets import SecretStore
from frog.collection.collector import CollectionConfig
from frog.collection.monitor import run_monitor_cycle
from frog.collection.pseudonymize import Pseudonymizer
from frog.collection.resolve import resolve_refs
from frog.collection.timeutil import utc_now
from frog.run_lock import RunLock
from frog.storage.database import Database

LOG_LINES_KEPT = 2000
MIN_INTERVAL_MINUTES = 15
MAX_FLOOD_WAIT_IN_RUN_S = 120


class BackgroundJobError(ValueError):
    """Invalid background job settings."""


@dataclass(frozen=True)
class BackgroundJob:
    refs: tuple[str, ...]
    interval_minutes: int
    until: date | None = None
    wake_to_run: bool = False
    settings: dict[str, Any] = field(default_factory=dict)  # measurement settings
    created_at: str = ""

    def __post_init__(self) -> None:
        if not self.refs:
            raise BackgroundJobError("no channels given")
        if self.interval_minutes < MIN_INTERVAL_MINUTES:
            raise BackgroundJobError(
                f"the interval must be at least {MIN_INTERVAL_MINUTES} minutes"
            )
        if self.interval_minutes > 31 * 24 * 60:
            raise BackgroundJobError("the interval must be at most 31 days")

    def config(self, media_dir: str) -> CollectionConfig:
        return CollectionConfig.from_legacy_cfg(
            {**self.settings, "media_dir": media_dir}
        )

    def to_json(self) -> str:
        data = asdict(self)
        data["refs"] = list(self.refs)
        data["until"] = self.until.isoformat() if self.until else None
        return json.dumps(data, indent=2, sort_keys=True, default=str)

    @classmethod
    def from_json(cls, text: str) -> BackgroundJob:
        data = json.loads(text)
        return cls(
            refs=tuple(data["refs"]),
            interval_minutes=int(data["interval_minutes"]),
            until=date.fromisoformat(data["until"]) if data.get("until") else None,
            wake_to_run=bool(data.get("wake_to_run", False)),
            settings=dict(data.get("settings", {})),
            created_at=str(data.get("created_at", "")),
        )


def save_job(job: BackgroundJob, path: str = app_paths.background_job_path) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".part"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(job.to_json())
    os.replace(temporary, path)


def load_job(path: str = app_paths.background_job_path) -> BackgroundJob | None:
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return BackgroundJob.from_json(handle.read())


def delete_job(path: str = app_paths.background_job_path) -> None:
    if os.path.exists(path):
        os.remove(path)


def append_log(line: str, path: str = app_paths.background_log_path) -> None:
    """Keep a short, human-readable history (newest lines at the end)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines: list[str] = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    lines.append(f"{utc_now():%Y-%m-%d %H:%M:%S} UTC  {line}")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines[-LOG_LINES_KEPT:]) + "\n")


def read_log(path: str = app_paths.background_log_path, lines: int = 50) -> list[str]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return handle.read().splitlines()[-lines:]


def _load_state(path: str) -> dict[str, str]:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        data: dict[str, str] = json.load(handle)
    return data


def _save_state(path: str, state: dict[str, str]) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)


@dataclass
class BackgroundOutcome:
    status: str  # completed | completed_with_errors | skipped | stopped | failed
    message: str
    run_id: str | None = None
    new_messages: int = 0


ClientFactory = Callable[[Account, str], Any]


def _telethon_client(account: Account, auth_dir: str) -> Any:
    from telethon import TelegramClient

    return TelegramClient(
        account.session_path(auth_dir), account.api_id, account.api_hash
    )


async def _run(
    job: BackgroundJob,
    *,
    db: Database,
    accounts: list[Account],
    client_factory: ClientFactory,
    auth_dir: str,
    media_dir: str,
    state_path: str,
    pseudonymizer: Pseudonymizer | None,
    now: datetime,
) -> BackgroundOutcome:
    state = _load_state(state_path)
    tried: list[str] = []
    for account in accounts:
        local_flood = state.get(account.phone)
        flood_until = account.flood_wait_until
        if local_flood:
            parsed = datetime.fromisoformat(local_flood)
            flood_until = max(flood_until, parsed) if flood_until else parsed
        if flood_until is not None and flood_until.replace(tzinfo=None) > now.replace(
            tzinfo=None
        ):
            tried.append(
                f"{account.phone}: flood wait until {flood_until:%Y-%m-%d %H:%M}"
            )
            continue
        if not os.path.exists(account.session_path(auth_dir)):
            tried.append(f"{account.phone}: not logged in")
            continue
        client = client_factory(account, auth_dir)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                tried.append(f"{account.phone}: not logged in")
                continue
            account_key = (
                pseudonymizer.account(account.phone) if pseudonymizer else None
            )
            channel_ids = await resolve_refs(db, client, job.refs)
            if not channel_ids:
                return BackgroundOutcome(
                    "failed", "none of the channels could be resolved"
                )
            report = await run_monitor_cycle(
                db=db,
                client=client,
                channel_ids=channel_ids,
                config=job.config(media_dir),
                account_key=account_key,
                seeds=list(job.refs),
                max_flood_wait_s=MAX_FLOOD_WAIT_IN_RUN_S,
                mode="background",
            )
        except FloodWaitError as exc:
            state[account.phone] = (now + timedelta(seconds=exc.seconds)).isoformat()
            _save_state(state_path, state)
            tried.append(f"{account.phone}: flood wait {exc.seconds} s")
            continue
        finally:
            if client.is_connected():
                await client.disconnect()
        for failure in report.failures.values():
            if failure.startswith("FloodWaitError"):
                seconds = int(failure.split(":")[1].split()[0])
                state[account.phone] = (now + timedelta(seconds=seconds)).isoformat()
                _save_state(state_path, state)
        status = "completed_with_errors" if report.failures else "completed"
        return BackgroundOutcome(
            status,
            f"{len(channel_ids)} channel(s), {report.new_messages} new messages, "
            f"{len(report.failures)} failed",
            report.run_id,
            report.new_messages,
        )
    detail = "; ".join(tried) or "no saved accounts"
    return BackgroundOutcome("skipped", f"no usable account ({detail})")


def run_background_cycle(
    *,
    job_path: str = app_paths.background_job_path,
    sqlite_path: str = app_paths.sqlite_path,
    credentials_path: str = app_paths.credentials_path,
    auth_dir: str = app_paths.auth_dir,
    media_dir: str = app_paths.media_dir,
    lock_path: str = app_paths.run_lock_path,
    state_path: str = app_paths.background_state_path,
    log_path: str = app_paths.background_log_path,
    key_path: str = app_paths.pseudonymization_key_path,
    secrets: SecretStore | None = None,
    client_factory: ClientFactory = _telethon_client,
    remove_task: Callable[[], None] = lambda: None,
    clock: Callable[[], datetime] = utc_now,
) -> BackgroundOutcome:
    """One background run; every outcome is written to the background log."""
    outcome = _cycle(
        job_path=job_path,
        sqlite_path=sqlite_path,
        credentials_path=credentials_path,
        auth_dir=auth_dir,
        media_dir=media_dir,
        lock_path=lock_path,
        state_path=state_path,
        key_path=key_path,
        secrets=secrets,
        client_factory=client_factory,
        remove_task=remove_task,
        clock=clock,
    )
    append_log(f"[{outcome.status}] {outcome.message}", log_path)
    return outcome


def _cycle(
    *,
    job_path: str,
    sqlite_path: str,
    credentials_path: str,
    auth_dir: str,
    media_dir: str,
    lock_path: str,
    state_path: str,
    key_path: str,
    secrets: SecretStore | None,
    client_factory: ClientFactory,
    remove_task: Callable[[], None],
    clock: Callable[[], datetime],
) -> BackgroundOutcome:
    try:
        job = load_job(job_path)
    except (ValueError, KeyError) as exc:
        return BackgroundOutcome("failed", f"background job file is invalid: {exc}")
    if job is None:
        remove_task()
        return BackgroundOutcome("stopped", "no background job saved; task removed")
    now = clock()
    if job.until is not None and now.date() > job.until:
        remove_task()
        delete_job(job_path)
        return BackgroundOutcome(
            "stopped", f"end date {job.until} reached; task removed"
        )
    lock = RunLock(lock_path)
    if not lock.acquire("background run"):
        return BackgroundOutcome(
            "skipped", f"FROG is collecting right now ({lock.describe_other()})"
        )
    db = Database(sqlite_path)
    try:
        accounts = load_accounts(credentials_path, secrets or SecretStore())
        pseudonymizer = (
            Pseudonymizer.load_or_create(key_path) if os.path.exists(key_path) else None
        )
        return asyncio.run(
            _run(
                job,
                db=db,
                accounts=accounts,
                client_factory=client_factory,
                auth_dir=auth_dir,
                media_dir=media_dir,
                state_path=state_path,
                pseudonymizer=pseudonymizer,
                now=now,
            )
        )
    except Exception as exc:  # logged; the next interval tries again
        return BackgroundOutcome("failed", f"{type(exc).__name__}: {exc}")
    finally:
        db.close()
        lock.release()


def main() -> int:
    """Entry point of ``F-R-O-G.exe --background-run``."""
    from frog.scheduler import default_scheduler

    scheduler = default_scheduler()
    outcome = run_background_cycle(
        remove_task=scheduler.delete if scheduler is not None else (lambda: None)
    )
    return 0 if outcome.status in ("completed", "skipped", "stopped") else 1
