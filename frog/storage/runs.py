"""Provenance: scrape runs, seeds, per-channel outcomes and methods summaries."""

from __future__ import annotations

import json
import platform
import sqlite3
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

import frog
from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database
from frog.storage.messages import IngestStats
from frog.storage.quality import channel_quality, quality_markdown

RUN_TYPES = frozenset({"scrape", "recheck", "legacy_import"})
RUN_FINAL_STATUSES = frozenset(
    {"completed", "completed_with_errors", "aborted", "failed"}
)
CHANNEL_STATUSES = frozenset(
    {"running", "completed", "aborted", "private", "flood_wait", "failed"}
)

_REPO_ROOT = Path(frog.__file__).resolve().parent.parent


def _json_default(value: object) -> object:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def _built_commit() -> str | None:
    """Commit baked into a PyInstaller executable by ``build.py`` (if any)."""
    try:
        from frog import _build_info  # type: ignore[attr-defined]
    except ImportError:
        return None
    commit = getattr(_build_info, "GIT_COMMIT", None)
    if not isinstance(commit, str) or not commit:
        return None
    return commit + ("-dirty" if getattr(_build_info, "GIT_DIRTY", False) else "")


def _git_commit(root: Path = _REPO_ROOT) -> str | None:
    """Commit of the running code: baked-in build info, else the checkout."""
    built = _built_commit()
    if built is not None:
        return built
    git_dir = root / ".git"
    head = git_dir / "HEAD"
    try:
        content = head.read_text(encoding="ascii").strip()
    except OSError:
        return None
    if not content.startswith("ref:"):
        return content or None
    ref = content.split(":", 1)[1].strip()
    ref_file = git_dir / ref
    try:
        return ref_file.read_text(encoding="ascii").strip() or None
    except OSError:
        pass
    try:
        for line in (git_dir / "packed-refs").read_text(encoding="ascii").splitlines():
            if line.endswith(" " + ref):
                return line.split(" ", 1)[0]
    except OSError:
        return None
    return None


def _package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def environment_info() -> dict[str, str | None]:
    """Software environment recorded with every run."""
    return {
        "tool_version": frog.__version__,
        "git_commit": _git_commit(),
        "python_version": platform.python_version(),
        "telethon_version": _package_version("telethon"),
        "sqlite_version": sqlite3.sqlite_version,
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "frozen_executable": "yes" if getattr(sys, "frozen", False) else "no",
    }


def start_run(
    db: Database,
    *,
    run_type: str,
    config: Mapping[str, Any],
    seeds: Sequence[str] = (),
    accounts: Sequence[str] = (),
    started_at: datetime | None = None,
    notes: str | None = None,
) -> str:
    """Open a run and return its ID (UUID4)."""
    if run_type not in RUN_TYPES:
        raise ValueError(f"unknown run type {run_type!r}")
    run_id = str(uuid.uuid4())
    started = to_utc_iso(started_at or utc_now())
    env = environment_info()
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO scrape_runs (run_id, run_type, status, started_at, tool_version, "
            "git_commit, python_version, telethon_version, sqlite_version, platform, "
            "config_json, accounts_json, notes) "
            "VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                run_type,
                started,
                env["tool_version"],
                env["git_commit"],
                env["python_version"],
                env["telethon_version"],
                env["sqlite_version"],
                f"{env['platform']}; frozen={env['frozen_executable']}",
                json.dumps(dict(config), sort_keys=True, default=_json_default),
                json.dumps(sorted(set(accounts))),
                notes,
            ),
        )
        _insert_seeds(conn, run_id, seeds, started)
    return run_id


def _insert_seeds(
    conn: sqlite3.Connection, run_id: str, seeds: Sequence[str], added_at: str
) -> None:
    offset = conn.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM scrape_run_seeds WHERE run_id = ?",
        (run_id,),
    ).fetchone()[0]
    conn.executemany(
        "INSERT INTO scrape_run_seeds (run_id, position, channel_ref, added_at) "
        "VALUES (?, ?, ?, ?)",
        [
            (run_id, offset + index, str(seed), added_at)
            for index, seed in enumerate(seeds)
        ],
    )


def add_seeds(
    db: Database, run_id: str, seeds: Sequence[str], added_at: datetime | None = None
) -> None:
    with db.transaction() as conn:
        _insert_seeds(conn, run_id, seeds, to_utc_iso(added_at or utc_now()))


def start_channel(
    db: Database,
    run_id: str,
    channel_id: int,
    *,
    account_key: str | None,
    started_at: datetime,
    watermark_before: int,
) -> int:
    with db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO scrape_run_channels (run_id, channel_id, account_key, started_at, "
            "status, watermark_before) VALUES (?, ?, ?, ?, 'running', ?)",
            (run_id, channel_id, account_key, to_utc_iso(started_at), watermark_before),
        )
        if cursor.lastrowid is None:
            raise sqlite3.DatabaseError("could not create run channel row")
        return int(cursor.lastrowid)


