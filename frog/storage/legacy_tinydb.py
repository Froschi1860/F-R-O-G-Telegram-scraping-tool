"""One-time migration of FROG v1.0 data (TinyDB JSON) into the SQLite schema.

The legacy file is only read, never modified. An import is identified by the
SHA-256 of the file and is never repeated. Run manually with::

    python -m frog.storage.legacy_tinydb AppData/storage/f-r-o-g_data.db \\
        AppData/storage/frog.sqlite3 AppData/storage/pseudonymization.key

Measurement caveat: FROG v1.0 did not record when a message was retrieved,
only the channel's ``last_access``. Imported engagement values are therefore
stored with ``timing_quality = 'legacy_upper_bound'``: the true observation
time lies at or before ``scraped_at``. Exclude these snapshots from analyses
that depend on message age (e.g. views after 7 days).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from frog.collection.normalize import (
    RAW_FORMAT_LEGACY,
    MessageNormalizationError,
    NormalizedMessage,
    normalize_message,
)
from frog.collection.pseudonymize import Pseudonymizer
from frog.collection.timeutil import UTC, parse_legacy_last_access, to_utc_iso, utc_now
from frog.storage import channels as channel_store
from frog.storage.database import Database
from frog.storage.messages import IngestStats, record_observations
from frog.storage.runs import finish_run, start_run
from frog.storage.settings import ensure_pseudonymization

BATCH_SIZE = 1000
MAX_WARNINGS = 200


@dataclass(frozen=True)
class LegacyImportReport:
    source_path: str
    source_sha256: str
    already_imported: bool
    run_id: str | None = None
    channels: int = 0
    messages: int = 0
    skipped_messages: int = 0
    name_id_mappings: int = 0
    warnings: tuple[str, ...] = field(default_factory=tuple)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _previous_import(db: Database, path: Path) -> str | None:
    """Fast path: same file (path, size, mtime) imported before → its SHA-256."""
    stat = path.stat()
    row = (
        db.connection()
        .execute(
            "SELECT source_sha256 FROM legacy_imports WHERE source_path = ? AND source_size = ? "
            "AND source_mtime_ns = ?",
            (str(path), stat.st_size, stat.st_mtime_ns),
        )
        .fetchone()
    )
    return None if row is None else str(row["source_sha256"])


def import_legacy_tinydb(
    db: Database,
    pseudonymizer: Pseudonymizer,
    source_path: str | os.PathLike[str],
    *,
    clock: Callable[[], datetime] = utc_now,
) -> LegacyImportReport:
    """Import a FROG v1.0 ``f-r-o-g_data.db`` file (idempotent)."""
    path = Path(source_path).resolve()
    ensure_pseudonymization(db, pseudonymizer)
    known_hash = _previous_import(db, path)
    if known_hash is not None:
        return LegacyImportReport(str(path), known_hash, already_imported=True)
    sha256 = file_sha256(path)
    existing = (
        db.connection()
        .execute("SELECT 1 FROM legacy_imports WHERE source_sha256 = ?", (sha256,))
        .fetchone()
    )
    if existing is not None:
        return LegacyImportReport(str(path), sha256, already_imported=True)

    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, Mapping):
        raise ValueError("legacy file is not a TinyDB JSON document")
    channel_table: Mapping[str, Any] = data.get("channels") or {}
    mapping_table: Mapping[str, Any] = data.get("name_id_map") or {}
    stat = path.stat()
    file_time = datetime.fromtimestamp(stat.st_mtime, UTC)

    # One atomic transaction: a crash leaves no half-imported data behind and the
    # import is simply retried on the next start.
    with db.transaction():
        seeds = sorted(
            {
                str(ref)
                for doc in channel_table.values()
                if isinstance(doc, Mapping)
                for ref in ((doc.get("meta") or {}).get("refs") or [])
            }
        )
        run_id = start_run(
            db,
            run_type="legacy_import",
            config={
                "source_path": str(path),
                "source_sha256": sha256,
                "source_format": "TinyDB JSON written by F-R-O-G v1.0",
                "timing_quality": "legacy_upper_bound",
            },
            pseudonymization_fingerprint=pseudonymizer.fingerprint,
            seeds=seeds,
            started_at=clock(),
            notes="Import of FROG v1.0 data; observation times are upper bounds.",
        )
        warnings: list[str] = []
        totals = IngestStats()
        skipped = 0
        channel_count = 0

        for doc_id, doc in channel_table.items():
            if not isinstance(doc, Mapping):
                warnings.append(f"channel {doc_id}: not an object, skipped")
                continue
            channel_id = int(doc_id)
            meta: Mapping[str, Any] = doc.get("meta") or {}
            raw_messages: Mapping[str, Any] = doc.get("msgs") or {}
            observed = parse_legacy_last_access(meta.get("last_access"))
            if observed is None:
                observed = file_time
                if raw_messages:
                    warnings.append(
                        f"channel {channel_id}: no parsable last_access, using file "
                        "modification time as upper bound"
                    )

            normalized: list[NormalizedMessage] = []
            for key, raw in raw_messages.items():
                try:
                    if not isinstance(raw, Mapping):
                        raise MessageNormalizationError("not an object")
                    normalized.append(
                        normalize_message(
                            raw, pseudonymizer, raw_format=RAW_FORMAT_LEGACY
                        )
                    )
                except (MessageNormalizationError, ValueError, TypeError) as exc:
                    skipped += 1
                    if len(warnings) < MAX_WARNINGS:
                        warnings.append(f"channel {channel_id} message {key}: {exc}")
            if normalized:
                # The upper bound can never precede the newest message itself.
                observed = max(observed, max(message.date for message in normalized))

            channel_store.ensure_channel(db, channel_id, observed)
            with db.transaction() as conn:
                conn.execute(
                    "UPDATE channels SET accessible = ?, legacy_last_access = ?, "
                    "last_access_at = COALESCE(last_access_at, ?), "
                    "last_msg_id = MAX(last_msg_id, ?) WHERE channel_id = ?",
                    (
                        int(bool(meta.get("accessible", True))),
                        meta.get("last_access") or None,
                        to_utc_iso(observed),
                        int(meta.get("last_msg_id") or 0),
                        channel_id,
                    ),
                )
            for ref in meta.get("refs") or []:
                channel_store.add_ref(db, channel_id, str(ref), observed)
            for start in range(0, len(normalized), BATCH_SIZE):
                totals.merge(
                    record_observations(
                        db,
                        channel_id,
                        normalized[start : start + BATCH_SIZE],
                        run_id=run_id,
                        observed_at=observed,
                        legacy=True,
                    )
                )
            channel_count += 1

        mapping_count = 0
        for doc in mapping_table.values():
            if not isinstance(doc, Mapping):
                continue
            ref, mapped_id = doc.get("channel_ref"), doc.get("channel_id")
            if isinstance(ref, str) and isinstance(mapped_id, int):
                if channel_store.get_mapping(db, ref) is None:
                    channel_store.save_mapping(db, ref, mapped_id, file_time)
                    mapping_count += 1

        finished = clock()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO legacy_imports (source_sha256, source_path, source_size, "
                "source_mtime_ns, imported_at, run_id, channels, messages, skipped_messages, "
                "name_id_mappings) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    sha256,
                    str(path),
                    stat.st_size,
                    stat.st_mtime_ns,
                    to_utc_iso(finished),
                    run_id,
                    channel_count,
                    totals.new,
                    skipped,
                    mapping_count,
                ),
            )
        finish_run(
            db,
            run_id,
            status="completed_with_errors" if skipped else "completed",
            finished_at=finished,
        )
    return LegacyImportReport(
        source_path=str(path),
        source_sha256=sha256,
        already_imported=False,
        run_id=run_id,
        channels=channel_count,
        messages=totals.new,
        skipped_messages=skipped,
        name_id_mappings=mapping_count,
        warnings=tuple(warnings),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import FROG v1.0 TinyDB data into SQLite."
    )
    parser.add_argument("source", type=Path, help="f-r-o-g_data.db (TinyDB JSON)")
    parser.add_argument("target", type=Path, help="target SQLite database")
    parser.add_argument(
        "key", type=Path, help="pseudonymisation key file (created if missing)"
    )
    args = parser.parse_args(argv)
    db = Database(args.target)
    try:
        report = import_legacy_tinydb(
            db, Pseudonymizer.load_or_create(args.key), args.source
        )
    finally:
        db.close()
    if report.already_imported:
        print(f"Already imported (sha256 {report.source_sha256}).")
        return 0
    print(
        f"Imported {report.messages} messages from {report.channels} channels and "
        f"{report.name_id_mappings} name-ID mappings (run {report.run_id}); "
        f"{report.skipped_messages} messages skipped."
    )
    for warning in report.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
