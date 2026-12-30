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
from frog.storage.privacy import (
    DELETION_EXPLANATION,
    ExportPrivacy,
    explanation_markdown,
    sections_markdown,
)
from frog.analysis.text_recipes import copy_recipes
from frog.storage import parquet_export
from frog.storage.quality import channel_quality
from frog.storage.runs import environment_info

Row = dict[str, Any]


class ExportOptionsError(ValueError):
    """Contradictory export options."""


@dataclass(frozen=True)
class ExportOptions:
    privacy: ExportPrivacy
    include_reconstructions: bool = False
    redact_deleted: bool = False
    parquet: bool = False

    def __post_init__(self) -> None:
        if self.include_reconstructions and self.redact_deleted:
            raise ExportOptionsError(
                "reconstructed messages cannot be exported while the content of "
                "deleted messages is redacted"
            )
        if self.parquet and not parquet_export.available():
            raise ExportOptionsError(
                "Parquet export needs the Python package pyarrow "
                "(pip install pyarrow); CSV export works without it"
            )

    def manifest(self) -> dict[str, Any]:
        return {
            "include_reconstructions": self.include_reconstructions,
            "redact_deleted_content": self.redact_deleted,
        }


# Columns holding user IDs: text (pseudonyms) in pseudonymised exports.
PSEUDONYM_COLUMNS = frozenset(
    {
        "sender_peer_id",
        "reply_to_peer_id",
        "from_peer_id",
        "saved_from_peer_id",
        "user_id",
        "peer_id",
    }
)


Transform = Callable[[Row, ExportOptions], Row]


def _disappeared(row: Row, options: ExportOptions, column: str) -> bool:
    return options.redact_deleted and row.get(column) is not None


def _identity(row: Row, options: ExportOptions) -> Row:
    return row


def _messages(row: Row, options: ExportOptions) -> Row:
    privacy = options.privacy
    if _disappeared(row, options, "disappearance_cause"):
        row["text"] = None
    row["sender_peer_id"] = privacy.peer(row["sender_type"], row["sender_peer_id"])
    row["reply_to_peer_id"] = privacy.peer(
        row["reply_to_peer_type"], row["reply_to_peer_id"]
    )
    return row


def _versions(row: Row, options: ExportOptions) -> Row:
    if _disappeared(row, options, "message_disappearance_cause"):
        row["text"] = None
        row["raw_json"] = None
        return row
    row["raw_json"] = options.privacy.raw_json(row["raw_json"])
    return row


def _media(row: Row, options: ExportOptions) -> Row:
    if _disappeared(row, options, "message_disappearance_cause"):
        row["file_name"] = None
        row["local_path"] = None
    return row


def _forwards(row: Row, options: ExportOptions) -> Row:
    privacy = options.privacy
    row["from_peer_id"] = privacy.peer(row["from_peer_type"], row["from_peer_id"])
    row["saved_from_peer_id"] = privacy.peer(
        row["saved_from_peer_type"], row["saved_from_peer_id"]
    )
    if row["from_peer_id"] is None:
        row["from_name"] = privacy.hidden_name(row["from_name"])
    return row


def _mentions(row: Row, options: ExportOptions) -> Row:
    row["user_id"] = options.privacy.user(row["user_id"])
    return row


_PROFILE_IDENTIFYING = (
    "username",
    "usernames_json",
    "first_name",
    "last_name",
    "photo_id",
)


def _profiles(row: Row, options: ExportOptions) -> Row:
    """Users: pseudonymised ID; names etc. removed (bots keep their public names)."""
    privacy = options.privacy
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


def _comments(row: Row, options: ExportOptions) -> Row:
    if _disappeared(row, options, "disappearance_cause"):
        row["text"] = None
    row["sender_peer_id"] = options.privacy.peer(
        row["sender_type"], row["sender_peer_id"]
    )
    return row


def _snapshots(row: Row, options: ExportOptions) -> Row:
    row["raw_json"] = options.privacy.raw_json(row["raw_json"])
    return row


