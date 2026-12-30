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
from datetime import date
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from frog.collection.collector import DEFAULT_MEDIA_CATEGORIES, CollectionConfig
from frog.collection.monitor import MonitorCycleReport, run_monitor
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage.database import Database
from frog.storage.dataset_export import ExportOptionsError, export_dataset
from frog.storage.legacy_tinydb import import_legacy_tinydb
from frog.storage.messages import DEFAULT_RECHECK_HOURS
from frog.storage.privacy import KEY_MODES, ExportPrivacy, ExportPrivacyError
from frog.storage.dmp import StoragePaths, data_management_report, write_report
from frog.analysis.explore import ExploreError, ExploreOptions, export_overview
from frog.analysis.text_recipes import copy_recipes
from frog.analysis.diffusion import (
    DiffusionError,
    DiffusionOptions,
    build_cascades,
    export_diffusion,
)
from frog.analysis.networks import (
    NetworkError,
    NetworkOptions,
    build_network,
    export_network,
)
from frog.analysis.snowball import (
    SnowballError,
    SnowballRules,
    propose,
    save_wave,
    snowball_methods,
)
from frog.collection.resolve import resolve_refs
from frog.storage.quality import channel_quality
from frog.storage.retention import (
    ACTIONS,
    RetentionAction,
    RetentionError,
    resolve_user,
    run_retention,
)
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
    def warn(ref: str, exc: BaseException) -> None:
        print(
            f"warning: cannot resolve {ref!r}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )

    return await resolve_refs(db, client, refs, on_error=warn)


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


def _dmp(args: argparse.Namespace) -> int:
    db = Database(args.db)
    try:
        paths = StoragePaths(
            database=Path(args.db),
            media_dir=args.media_dir,
            pseudonymization_key=args.key,
        )
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            print(f"Written to {write_report(db, paths, args.out)}")
        else:
            print(data_management_report(db, paths))
    finally:
        db.close()
    return 0


def _retention(args: argparse.Namespace) -> int:
    db = Database(args.db)
    try:
        user_id = None
        if args.action == "erase_user":
            if not args.user:
                print("error: erase_user needs --user", file=sys.stderr)
                return 2
            user_id = resolve_user(db, args.user)
            if user_id is None:
                print(f"error: no stored user matches {args.user!r}", file=sys.stderr)
                return 2
        action = RetentionAction(
            kind=args.action,
            older_than_days=args.days,
            user_id=user_id,
            note=args.note,
        )
        apply = args.apply
        if apply and args.confirm != "DELETE":
            print("error: add --confirm DELETE to apply", file=sys.stderr)
            return 2
        result = run_retention(
            db,
            action,
            apply=apply,
            media_dir=args.media_dir,
            pseudonymizer=(
                Pseudonymizer.load_or_create(args.key) if args.key.exists() else None
            ),
        )
    finally:
        db.close()
    print("Applied:" if apply else "Preview (nothing changed; add --apply):")
    for label, count in result.counts.items():
        print(f"  {label}: {count}")
    if result.files_deleted:
        print(f"  files deleted: {result.files_deleted} ({result.bytes_freed} bytes)")
    return 0


def _snowball(args: argparse.Namespace) -> int:
    db = Database(args.db)
    try:
        if args.report:
            print(snowball_methods(db) or "No snowball waves saved yet.")
            return 0
        try:
            rules = SnowballRules(
                min_referring_chats=args.min_chats,
                min_messages=args.min_messages,
                max_candidates=args.max_candidates,
                edge_types=tuple(t.strip() for t in args.types.split(",") if t.strip()),
                date_from=args.date_from,
                date_to=args.date_to,
                include_unresolved=args.include_unresolved,
                include_rejected=args.include_rejected,
            )
        except SnowballError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        candidates = propose(db, rules)
        print(f"Rule: {rules.describe()}")
        for c in candidates:
            label = c.title or (f"@{c.username}" if c.username else c.node)
            print(
                f"  {c.node:>16}  {c.referring_chats:>3} chats  {c.messages:>5} msgs  "
                f"{label}"
            )
        if not candidates:
            print("No candidates meet this rule.")
            return 0
        if args.accept is None:
            print("Preview only. Save a wave with --accept all|none|<id,@name,...>.")
            return 0
        if args.accept == "all":
            accepted = [c.node for c in candidates]
        elif args.accept == "none":
            accepted = []
        else:
            accepted = [part.strip() for part in args.accept.split(",") if part.strip()]
        try:
            wave = save_wave(db, rules, candidates, accepted, note=args.note)
        except SnowballError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    finally:
        db.close()
    print(f"Wave {wave.wave_id} saved: {wave.accepted} accepted.")
    for reference in wave.references:
        print(reference)
    return 0


def _diffusion(args: argparse.Namespace) -> int:
    try:
        options = DiffusionOptions(
            date_from=args.date_from,
            date_to=args.date_to,
            min_size=args.min_size,
            include_self=args.include_self,
        )
    except DiffusionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    db = Database(args.db)
    try:
        diffusion = build_cascades(db, options)
        args.out.mkdir(parents=True, exist_ok=True)
        folder = export_diffusion(db, diffusion, args.out)
    finally:
        db.close()
    summary = diffusion.summary()
    print(
        f"{summary['cascades']} cascades, {summary['copies']} copies in "
        f"{summary['adopting_chats']} chat(s) written to {folder}"
    )
    return 0


def _explore(args: argparse.Namespace) -> int:
    try:
        options = ExploreOptions(
            channel_ids=tuple(args.chat or ()),
            date_from=args.date_from,
            date_to=args.date_to,
            bucket=args.bucket,
            top=args.top,
            include_comments=args.include_comments,
        )
    except ExploreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    db = Database(args.db)
    try:
        args.out.mkdir(parents=True, exist_ok=True)
        folder = export_overview(db, options, args.out)
    finally:
        db.close()
    print(f"Exploration tables written to {folder}")
    return 0


def _recipes(args: argparse.Namespace) -> int:
    folder = copy_recipes(args.out)
    print(f"Text-analysis recipes (R and Python) copied to {folder}")
    return 0


def _network(args: argparse.Namespace) -> int:
    try:
        options = NetworkOptions(
            edge_types=tuple(t.strip() for t in args.types.split(",") if t.strip()),
            date_from=args.date_from,
            date_to=args.date_to,
            collected_only=args.collected_only,
            include_unresolved=not args.no_unresolved,
            min_weight=args.min_weight,
            self_loops=args.self_loops,
        )
    except NetworkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    db = Database(args.db)
    try:
        network = build_network(db, options)
    finally:
        db.close()
    args.out.mkdir(parents=True, exist_ok=True)
    folder = export_network(network, args.out)
    summary = network.summary()
    print(
        f"{summary['nodes']} nodes, {summary['edges']} edges "
        f"({summary['collected_nodes']} collected chats) written to {folder}"
    )
    return 0


def _background_main() -> int:
    from frog.background import main as background_main

    return background_main()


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

    dmp = sub.add_parser(
        "dmp", help="data management report (DMP / GDPR documentation)"
    )
    dmp.add_argument("--db", type=Path, required=True)
    dmp.add_argument("--out", type=Path, help="folder; default: print")
    dmp.add_argument("--media-dir", type=Path)
    dmp.add_argument("--key", type=Path, default=Path("pseudonymization.key"))
    dmp.set_defaults(handler=_dmp)

    retention = sub.add_parser(
        "retention", help="preview or apply a retention / erasure action"
    )
    retention.add_argument("--db", type=Path, required=True)
    retention.add_argument("--action", choices=ACTIONS, required=True)
    retention.add_argument("--days", type=int, default=0, help="older than N days")
    retention.add_argument("--user", help="user ID or @username (erase_user)")
    retention.add_argument("--note", help="note for the log")
    retention.add_argument("--media-dir", type=Path)
    retention.add_argument(
        "--key",
        type=Path,
        default=Path("pseudonymization.key"),
        help="project key; erase_user logs a pseudonym instead of the ID",
    )
    retention.add_argument("--apply", action="store_true")
    retention.add_argument("--confirm", help="must be DELETE together with --apply")
    retention.set_defaults(handler=_retention)

    snowball = sub.add_parser(
        "snowball", help="propose new channels (snowball sampling) and save waves"
    )
    snowball.add_argument("--db", type=Path, required=True)
    snowball.add_argument("--min-chats", type=int, default=2)
    snowball.add_argument("--min-messages", type=int, default=1)
    snowball.add_argument("--max", dest="max_candidates", type=int, default=50)
    snowball.add_argument("--types", default="forward,link")
    snowball.add_argument("--from", dest="date_from", type=date.fromisoformat)
    snowball.add_argument("--to", dest="date_to", type=date.fromisoformat)
    snowball.add_argument("--include-unresolved", action="store_true")
    snowball.add_argument("--include-rejected", action="store_true")
    snowball.add_argument(
        "--accept",
        help="save a wave: 'all', 'none' or comma-separated candidates (IDs/@names)",
    )
    snowball.add_argument("--note")
    snowball.add_argument(
        "--report", action="store_true", help="print the methods text of all waves"
    )
    snowball.set_defaults(handler=_snowball)

    diffusion = sub.add_parser(
        "diffusion", help="forward cascades (size, reach, timing, early spreaders)"
    )
    diffusion.add_argument("--db", type=Path, required=True)
    diffusion.add_argument("--out", type=Path, required=True)
    diffusion.add_argument("--from", dest="date_from", type=date.fromisoformat)
    diffusion.add_argument("--to", dest="date_to", type=date.fromisoformat)
    diffusion.add_argument("--min-size", type=int, default=2)
    diffusion.add_argument("--include-self", action="store_true")
    diffusion.set_defaults(handler=_diffusion)

    explore = sub.add_parser(
        "explore", help="activity over time, posting times, top domains/hashtags"
    )
    explore.add_argument("--db", type=Path, required=True)
    explore.add_argument("--out", type=Path, required=True)
    explore.add_argument("--chat", type=int, action="append", help="chat id (repeat)")
    explore.add_argument("--from", dest="date_from", type=date.fromisoformat)
    explore.add_argument("--to", dest="date_to", type=date.fromisoformat)
    explore.add_argument("--bucket", choices=("day", "week", "month"), default="day")
    explore.add_argument("--top", type=int, default=20)
    explore.add_argument("--include-comments", action="store_true")
    explore.set_defaults(handler=_explore)

    recipes = sub.add_parser(
        "recipes", help="copy the R/Python text-analysis recipes into a folder"
    )
    recipes.add_argument("out", type=Path)
    recipes.set_defaults(handler=_recipes)

    network = sub.add_parser(
        "network", help="channel network (forwards, links, mentions) for Gephi/R"
    )
    network.add_argument("--db", type=Path, required=True)
    network.add_argument("--out", type=Path, required=True)
    network.add_argument(
        "--types", default="forward,link,mention", help="comma-separated edge types"
    )
    network.add_argument("--from", dest="date_from", type=date.fromisoformat)
    network.add_argument("--to", dest="date_to", type=date.fromisoformat)
    network.add_argument("--collected-only", action="store_true")
    network.add_argument("--no-unresolved", action="store_true")
    network.add_argument("--min-weight", type=int, default=1)
    network.add_argument("--self-loops", action="store_true")
    network.set_defaults(handler=_network)

    background = sub.add_parser(
        "background-run",
        help="one background monitoring cycle (started by the Task Scheduler)",
    )
    background.set_defaults(handler=lambda a: _background_main())

    legacy = sub.add_parser("import-legacy", help="import FROG v1.0 data")
    legacy.add_argument("source", type=Path)
    legacy.add_argument("--db", type=Path, required=True)
    legacy.set_defaults(handler=_import_legacy)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result: int = args.handler(args)
    except (ExportOptionsError, ExportPrivacyError, RetentionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return result