def finish_channel(
    db: Database,
    row_id: int,
    *,
    status: str,
    finished_at: datetime,
    stats: IngestStats,
    watermark_after: int | None,
    stop_reason: str | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
    skipped_steps: dict[str, str] | None = None,
) -> None:
    if status not in CHANNEL_STATUSES or status == "running":
        raise ValueError(f"invalid final channel status {status!r}")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE scrape_run_channels SET status = ?, finished_at = ?, stop_reason = ?, "
            "watermark_after = ?, new_messages = ?, refetched_messages = ?, "
            "rechecked_messages = ?, edited_messages = ?, deleted_messages = ?, "
            "reappeared_messages = ?, moderation_changes = ?, profiles_new = ?, "
            "profiles_changed = ?, expired_messages = ?, media_downloaded = ?, "
            "comments_new = ?, comment_threads = ?, comments_rechecked = ?, "
            "comments_deleted = ?, channel_snapshot = ?, skipped_steps_json = ?, "
            "error_type = ?, error_message = ? WHERE id = ?",
            (
                status,
                to_utc_iso(finished_at),
                stop_reason,
                watermark_after,
                stats.new,
                stats.refetched,
                stats.rechecked,
                stats.edited,
                stats.deleted,
                stats.reappeared,
                stats.moderation_changes,
                stats.profiles_new,
                stats.profiles_changed,
                stats.expired,
                stats.media_downloaded,
                stats.comments_new,
                stats.comment_threads,
                stats.comments_rechecked,
                stats.comments_deleted,
                stats.channel_snapshot,
                json.dumps(skipped_steps, sort_keys=True) if skipped_steps else None,
                error_type,
                error_message,
                row_id,
            ),
        )


def finish_run(
    db: Database, run_id: str, *, status: str, finished_at: datetime | None = None
) -> bool:
    """Close a running run. Returns ``False`` if it was already closed (idempotent)."""
    if status not in RUN_FINAL_STATUSES:
        raise ValueError(f"invalid final run status {status!r}")
    with db.transaction() as conn:
        cursor = conn.execute(
            "UPDATE scrape_runs SET status = ?, finished_at = ? "
            "WHERE run_id = ? AND status = 'running'",
            (status, to_utc_iso(finished_at or utc_now()), run_id),
        )
        return cursor.rowcount > 0


@dataclass(frozen=True)
class RunSummary:
    run: dict[str, Any]
    seeds: tuple[str, ...]
    channels_attempted: int
    channel_status_counts: dict[str, int]
    totals: dict[str, int]


