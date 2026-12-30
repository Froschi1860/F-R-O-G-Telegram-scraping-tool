from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from frog.storage.database import Database, MigrationError
from frog.storage.schema import MIGRATIONS, Migration


def test_migrations_apply_once(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite3")
    try:
        assert db.schema_version() == MIGRATIONS[-1].version
        assert db.migrate() == []
        tables = {
            row[0]
            for row in db.connection().execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {
            "messages",
            "message_versions",
            "engagement_snapshots",
            "message_events",
            "message_forwards",
            "message_urls",
            "message_mentions",
            "message_hashtags",
            "scrape_runs",
            "scrape_run_channels",
            "channels",
            "messages_fts",
        } <= tables
    finally:
        db.close()
    reopened = Database(tmp_path / "a.sqlite3")
    try:
        assert reopened.migrate() == []
    finally:
        reopened.close()


def test_pragmas(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite3")
    try:
        conn = db.connection()
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        db.close()


def test_in_memory_databases_are_rejected() -> None:
    with pytest.raises(ValueError):
        Database(":memory:")


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite3")
    db.connection().execute(
        "INSERT INTO schema_migrations VALUES (999, 'future', '2030-01-01T00:00:00.000000Z')"
    )
    db.close()
    with pytest.raises(MigrationError):
        Database(tmp_path / "a.sqlite3")


def test_failed_migration_is_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = (
        *MIGRATIONS,
        Migration(99, "broken", "CREATE TABLE ok_table (x); SELECT * FROM nope;"),
    )
    monkeypatch.setattr("frog.storage.database.MIGRATIONS", broken)
    with pytest.raises(MigrationError):
        Database(tmp_path / "a.sqlite3")
    monkeypatch.setattr("frog.storage.database.MIGRATIONS", MIGRATIONS)
    db = Database(tmp_path / "a.sqlite3")
    try:
        assert db.schema_version() == MIGRATIONS[-1].version
        names = {
            r[0] for r in db.connection().execute("SELECT name FROM sqlite_master")
        }
        assert "ok_table" not in names
    finally:
        db.close()


def test_transactions_roll_back_and_nest(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite3")
    try:
        with pytest.raises(RuntimeError):
            with db.transaction() as conn:
                conn.execute("INSERT INTO settings VALUES ('a', '1', 'x')")
                raise RuntimeError
        assert (
            db.connection().execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0
        )

        with db.transaction() as conn:
            conn.execute("INSERT INTO settings VALUES ('outer', '1', 'x')")
            with pytest.raises(RuntimeError):
                with db.transaction() as inner:
                    inner.execute("INSERT INTO settings VALUES ('inner', '1', 'x')")
                    raise RuntimeError
        keys = [r[0] for r in db.connection().execute("SELECT key FROM settings")]
        assert keys == ["outer"]
    finally:
        db.close()


def test_concurrent_writers_from_threads(tmp_path: Path) -> None:
    db = Database(tmp_path / "a.sqlite3")
    errors: list[BaseException] = []

    def writer(prefix: str) -> None:
        try:
            for index in range(50):
                with db.transaction() as conn:
                    conn.execute(
                        "INSERT INTO settings VALUES (?, '1', 'x')",
                        (f"{prefix}{index}",),
                    )
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(f"t{n}-",)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    try:
        assert errors == []
        assert (
            db.connection().execute("SELECT COUNT(*) FROM settings").fetchone()[0]
            == 200
        )
    finally:
        db.close()
    with pytest.raises(sqlite3.ProgrammingError):
        db.connection()