def _legacy_imports(row: Row, options: ExportOptions) -> Row:
    # Local file system paths of the researcher are not part of the dataset.
    row["source_path"] = PureWindowsPath(str(row["source_path"])).name
    return row


@dataclass(frozen=True)
class TableSpec:
    name: str
    query: str
    description: str
    transform: Transform = _identity
    only_with_reconstructions: bool = False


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
        "ttl_period, deleted_detected_at, disappearance_cause, deleted_run_id "
        "FROM messages ORDER BY channel_id, message_id",
        "Current state of every message (one row per channel_id + message_id).",
        _messages,
    ),
    TableSpec(
        "message_versions",
        "SELECT v.*, m.disappearance_cause AS message_disappearance_cause "
        "FROM message_versions AS v JOIN messages AS m USING (channel_id, message_id) "
        "ORDER BY v.channel_id, v.message_id, v.version",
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
        "Edits, deletions, expiries, reappearances and moderation changes.",
    ),
    TableSpec(
        "message_media",
        "SELECT mm.*, m.disappearance_cause AS message_disappearance_cause "
        "FROM message_media AS mm JOIN messages AS m USING (channel_id, message_id) "
        "ORDER BY mm.channel_id, mm.message_id",
        "Media metadata (type, size, duration, Telegram file ID) and download status.",
        _media,
    ),
    TableSpec(
        "channel_events",
        "SELECT * FROM channel_events ORDER BY channel_id, observed_at",
        "Channels becoming inaccessible (private, not found) or accessible again.",
    ),
    TableSpec(
        "id_gaps",
        "SELECT * FROM v_id_gaps ORDER BY channel_id, gap_start",
        "Ranges of message IDs never observed (deleted before collection or not "
        "collected).",
    ),
    TableSpec(
        "reconstructed_messages",
        "SELECT * FROM v_reconstructable_messages "
        "ORDER BY channel_id, message_id, copy_channel_id, copy_message_id",
        "Forwarded copies of messages FROG did not observe (or that disappeared): "
        "original_status = deleted / expired (observed, later gone), "
        "missing_in_range (ID gap inside the collected range: probably deleted "
        "before collection), outside_collected_range (older or newer than the "
        "collected range: not collected, not evidence of deletion). One row per "
        "copy. Exported only on request.",
        only_with_reconstructions=True,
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
        "comments",
        "SELECT * FROM v_comments "
        "ORDER BY post_channel_id, post_message_id, comment_id",
        "One row per comment with the channel post it belongs to (comments are "
        "also contained in messages.csv under the ID of the discussion group).",
        _comments,
    ),
    TableSpec(
        "comment_threads",
        "SELECT * FROM comment_threads ORDER BY channel_id, message_id",
        "Comment thread per post: discussion group, number of comments reported "
        "by Telegram vs. stored, collection status (complete/limited/partial/"
        "unavailable).",
    ),
    TableSpec(
        "channel_snapshots",
        "SELECT * FROM channel_snapshots ORDER BY channel_id, observed_at",
        "Channel-level time series per run: subscribers, online count, linked "
        "discussion group, reaction settings, slow mode, description.",
        _snapshots,
    ),
    TableSpec(
        "snowball_waves",
        "SELECT * FROM snowball_waves ORDER BY wave_id",
        "Snowball sampling waves: rule (JSON), collected chats at the time, "
        "number of candidates and accepted chats.",
    ),
    TableSpec(
        "snowball_candidates",
        "SELECT * FROM snowball_candidates ORDER BY wave_id, node",
        "Every proposed chat per wave with its figures and the decision.",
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


def _tee(row: Row, writer: parquet_export.ParquetTableWriter | None) -> Row:
    if writer is not None:
        writer.write(row)
    return row


def _table_entry(
    name: str, rows: int, columns: list[str], description: str, parquet: bool
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "file": f"{name}.csv",
        "rows": rows,
        "columns": columns,
        "description": description,
    }
    if parquet:
        entry["parquet_file"] = f"{name}.parquet"
    return entry


def _write_csv(path: Path, columns: list[str], rows: Any) -> int:
    count = 0
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if row[c] is None else row[c] for c in columns])
            count += 1
    return count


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
        (
            "Parquet: every table also as typed `.parquet` file (integers, decimals, "
            "UTC timestamps); pseudonymised ID columns are text."
            if manifest["parquet"]
            else "Parquet: not included in this export."
        ),
        'Load everything in R with `source("load_frog.R")` or in Python with '
        "`from load_frog import load_frog`. The folder `recipes` contains "
        "ready-made text analyses (word frequencies, keywords, topic model, "
        "dictionary, term trends) in R and Python.",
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
    deletions = manifest["deletions"]
    lines += [
        "Reconstructed messages included: "
        f"{'yes' if deletions['include_reconstructions'] else 'no'}. "
        "Content of disappeared messages redacted: "
        f"{'yes' if deletions['redact_deleted_content'] else 'no'}.",
        "",
        sections_markdown("Ephemerality and deleted messages", DELETION_EXPLANATION)
        .replace("# ", "## ", 1)
        .replace("\n## ", "\n### "),
    ]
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
    include_reconstructions: bool = False,
    redact_deleted: bool = False,
    parquet: bool = False,
    clock: Callable[[], datetime] = utc_now,
) -> DatasetExportReport:
    """Write all research tables of ``db`` into a new folder below ``output_root``.

    CSV is always written; with ``parquet=True`` every table is also written
    as typed Parquet file. ``load_frog.R`` and ``load_frog.py`` are added.
    """
    options = ExportOptions(privacy, include_reconstructions, redact_deleted, parquet)
    forced_text = PSEUDONYM_COLUMNS if privacy.enabled else frozenset()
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
            if spec.only_with_reconstructions and not include_reconstructions:
                continue
            cursor = conn.execute(spec.query)
            columns = [description[0] for description in cursor.description]
            writer = None
            if parquet:
                kinds = parquet_export.column_kinds(conn, spec.query, columns)
                writer = parquet_export.ParquetTableWriter(
                    folder / f"{spec.name}.parquet", columns, kinds, forced_text
                )
            count = _write_csv(
                folder / f"{spec.name}.csv",
                columns,
                (
                    _tee(spec.transform(dict(zip(columns, record)), options), writer)
                    for record in cursor
                ),
            )
            if writer is not None:
                writer.close()
            row_counts[spec.name] = count
            tables.append(
                _table_entry(spec.name, count, columns, spec.description, parquet)
            )
        quality = [q.as_row() for q in channel_quality(db)]
        quality_columns = list(quality[0]) if quality else ["channel_id"]
        row_counts["quality_channels"] = _write_csv(
            folder / "quality_channels.csv", quality_columns, quality
        )
        if parquet:
            writer = parquet_export.ParquetTableWriter(
                folder / "quality_channels.parquet",
                quality_columns,
                parquet_export.kinds_from_rows(quality_columns, quality),
            )
            for row in quality:
                writer.write(row)
            writer.close()
        tables.append(
            _table_entry(
                "quality_channels",
                row_counts["quality_channels"],
                quality_columns,
                "Per channel: ID coverage, never-observed IDs, deletions "
                "and expiries after observation, collection lag, reconstructable "
                "messages.",
                parquet,
            )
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
        "parquet": parquet,
        "privacy": privacy.manifest(),
        "deletions": options.manifest(),
        "tables": tables,
    }
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (folder / "README.md").write_text(_readme(manifest), encoding="utf-8")
    (folder / "load_frog.R").write_text(parquet_export.LOADER_R, encoding="utf-8")
    (folder / "load_frog.py").write_text(parquet_export.LOADER_PY, encoding="utf-8")
    copy_recipes(folder / "recipes")
    return DatasetExportReport(path=folder, row_counts=row_counts, manifest=manifest)
