"""Research dataset export: every table as CSV, plus manifest and README.

One export action produces one folder::

    frog_dataset_20261210T120000Z[_pseudonymized]/
        README.md          # what the files contain and how they were pseudonymised
        manifest.json      # machine-readable provenance of the export
        messages.csv, engagement_snapshots.csv, ...

CSV conventions: UTF-8, comma separated, header row, empty field = missing
value (NULL), all timestamps in UTC as stored. The export reads one consistent
snapshot of the database (single read transaction).
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any

from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database
from frog.storage.privacy import ExportPrivacy, explanation_markdown
from frog.storage.runs import environment_info

Row = dict[str, Any]
Transform = Callable[[Row, ExportPrivacy], Row]


def _identity(row: Row, privacy: ExportPrivacy) -> Row:
    return row


def _messages(row: Row, privacy: ExportPrivacy) -> Row:
    row["sender_peer_id"] = privacy.peer(row["sender_type"], row["sender_peer_id"])
    row["reply_to_peer_id"] = privacy.peer(
        row["reply_to_peer_type"], row["reply_to_peer_id"]
    )
    return row


def _versions(row: Row, privacy: ExportPrivacy) -> Row:
    row["raw_json"] = privacy.raw_json(row["raw_json"])
    return row


def _forwards(row: Row, privacy: ExportPrivacy) -> Row:
    row["from_peer_id"] = privacy.peer(row["from_peer_type"], row["from_peer_id"])
    row["saved_from_peer_id"] = privacy.peer(
        row["saved_from_peer_type"], row["saved_from_peer_id"]
    )
    if row["from_peer_id"] is None:
        row["from_name"] = privacy.hidden_name(row["from_name"])
    return row


def _mentions(row: Row, privacy: ExportPrivacy) -> Row:
    row["user_id"] = privacy.user(row["user_id"])
    return row


_PROFILE_IDENTIFYING = (
    "username",
    "usernames_json",
    "first_name",
    "last_name",
    "photo_id",
)


def _profiles(row: Row, privacy: ExportPrivacy) -> Row:
    """Users: pseudonymised ID; names etc. removed (bots keep their public names)."""
    if row["peer_type"] != "user" or not privacy.enabled:
        return row
    row["peer_id"] = privacy.user(row["peer_id"])
    row["phone"] = None
    if not row["is_bot"]:
        for column in _PROFILE_IDENTIFYING:
            row[column] = None
    if "raw_json" in row:
        row["raw_json"] = None
    return row


def _legacy_imports(row: Row, privacy: ExportPrivacy) -> Row:
    # Local file system paths of the researcher are not part of the dataset.
    row["source_path"] = PureWindowsPath(str(row["source_path"])).name
    return row


@dataclass(frozen=True)
class TableSpec:
    name: str
    query: str
    description: str
    transform: Transform = _identity


TABLES: tuple[TableSpec, ...] = (
    TableSpec(
        "channels",
        "SELECT * FROM channels ORDER BY channel_id",
        "One row per channel: username, title, accessibility, watermark.",
    ),
    TableSpec(
        "channel_refs",
        "SELECT * FROM channel_refs ORDER BY channel_id, channel_ref",
        "References (names, links) used to find each channel.",
    ),
    TableSpec(
        "name_id_map",
        "SELECT * FROM name_id_map ORDER BY channel_ref",
        "Name-ID map as maintained in the Data View.",
    ),
    TableSpec(
        "messages",
        "SELECT channel_id, message_id, message_kind, date_utc, first_seen_at, "
        "first_seen_run_id, last_seen_at, current_version, content_hash, edit_date_utc, "
        "text, media_type, grouped_id, post_author, sender_type, sender_peer_id, "
        "via_bot_id, reply_to_msg_id, reply_to_top_id, reply_to_peer_type, "
        "reply_to_peer_id, replies_channel_id, service_action, moderation_json, "
        "deleted_detected_at, deleted_run_id FROM messages ORDER BY channel_id, message_id",
        "Current state of every message (one row per channel_id + message_id).",
        _messages,
    ),
    TableSpec(
        "message_versions",
        "SELECT * FROM message_versions ORDER BY channel_id, message_id, version",
        "Every content version of a message incl. the raw Telegram JSON.",
        _versions,
    ),
    TableSpec(
        "engagement_snapshots",
        "SELECT * FROM engagement_snapshots ORDER BY channel_id, message_id, scraped_at",
        "Views, forwards, replies and reactions per observation with message age.",
    ),
    TableSpec(
        "message_events",
        "SELECT * FROM message_events ORDER BY channel_id, message_id, observed_at",
        "Edits, deletions, reappearances and moderation changes.",
    ),
    TableSpec(
        "message_forwards",
        "SELECT * FROM message_forwards ORDER BY channel_id, message_id",
        "Origin of forwarded messages (basis for cascades and forward networks).",
        _forwards,
    ),
    TableSpec(
        "message_urls",
        "SELECT * FROM message_urls ORDER BY channel_id, message_id, position",
        "Links with domain and parsed Telegram links.",
    ),
    TableSpec(
        "message_mentions",
        "SELECT * FROM message_mentions ORDER BY channel_id, message_id, position",
        "@username mentions and mentions of users without username.",
        _mentions,
    ),
    TableSpec(
        "message_hashtags",
        "SELECT * FROM message_hashtags ORDER BY channel_id, message_id, position",
        "Hashtags and cashtags (case-folded).",
    ),
    TableSpec(
        "peer_profiles",
        "SELECT *, CASE WHEN peer_type = 'user' THEN peer_id / 100000000 END AS id_bucket "
        "FROM peer_profiles ORDER BY peer_type, peer_id",
        "Current profile of every user, group and channel delivered with the messages "
        "(flags, names, member counts, online status); id_bucket = user ID / 10^8.",
        _profiles,
    ),
    TableSpec(
        "peer_profile_versions",
        "SELECT *, CASE WHEN peer_type = 'user' THEN peer_id / 100000000 END AS id_bucket "
        "FROM peer_profile_versions ORDER BY peer_type, peer_id, version",
        "Every observed change of a profile (e.g. username changes, scam/fake labels).",
        _profiles,
    ),
    TableSpec(
        "scrape_runs",
        "SELECT * FROM scrape_runs ORDER BY started_at",
        "Provenance: one row per collection run (configuration, software versions).",
    ),
    TableSpec(
        "scrape_run_seeds",
        "SELECT * FROM scrape_run_seeds ORDER BY run_id, position",
        "Seed lists of the runs in input order.",
    ),
    TableSpec(
        "scrape_run_channels",
        "SELECT * FROM scrape_run_channels ORDER BY id",
        "Outcome of every channel in every run.",
    ),
    TableSpec(
        "legacy_imports",
        "SELECT * FROM legacy_imports ORDER BY imported_at",
        "Imports of FROG v1.0 data (file name and SHA-256).",
        _legacy_imports,
    ),
)


@dataclass(frozen=True)
class DatasetExportReport:
    path: Path
    row_counts: dict[str, int]
    manifest: dict[str, Any]


def _target_folder(
    output_root: Path, created: datetime, privacy: ExportPrivacy
) -> Path:
    stamp = created.strftime("%Y%m%dT%H%M%SZ")
    base = f"frog_dataset_{stamp}{privacy.file_suffix}"
    candidate = output_root / base
    counter = 2
    while candidate.exists():
        candidate = output_root / f"{base}_{counter}"
        counter += 1
    return candidate


def _readme(manifest: dict[str, Any]) -> str:
    privacy = manifest["privacy"]
    status = (
        f"**Pseudonymised** ({privacy['key_mode'].replace('_', '-')} key)."
        if privacy["pseudonymized"]
        else "**Not pseudonymised**: files contain original Telegram identifiers."
    )
    lines = [
        "# F-R-O-G research dataset",
        "",
        f"Created {manifest['created_at']} (UTC) with F-R-O-G {manifest['tool_version']}.",
        f"Privacy status: {status}",
        "",
        "CSV: UTF-8, comma separated, header row; an empty field means missing (NULL).",
        "All timestamps are UTC (`YYYY-MM-DDTHH:MM:SS.ffffffZ`). Engagement snapshots "
        "with `timing_quality = legacy_upper_bound` stem from FROG v1.0 and have "
        "approximate observation times.",
        "",
        "## Files",
        "",
        "| File | Rows | Content |",
        "|---|---|---|",
    ]
    for table in manifest["tables"]:
        lines.append(
            f"| `{table['file']}` | {table['rows']} | {table['description']} |"
        )
    lines.append("")
    if privacy["pseudonymized"]:
        lines.append(
            explanation_markdown().replace(
                "# Pseudonymisation", "## Pseudonymisation", 1
            )
        )
    return "\n".join(lines) + "\n"


def export_dataset(
    db: Database,
    output_root: str | Path,
    privacy: ExportPrivacy,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> DatasetExportReport:
    """Write all research tables of ``db`` into a new folder below ``output_root``."""
    root = Path(output_root)
    if not root.is_dir():
        raise FileNotFoundError(f"output directory {root} does not exist")
    created = clock()
    folder = _target_folder(root, created, privacy)
    folder.mkdir()
    conn = db.connection()
    row_counts: dict[str, int] = {}
    tables: list[dict[str, Any]] = []
    conn.execute("BEGIN")  # one consistent snapshot across all tables
    try:
        for spec in TABLES:
            cursor = conn.execute(spec.query)
            columns = [description[0] for description in cursor.description]
            count = 0
            with (folder / f"{spec.name}.csv").open(
                "w", encoding="utf-8", newline=""
            ) as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                for record in cursor:
                    row = spec.transform(dict(zip(columns, record)), privacy)
                    writer.writerow(["" if row[c] is None else row[c] for c in columns])
                    count += 1
            row_counts[spec.name] = count
            tables.append(
                {
                    "file": f"{spec.name}.csv",
                    "rows": count,
                    "columns": columns,
                    "description": spec.description,
                }
            )
    finally:
        conn.execute("COMMIT")
    env = environment_info()
    manifest: dict[str, Any] = {
        "format": "frog-dataset/1",
        "created_at": to_utc_iso(created),
        "tool_version": env["tool_version"],
        "git_commit": env["git_commit"],
        "timezone": "UTC",
        "csv": {"encoding": "utf-8", "delimiter": ",", "null": ""},
        "privacy": privacy.manifest(),
        "tables": tables,
    }
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (folder / "README.md").write_text(_readme(manifest), encoding="utf-8")
    return DatasetExportReport(path=folder, row_counts=row_counts, manifest=manifest)
