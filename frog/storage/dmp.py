"""Data management report: material for a data management plan (DMP) and
the GDPR documentation of a Telegram study, generated from the database.

The report states facts FROG can know (sources, volumes, collection
periods, personal data categories, deleted content held, retention actions,
technical measures built into FROG). Decisions FROG cannot know (purpose,
legal basis, retention period, responsibilities) are marked
"**To be completed by the research team**". The structure follows the
common DMP headings (data description, documentation, storage, legal and
ethical aspects, sharing, responsibilities), so text can be copied into
funder templates. It is not legal advice; involve your data protection
officer and ethics board.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import frog
from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database
from frog.storage.privacy import NOT_PSEUDONYMIZED, PSEUDONYMIZED_FIELDS
from frog.storage.retention import management_log

TODO = "**To be completed by the research team.**"


@dataclass(frozen=True)
class StoragePaths:
    database: Path
    media_dir: Path | None = None
    pseudonymization_key: Path | None = None


def _size(path: Path | None) -> int:
    if path is None or not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _mb(size: int) -> str:
    return f"{size / 1_000_000:,.1f} MB"


def _scalar(db: Database, sql: str, *params: Any) -> Any:
    """First column of the first row, or None if the query returns no row
    (e.g. "the latest run" in a database without runs)."""
    row = db.connection().execute(sql, params).fetchone()
    return None if row is None else row[0]


def _n(value: Any) -> str:
    return f"{int(value or 0):,}"


def report_facts(db: Database, paths: StoragePaths) -> dict[str, Any]:
    """All numbers used in the report (also handy for tests and the GUI)."""

    def q(sql: str, *params: Any) -> Any:
        return _scalar(db, sql, *params)

    groups = "SELECT DISTINCT discussion_channel_id FROM comment_threads"
    database_bytes = sum(
        _size(paths.database.with_name(paths.database.name + suffix))
        for suffix in ("", "-wal", "-shm")
    )
    return {
        "channels": q(
            f"SELECT COUNT(*) FROM channels WHERE channel_id NOT IN ({groups})"
        ),
        "discussion_groups": q(f"SELECT COUNT(*) FROM ({groups})"),
        "messages": q(
            f"SELECT COUNT(*) FROM messages WHERE channel_id NOT IN ({groups})"
        ),
        "comments": q("SELECT COUNT(*) FROM v_comments"),
        "first_message": q("SELECT MIN(date_utc) FROM messages"),
        "last_message": q("SELECT MAX(date_utc) FROM messages"),
        "versions": q("SELECT COUNT(*) FROM message_versions"),
        "engagement_snapshots": q("SELECT COUNT(*) FROM engagement_snapshots"),
        "channel_snapshots": q("SELECT COUNT(*) FROM channel_snapshots"),
        "runs": q("SELECT COUNT(*) FROM scrape_runs WHERE run_type = 'scrape'"),
        "first_run": q("SELECT MIN(started_at) FROM scrape_runs"),
        "last_run": q("SELECT MAX(COALESCE(finished_at, started_at)) FROM scrape_runs"),
        "accounts": len(
            {
                account
                for (accounts,) in db.connection().execute(
                    "SELECT accounts_json FROM scrape_runs"
                )
                for account in json.loads(accounts or "[]")
            }
        ),
        "legacy_imports": q("SELECT COUNT(*) FROM legacy_imports"),
        "users_profiles": q(
            "SELECT COUNT(*) FROM peer_profiles WHERE peer_type = 'user'"
        ),
        "users_with_names": q(
            "SELECT COUNT(*) FROM peer_profiles WHERE peer_type = 'user' AND "
            "(username IS NOT NULL OR first_name IS NOT NULL OR last_name IS NOT NULL)"
        ),
        "users_with_phone": q(
            "SELECT COUNT(*) FROM peer_profiles WHERE peer_type = 'user' "
            "AND phone IS NOT NULL"
        ),
        "senders": q(
            "SELECT COUNT(DISTINCT sender_peer_id) FROM messages "
            "WHERE sender_type = 'user' AND sender_peer_id IS NOT NULL"
        ),
        "commenters": q(
            "SELECT COUNT(DISTINCT sender_peer_id) FROM v_comments "
            "WHERE sender_type = 'user' AND sender_peer_id IS NOT NULL"
        ),
        "mentioned_users": q(
            "SELECT COUNT(DISTINCT COALESCE(CAST(user_id AS TEXT), lower(username))) "
            "FROM message_mentions"
        ),
        "forward_origin_users": q(
            "SELECT COUNT(DISTINCT from_peer_id) FROM message_forwards "
            "WHERE from_peer_type = 'user' AND from_peer_id IS NOT NULL"
        ),
        "hidden_forward_names": q(
            "SELECT COUNT(DISTINCT from_name) FROM message_forwards "
            "WHERE from_peer_id IS NULL AND from_name IS NOT NULL"
        ),
        "disappeared": q(
            "SELECT COUNT(*) FROM messages WHERE deleted_detected_at IS NOT NULL"
        ),
        "disappeared_with_content": q(
            "SELECT COUNT(*) FROM messages WHERE deleted_detected_at IS NOT NULL "
            "AND content_erased_at IS NULL"
        ),
        "content_erased": q(
            "SELECT COUNT(*) FROM messages WHERE content_erased_at IS NOT NULL"
        ),
        "reconstructable": q(
            "SELECT COUNT(*) FROM v_reconstructable_messages "
            "WHERE original_status <> 'outside_collected_range'"
        ),
        "media_metadata": q("SELECT COUNT(*) FROM message_media"),
        "media_downloaded": q(
            "SELECT COUNT(*) FROM message_media WHERE download_status = 'downloaded'"
        ),
        "database_bytes": database_bytes,
        "media_bytes": _size(paths.media_dir),
        "key_present": bool(
            paths.pseudonymization_key and paths.pseudonymization_key.exists()
        ),
        "latest_config": json.loads(
            q(
                "SELECT config_json FROM scrape_runs WHERE run_type = 'scrape' "
                "ORDER BY started_at DESC LIMIT 1"
            )
            or "{}"
        ),
    }


def _channel_table(db: Database) -> list[str]:
    rows = db.connection().execute(
        "SELECT c.channel_id, c.username, c.title, "
        "EXISTS (SELECT 1 FROM comment_threads AS t "
        "WHERE t.discussion_channel_id = c.channel_id) AS is_group, "
        "COUNT(m.message_id) AS messages, MIN(m.date_utc) AS first_utc, "
        "MAX(m.date_utc) AS last_utc, c.last_scraped_at "
        "FROM channels AS c LEFT JOIN messages AS m ON m.channel_id = c.channel_id "
        "GROUP BY c.channel_id ORDER BY is_group, COALESCE(c.title, c.username)"
    )
    lines = [
        "| ID | Username | Title | Type | Messages | First message (UTC) | "
        "Last message (UTC) | Last collected (UTC) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        title = (r["title"] or "").replace("|", "/")
        lines.append(
            f"| {r['channel_id']} | {'@' + r['username'] if r['username'] else ''} | "
            f"{title} | {'discussion group' if r['is_group'] else 'channel'} | "
            f"{_n(r['messages'])} | {(r['first_utc'] or '')[:10]} | "
            f"{(r['last_utc'] or '')[:10]} | {(r['last_scraped_at'] or '')[:16]} |"
        )
    return lines


def data_management_report(
    db: Database,
    paths: StoragePaths,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> str:
    f = report_facts(db, paths)
    cfg = f["latest_config"]
    log = management_log(db)
    lines = [
        "# Data management report",
        "",
        f"Generated {to_utc_iso(clock())} (UTC) by F-R-O-G {frog.__version__} from "
        f"the database `{paths.database.name}`. Facts below are computed from the "
        "stored data and the provenance log. Sections marked "
        f"{TODO} need decisions FROG cannot know. This report is not legal advice; "
        "please involve your data protection officer and ethics board.",
        "",
        "## 1. Data description",
        "",
        f"* **Sources:** {_n(f['channels'])} public Telegram channel(s)/group(s)"
        + (
            f" and {_n(f['discussion_groups'])} linked discussion group(s) (comments)"
            if f["discussion_groups"]
            else ""
        )
        + ", listed in Appendix A.",
        f"* **Volume:** {_n(f['messages'])} messages"
        + (f", {_n(f['comments'])} comments" if f["comments"] else "")
        + f", {_n(f['versions'])} message versions (edits), "
        f"{_n(f['engagement_snapshots'])} engagement snapshots, "
        f"{_n(f['channel_snapshots'])} channel snapshots (subscriber counts etc.), "
        f"{_n(f['users_profiles'])} user profiles, {_n(f['media_metadata'])} media "
        f"metadata records, {_n(f['media_downloaded'])} downloaded media files.",
        f"* **Time span of messages:** {(f['first_message'] or 'n/a')[:10]} to "
        f"{(f['last_message'] or 'n/a')[:10]} (UTC).",
        f"* **Collection:** {_n(f['runs'])} collection run(s) between "
        f"{(f['first_run'] or 'n/a')[:10]} and {(f['last_run'] or 'n/a')[:10]} with "
        f"{_n(f['accounts'])} collecting account(s)"
        + (
            f"; {_n(f['legacy_imports'])} import(s) of FROG v1.0 data"
            if f["legacy_imports"]
            else ""
        )
        + ".",
        "* **Method:** Telegram API via Telethon (MTProto) with the researchers' own "
        "accounts; only content visible to these accounts is collected. Settings of "
        "the latest run: re-checks after "
        f"{cfg.get('recheck_hours', 'n/a')} hours; profiles "
        f"{'stored' if cfg.get('collect_profiles', True) else 'not stored'}; comments "
        f"{'collected' if cfg.get('collect_comments') else 'not collected'}; media "
        f"files {'downloaded' if cfg.get('media_download') else 'not downloaded'}.",
        "* **Formats:** SQLite database (working copy); exports as CSV (UTF-8) and "
        "optionally Parquet, each with manifest.json and README.md.",
        f"* **Research purpose and questions:** {TODO}",
        "",
        "## 2. Documentation and data quality",
        "",
        "* Every run is logged with configuration, seed list, software versions "
        "(FROG, Python, Telethon, SQLite) and per-channel outcome; "
        "`python -m frog methods --run <id>` drafts a methods paragraph.",
        "* Timestamps are stored in UTC; engagement snapshots carry the message age "
        "at observation; edits, deletions and expiries are recorded as events.",
        "* Completeness is reported per channel (`quality_channels.csv`: ID gaps, "
        "collection lag, deletions after observation).",
        "",
        "## 3. Storage and security",
        "",
        f"* **Database:** `{paths.database}` ({_mb(f['database_bytes'])}).",
        (
            f"* **Media files:** `{paths.media_dir}` ({_mb(f['media_bytes'])})."
            if paths.media_dir
            else "* **Media files:** none stored."
        ),
        "* FROG stores everything locally; no data are sent anywhere except the "
        "requests to Telegram.",
        "* Erasure actions rewrite the database file (`VACUUM` with `secure_delete`), "
        "so erased content does not remain in free pages or the journal.",
        f"* **Device encryption, access control, backups, location of copies:** {TODO}",
        "",
        "## 4. Personal data and legal aspects",
        "",
        "The data contain personal data in the sense of the GDPR: public posts can "
        "name or show persons, and group messages, comments and profiles relate to "
        "identifiable users. Counts in this database:",
        "",
        f"* senders of group messages: {_n(f['senders'])} distinct users",
        f"* commenters: {_n(f['commenters'])} distinct users",
        f"* mentioned users: {_n(f['mentioned_users'])}",
        f"* users as forward origin: {_n(f['forward_origin_users'])} "
        f"(plus {_n(f['hidden_forward_names'])} hidden forward names)",
        f"* user profiles: {_n(f['users_profiles'])}, of which "
        f"{_n(f['users_with_names'])} with username or name and "
        f"{_n(f['users_with_phone'])} with a phone number",
        "",
        "Telegram channels studied in political communication research often reveal "
        "political opinions, religious beliefs or health information (special "
        "categories, Art. 9 GDPR). Research use typically relies on the research "
        "provisions (Art. 9(2)(j) and Art. 89 GDPR with national law) and needs "
        "appropriate safeguards such as pseudonymisation and data minimisation.",
        "",
        f"* **Legal basis and assessment (incl. whether a DPIA is needed):** {TODO}",
        f"* **Information of data subjects / exemption used:** {TODO}",
        f"* **Ethics approval (board, number, date):** {TODO}",
        "",
        "### Deleted and expired messages",
        "",
        f"{_n(f['disappeared'])} stored messages later disappeared from Telegram; the "
        f"content of {_n(f['disappeared_with_content'])} of them is still held, "
        f"{_n(f['content_erased'])} message(s) had their content erased by a "
        "retention action. "
        f"{_n(f['reconstructable'])} missing message(s) could be reconstructed from "
        "forwarded copies in other collected channels. Keeping deleted content can be "
        "justified for research (cf. Art. 17(3)(d) GDPR) but should be a documented "
        f"decision: {TODO}",
        "",
        "## 5. Retention and deletion",
        "",
        f"* **Retention period and deletion date of the raw data:** {TODO}",
        "* FROG offers previewable, logged actions: erase content of deleted "
        "messages after N days, remove raw Telegram JSON, minimise user profiles, "
        "delete media files, erase all data of one user (data subject request).",
        "",
    ]
    if log:
        lines += [
            "Actions carried out so far:",
            "",
            "| Date (UTC) | Action | Parameters | Affected | Note |",
            "|---|---|---|---|---|",
        ]
        for entry in log:
            affected = ", ".join(
                f"{key}: {value}"
                for key, value in json.loads(entry["affected_json"]).items()
                if value
            )
            lines.append(
                f"| {entry['performed_at'][:16]} | {entry['action']} | "
                f"{entry['parameters_json']} | {affected or 'nothing'} | "
                f"{(entry['note'] or '').replace('|', '/')} |"
            )
    else:
        lines.append("No retention or erasure actions have been carried out yet.")
    lines += [
        "",
        "## 6. Sharing and publication",
        "",
        "Exports can pseudonymise Telegram user IDs with a keyed hash (project key "
        "for linkable exports, one-time key for unlinkable ones). Pseudonymised:",
        "",
        *[f"* {item}" for item in PSEUDONYMIZED_FIELDS],
        "",
        "Not pseudonymised:",
        "",
        *[f"* {item}" for item in NOT_PSEUDONYMIZED],
        "",
        "Pseudonymised data remain personal data. "
        + (
            "A project pseudonymisation key exists for this installation; keep it "
            "separate from shared data."
            if f["key_present"]
            else "No project pseudonymisation key has been created yet."
        ),
        "",
        f"* **What will be shared, with whom, under which licence or access "
        f"conditions; Telegram terms of service considered:** {TODO}",
        f"* **Archiving / long-term preservation (repository, embargo):** {TODO}",
        "",
        "## 7. Responsibilities",
        "",
        f"* **Controller, project lead, data steward, contact for data subjects:** {TODO}",
        "",
        "## Appendix A: Channels and groups",
        "",
        *_channel_table(db),
        "",
    ]
    return "\n".join(lines)


def write_report(
    db: Database,
    paths: StoragePaths,
    output_dir: str | Path,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> Path:
    created = clock()
    folder = Path(output_dir)
    if not folder.is_dir():
        raise FileNotFoundError(f"output directory {folder} does not exist")
    target = folder / f"frog_data_management_{created.strftime('%Y%m%dT%H%M%SZ')}.md"
    target.write_text(
        data_management_report(db, paths, clock=lambda: created), encoding="utf-8"
    )
    return target