def run_summary(db: Database, run_id: str) -> RunSummary:
    conn = db.connection()
    run_row = conn.execute(
        "SELECT * FROM scrape_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if run_row is None:
        raise KeyError(run_id)
    seeds = tuple(
        row["channel_ref"]
        for row in conn.execute(
            "SELECT channel_ref FROM scrape_run_seeds WHERE run_id = ? ORDER BY position",
            (run_id,),
        )
    )
    status_counts = {
        str(row["status"]): int(row["n"])
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM scrape_run_channels WHERE run_id = ? "
            "GROUP BY status ORDER BY status",
            (run_id,),
        )
    }
    total_row = conn.execute(
        "SELECT COUNT(DISTINCT channel_id) AS channels, "
        "COALESCE(SUM(new_messages), 0) AS new_messages, "
        "COALESCE(SUM(refetched_messages), 0) AS refetched_messages, "
        "COALESCE(SUM(rechecked_messages), 0) AS rechecked_messages, "
        "COALESCE(SUM(edited_messages), 0) AS edited_messages, "
        "COALESCE(SUM(deleted_messages), 0) AS deleted_messages, "
        "COALESCE(SUM(reappeared_messages), 0) AS reappeared_messages, "
        "COALESCE(SUM(moderation_changes), 0) AS moderation_changes, "
        "COALESCE(SUM(profiles_new), 0) AS profiles_new, "
        "COALESCE(SUM(profiles_changed), 0) AS profiles_changed, "
        "COALESCE(SUM(expired_messages), 0) AS expired_messages, "
        "COALESCE(SUM(media_downloaded), 0) AS media_downloaded, "
        "COALESCE(SUM(comments_new), 0) AS comments_new, "
        "COALESCE(SUM(comment_threads), 0) AS comment_threads, "
        "COALESCE(SUM(comments_rechecked), 0) AS comments_rechecked, "
        "COALESCE(SUM(comments_deleted), 0) AS comments_deleted, "
        "COALESCE(SUM(channel_snapshot), 0) AS channel_snapshots "
        "FROM scrape_run_channels WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    totals = {key: int(total_row[key]) for key in total_row.keys() if key != "channels"}
    return RunSummary(
        run=dict(run_row),
        seeds=seeds,
        channels_attempted=int(total_row["channels"]),
        channel_status_counts=status_counts,
        totals=totals,
    )


def _baustein2_methods(config: dict[str, Any], totals: dict[str, int]) -> list[str]:
    """Methods sentences for channel snapshots and comments (only if used)."""
    lines: list[str] = []
    if config.get("collect_channel_stats"):
        lines += [
            (
                "Channel-level metadata (subscriber count, linked discussion group, "
                "reaction settings, slow mode, description) were requested once per "
                "channel and run (`channels.getFullChannel`), yielding "
                f"{totals['channel_snapshots']} time-stamped snapshot(s)."
            ),
            "",
        ]
    if config.get("collect_comments"):
        limit = int(config.get("comments_max_per_thread") or 0)
        lines += [
            (
                "Comments were collected from the discussion groups linked to the "
                "channels (`messages.getReplies`) for posts whose reported comment "
                "count was greater than zero and whose latest comment had not yet "
                "been stored, at most "
                f"{config.get('comments_max_posts')} thread(s) per channel and run"
                + (
                    f" and the newest {limit} comments per thread"
                    if limit
                    else " with all comments per thread"
                )
                + ". New comments are therefore found when a post is fetched or "
                "re-checked, i.e. on the same schedule as engagement snapshots. "
                f"In total, {totals['comments_new']} new comments in "
                f"{totals['comment_threads']} thread(s) were stored"
                + (
                    f"; {totals['comments_rechecked']} stored comments were "
                    f"re-checked by ID and {totals['comments_deleted']} deletions "
                    "or expiries of comments were detected"
                    if config.get("recheck_comments")
                    else ""
                )
                + ". Commenters' profiles were stored as for message senders."
            ),
            "",
        ]
    return lines


def methods_summary(db: Database, run_id: str) -> str:
    """Draft of a methods paragraph (English, Markdown) generated from provenance.

    Researchers must review and adapt it; it reports what FROG logged, not
    the study design.
    """
    summary = run_summary(db, run_id)
    run = summary.run
    config = json.loads(run["config_json"])
    accounts = json.loads(run["accounts_json"])
    status_text = (
        ", ".join(
            f"{count} {status}"
            for status, count in summary.channel_status_counts.items()
        )
        or "none"
    )
    lines = [
        f"### Data collection (run `{run_id}`)",
        "",
        (
            f"Data were collected with F-R-O-G {run['tool_version']}"
            + (f" (commit {run['git_commit'][:10]})" if run["git_commit"] else "")
            + f", using Telethon {run['telethon_version'] or 'n/a'} on Python "
            f"{run['python_version']} ({run['platform']}). The run of type "
            f"`{run['run_type']}` started at {run['started_at']} and ended at "
            f"{run['finished_at'] or 'n/a'} (UTC) with status `{run['status']}`."
        ),
        "",
        (
            f"The seed list comprised {len(summary.seeds)} channel reference(s); "
            f"{summary.channels_attempted} channel(s) were processed ({status_text}) "
            f"by {len(accounts)} collecting account(s)."
        ),
        "",
        (
            f"In total, {summary.totals['new_messages']} new messages were stored, "
            f"{summary.totals['refetched_messages']} known messages were re-fetched and "
            f"{summary.totals['rechecked_messages']} were re-checked by ID; "
            f"{summary.totals['edited_messages']} edits, "
            f"{summary.totals['deleted_messages']} deletions, "
            f"{summary.totals['expired_messages']} expiries of self-destructing "
            "messages and "
            f"{summary.totals['moderation_changes']} changes in platform moderation "
            "state were detected. Profiles of users, groups and channels delivered "
            "by Telegram together with the messages were stored without additional "
            f"requests ({summary.totals['profiles_new']} new profiles, "
            f"{summary.totals['profiles_changed']} profile changes)."
        ),
        "",
        (
            "Engagement metrics (views, forwards, replies, reactions) were stored as "
            "time-stamped snapshots together with each message's age at observation; "
            "re-check thresholds were "
            f"{config.get('recheck_hours', 'n/a')} hours after publication. All timestamps "
            "are stored in UTC. Identifiers were stored as delivered by Telegram; "
            "whether and how a published dataset was pseudonymised is documented in "
            "the manifest of the respective export."
        ),
        "",
        *_baustein2_methods(config, summary.totals),
        quality_markdown(
            channel_quality(
                db,
                [
                    int(row[0])
                    for row in db.connection().execute(
                        "SELECT DISTINCT channel_id FROM scrape_run_channels "
                        "WHERE run_id = ?",
                        (run_id,),
                    )
                ],
            )
        ),
        "",
        "Collection configuration:",
        "",
        "```json",
        json.dumps(config, indent=2, sort_keys=True),
        "```",
    ]
    return "\n".join(lines)
