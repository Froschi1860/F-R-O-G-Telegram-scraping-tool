"""Command line interface for headless use (servers, scheduled monitoring).

Examples::

    python -m frog monitor --db data/frog.sqlite3 --session data/frog \\
        --api-id 12345 --api-hash abc... --channels channels.txt --interval 30
    python -m frog export --db data/frog.sqlite3 --out exports --pseudonymize
    python -m frog quality --db data/frog.sqlite3
    python -m frog methods --db data/frog.sqlite3 --run <run_id>
    python -m frog import-legacy AppData/storage/f-r-o-g_data.db --db data/frog.sqlite3

The first ``monitor`` start asks interactively for phone number, login code
and, if set, the two-factor password (Telethon login); afterwards the session
file is reused. API ID and hash can also be given as environment variables
``FROG_API_ID`` and ``FROG_API_HASH``.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from frog.collection.collector import DEFAULT_MEDIA_CATEGORIES, CollectionConfig
from frog.collection.monitor import MonitorCycleReport, run_monitor
from frog.collection.pseudonymize import Pseudonymizer
from frog.collection.timeutil import utc_now
from frog.storage import channels as channel_store
from frog.storage.database import Database
from frog.storage.dataset_export import ExportOptionsError, export_dataset
from frog.storage.legacy_tinydb import import_legacy_tinydb
from frog.storage.messages import DEFAULT_RECHECK_HOURS
from frog.storage.privacy import KEY_MODES, ExportPrivacy, ExportPrivacyError
from frog.storage.quality import channel_quality
from frog.storage.runs import methods_summary


def _telethon_client(session: str, api_id: int, api_hash: str) -> Any:
    from telethon import TelegramClient

    return TelegramClient(session, api_id, api_hash)


# Replaced in tests by a fake client factory.
CLIENT_FACTORY: Callable[[str, int, str], Any] = _telethon_client


def _floats(text: str) -> tuple[float, ...]:
    return tuple(
        float(part) for part in text.replace(";", ",").split(",") if part.strip()
    )


def _read_refs(values: Sequence[str]) -> list[str]:
    refs: list[str] = []
    for value in values:
        path = Path(value)
        if path.is_file():
            content = path.read_text(encoding="utf-8").replace(",", " ")
            refs.extend(token for token in content.split() if token)
        else:
            refs.append(value)
    return list(dict.fromkeys(refs))


async def _resolve(db: Database, client: Any, refs: Sequence[str]) -> list[int]:
    channel_ids: list[int] = []
    for ref in refs:
        try:
            entity = await client.get_entity(
                int(ref) if ref.lstrip("-").isdigit() else ref
            )
        except Exception as exc:
            print(
                f"warning: cannot resolve {ref!r}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            continue
        channel_id = int(entity.id)
        now = utc_now()
        channel_store.ensure_channel(db, channel_id, now)
        channel_store.add_ref(db, channel_id, ref, now)
        if channel_store.get_mapping(db, ref) is None:
            channel_store.save_mapping(db, ref, channel_id, now)
        channel_ids.append(channel_id)
    return list(dict.fromkeys(channel_ids))


async def _monitor(args: argparse.Namespace) -> int:
    api_id = args.api_id or os.environ.get("FROG_API_ID")
    api_hash = args.api_hash or os.environ.get("FROG_API_HASH")
    if not api_id or not api_hash:
        print(
            "error: --api-id/--api-hash or FROG_API_ID/FROG_API_HASH required",
            file=sys.stderr,
        )
        return 2
    config = CollectionConfig(
        recheck_hours=args.recheck_hours,
        full_recheck=args.full_recheck,
        collect_profiles=not args.no_profiles,
        media_download=args.media_download,
        media_categories=tuple(args.media_types),
        media_max_mb=args.media_max_mb,
        media_dir=str(args.media_dir) if args.media_dir else None,
        collect_channel_stats=not args.no_channel_stats,
        collect_comments=args.comments,
        comments_max_posts=args.comments_max_posts,
        comments_max_per_thread=args.comments_max_per_thread,
        recheck_comments=not args.no_comment_rechecks,
    )
    refs = _read_refs(args.channels)
    if not refs:
        print("error: no channel references given", file=sys.stderr)
        return 2
    db = Database(args.db)
    client = CLIENT_FACTORY(str(args.session), int(api_id), str(api_hash))
    try:
        await client.start()
        me = await client.get_me()
        account_key = None
        if getattr(me, "phone", None):
            account_key = Pseudonymizer.load_or_create(args.key).account(str(me.phone))
        channel_ids = await _resolve(db, client, refs)
        if not channel_ids:
            print("error: none of the channels could be resolved", file=sys.stderr)
            return 1

        def report(cycle: MonitorCycleReport) -> None:
            print(
                f"{cycle.started_at:%Y-%m-%d %H:%M:%S} UTC  run {cycle.run_id}: "
                f"{cycle.new_messages} new messages, {len(cycle.failures)} failed channel(s)",
                flush=True,
            )

        await run_monitor(
            db=db,
            client=client,
            channel_ids=channel_ids,
            config=config,
            interval_minutes=args.interval,
            cycles=args.cycles,
            account_key=account_key,
            seeds=refs,
            on_cycle=report,
        )
    finally:
        await client.disconnect()
        db.close()
    return 0


def _export(args: argparse.Namespace) -> int:
    db = Database(args.db)
    try:
        privacy = ExportPrivacy.from_options(
            pseudonymize=args.pseudonymize,
            key_mode=args.key_mode,
            project_key_path=args.key,
        )
        args.out.mkdir(parents=True, exist_ok=True)
        report = export_dataset(
            db,
            args.out,
            privacy,
            include_reconstructions=args.include_reconstructions,
            redact_deleted=args.redact_deleted,
            parquet=args.parquet,
        )
    finally:
        db.close()
    print(f"Exported {sum(report.row_counts.values())} rows to {report.path}")
    return 0


def _quality(args: argparse.Namespace) -> int:
    db = Database(args.db)
    try:
        rows = [q.as_row() for q in channel_quality(db)]
    finally:
        db.close()
    if not rows:
        print("No channels in the database.")
        return 0
    target = (
        open(args.csv, "w", encoding="utf-8", newline="") if args.csv else sys.stdout
    )
    try:
        writer = csv.DictWriter(target, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    finally:
        if args.csv:
            target.close()
    return 0


def _methods(args: argparse.Namespace) -> int:
    db = Database(args.db)
    try:
        print(methods_summary(db, args.run))
    finally:
        db.close()
    return 0


def _import_legacy(args: argparse.Namespace) -> int:
    db = Database(args.db)
    try:
        report = import_legacy_tinydb(db, args.source)
    finally:
        db.close()
    if report.already_imported:
        print("Already imported.")
    else:
        print(f"Imported {report.messages} messages from {report.channels} channels.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m frog", description=__doc__.split("\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)

    monitor = sub.add_parser("monitor", help="collect channels repeatedly (headless)")
    monitor.add_argument("--db", type=Path, required=True)
    monitor.add_argument(
        "--session", type=Path, required=True, help="Telethon session file"
    )
    monitor.add_argument("--api-id", type=int)
    monitor.add_argument("--api-hash")
    monitor.add_argument(
        "--channels",
        nargs="+",
        required=True,
        help="references or .txt/.csv files with references",
    )
    monitor.add_argument(
        "--interval", type=float, default=30, help="minutes between cycles"
    )
    monitor.add_argument(
        "--cycles", type=int, help="stop after N cycles (default: endless)"
    )
    monitor.add_argument("--recheck-hours", type=_floats, default=DEFAULT_RECHECK_HOURS)
    monitor.add_argument("--full-recheck", action="store_true")
    monitor.add_argument("--no-profiles", action="store_true")
    monitor.add_argument("--media-download", action="store_true")
    monitor.add_argument("--media-dir", type=Path)
    monitor.add_argument(
        "--media-types", nargs="+", default=list(DEFAULT_MEDIA_CATEGORIES)
    )
    monitor.add_argument("--media-max-mb", type=float, default=20.0)
    monitor.add_argument(
        "--no-channel-stats",
        action="store_true",
        help="do not store channel details (subscribers etc.) on every run",
    )
    monitor.add_argument(
        "--comments",
        action="store_true",
        help="collect comments from linked discussion groups",
    )
    monitor.add_argument("--comments-max-posts", type=int, default=100)
    monitor.add_argument(
        "--comments-max-per-thread", type=int, default=0, help="0 = all comments"
    )
    monitor.add_argument("--no-comment-rechecks", action="store_true")
    monitor.add_argument(
        "--key",
        type=Path,
        default=Path("pseudonymization.key"),
        help="project key (labels the collecting account)",
    )
    monitor.set_defaults(handler=lambda a: asyncio.run(_monitor(a)))

    export = sub.add_parser("export", help="export the research dataset (CSV)")
    export.add_argument("--db", type=Path, required=True)
    export.add_argument("--out", type=Path, required=True)
    export.add_argument("--pseudonymize", action="store_true")
    export.add_argument("--key-mode", choices=sorted(KEY_MODES), default="project")
    export.add_argument("--key", type=Path, default=Path("pseudonymization.key"))
    export.add_argument("--include-reconstructions", action="store_true")
    export.add_argument("--redact-deleted", action="store_true")
    export.add_argument(
        "--parquet", action="store_true", help="also write typed Parquet files"
    )
    export.set_defaults(handler=_export)

    quality = sub.add_parser("quality", help="data-quality indicators per channel")
    quality.add_argument("--db", type=Path, required=True)
    quality.add_argument("--csv", type=Path)
    quality.set_defaults(handler=_quality)

    methods = sub.add_parser("methods", help="methods paragraph for one run")
    methods.add_argument("--db", type=Path, required=True)
    methods.add_argument("--run", required=True)
    methods.set_defaults(handler=_methods)

    legacy = sub.add_parser("import-legacy", help="import FROG v1.0 data")
    legacy.add_argument("source", type=Path)
    legacy.add_argument("--db", type=Path, required=True)
    legacy.set_defaults(handler=_import_legacy)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result: int = args.handler(args)
    except (ExportOptionsError, ExportPrivacyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return result
