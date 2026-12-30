"""SQLite connection management and schema migrations.

* One connection per thread (FROG runs one scraper thread per account).
* WAL journal: readers (UI) never block the writer (scraper).
* Writes are serialised with a process-wide lock and ``BEGIN IMMEDIATE``;
  nested :meth:`Database.transaction` calls use savepoints.
* Migrations are applied atomically and recorded in ``schema_migrations``.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.schema import MIGRATIONS, Migration


class MigrationError(RuntimeError):
    """The database schema is newer than this FROG version or a migration failed."""


class _ThreadState(threading.local):
    connection: sqlite3.Connection | None = None
    depth: int = 0


class Database:
    """Thread-aware access to one FROG SQLite database file."""

    def __init__(self, path: str | Path, *, timeout: float = 30.0) -> None:
        resolved = Path(path)
        if str(path) == ":memory:" or str(path).startswith("file:"):
            raise ValueError(
                "FROG needs a file-based database (one connection per thread); "
                "use a temporary file in tests"
            )
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self._path = resolved
        self._timeout = timeout
        self._state = _ThreadState()
        self._write_lock = threading.RLock()
        self._registry_lock = threading.Lock()
        self._connections: list[sqlite3.Connection] = []
        self._closed = False
        try:
            self.migrate()
        except BaseException:
            self.close()
            raise

    @property
    def path(self) -> Path:
        return self._path

    # ------------------------------------------------------------------ #
    # Connections
    # ------------------------------------------------------------------ #

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._path,
            timeout=self._timeout,
            isolation_level=None,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {int(self._timeout * 1000)}")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        with self._registry_lock:
            self._connections.append(connection)
        return connection

    def connection(self) -> sqlite3.Connection:
        """The calling thread's connection (autocommit mode, for reads)."""
        if self._closed:
            raise sqlite3.ProgrammingError("database is closed")
        if self._state.connection is None:
            self._state.connection = self._open()
        return self._state.connection

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Atomic write block; nested calls become savepoints."""
        connection = self.connection()
        with self._write_lock:
            depth = self._state.depth
            savepoint = f"frog_sp_{depth}"
            if depth == 0:
                connection.execute("BEGIN IMMEDIATE")
            else:
                connection.execute(f"SAVEPOINT {savepoint}")
            self._state.depth = depth + 1
            try:
                yield connection
            except BaseException:
                if depth == 0:
                    connection.execute("ROLLBACK")
                else:
                    connection.execute(f"ROLLBACK TO {savepoint}")
                    connection.execute(f"RELEASE {savepoint}")
                raise
            else:
                if depth == 0:
                    connection.execute("COMMIT")
                else:
                    connection.execute(f"RELEASE {savepoint}")
            finally:
                self._state.depth = depth

    def close(self) -> None:
        """Close all connections opened by this instance (all threads)."""
        with self._registry_lock:
            connections, self._connections = self._connections, []
        for connection in connections:
            connection.close()
        self._state.connection = None
        self._closed = True

    # ------------------------------------------------------------------ #
    # Migrations
    # ------------------------------------------------------------------ #

    def schema_version(self) -> int:
        row = (
            self.connection()
            .execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
            )
            .fetchone()
        )
        if row is None:
            return 0
        version = (
            self.connection()
            .execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
            .fetchone()[0]
        )
        return int(version)

    def migrate(self) -> list[int]:
        """Apply all pending migrations; returns the versions applied."""
        connection = self.connection()
        with self._write_lock:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version INTEGER PRIMARY KEY,"
                " name TEXT NOT NULL,"
                " applied_at TEXT NOT NULL)"
            )
            current = self.schema_version()
            latest = MIGRATIONS[-1].version
            if current > latest:
                raise MigrationError(
                    f"database schema version {current} is newer than this FROG "
                    f"version supports ({latest}); please update FROG"
                )
            applied: list[int] = []
            for migration in MIGRATIONS:
                if migration.version > current:
                    self._apply(connection, migration)
                    applied.append(migration.version)
            self._reject_prerelease_layout(connection)
            return applied

    def _reject_prerelease_layout(self, connection: sqlite3.Connection) -> None:
        """Refuse databases from the unreleased first Baustein-1 draft.

        That draft pseudonymised user IDs at ingest (column ``sender_user_key``);
        the data cannot be converted back to original identifiers.
        """
        columns = {row[1] for row in connection.execute("PRAGMA table_info(messages)")}
        if "sender_user_key" in columns:
            raise MigrationError(
                f"{self._path} was created by a pre-release FROG build that "
                "pseudonymised user IDs during collection. Delete this file: on the "
                "next start the v1.0 data are imported again from the untouched "
                "f-r-o-g_data.db, now with original identifiers."
            )

    @staticmethod
    def _apply(connection: sqlite3.Connection, migration: Migration) -> None:
        applied_at = to_utc_iso(utc_now())
        script = (
            "BEGIN IMMEDIATE;\n"
            f"{migration.sql}\n"
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES "
            f"({int(migration.version)}, '{migration.name}', '{applied_at}');\n"
            "COMMIT;"
        )
        try:
            connection.executescript(script)
        except sqlite3.Error as exc:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise MigrationError(
                f"migration {migration.version} ({migration.name}) failed: {exc}"
            ) from exc
