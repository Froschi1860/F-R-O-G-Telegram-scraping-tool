from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from telethon.tl import types

from frog.collection.collector import CollectionConfig, collect_channel
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage import compat
from frog.storage.database import Database
from frog.storage.legacy_tinydb import file_sha256, import_legacy_tinydb, main
from frog.storage.runs import start_run
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    legacy_message_dict,
    make_message,
)

USER_ID = 987654321


def _source_messages() -> dict[int, list[types.Message]]:
    return {
        1001: [
            make_message(
                1,
                text="first https://example.org",
                views=10,
                entities=[types.MessageEntityUrl(offset=6, length=19)],
            ),
            make_message(2, text="from a user", from_user=USER_ID, views=3),
            make_message(
                3,
                text="forwarded",
                fwd_from=types.MessageFwdHeader(
                    date=T0 - timedelta(days=3),
                    from_id=types.PeerChannel(555),
                    channel_post=77,
                ),
                media=types.MessageMediaPhoto(
                    photo=types.Photo(
                        id=1,
                        access_hash=2,
                        file_reference=b"\x00\x01",
                        date=T0,
                        sizes=[],
                        dc_id=2,
                    )
                ),
                views=7,
            ),
        ],
        2002: [make_message(1, channel_id=2002, text="other channel", views=1)],
    }


def _write_legacy_file(path: Path) -> dict[int, list[types.Message]]:
    source = _source_messages()
    channels: dict[str, Any] = {}
    for channel_id, messages in source.items():
        msgs = {str(m.id): legacy_message_dict(m) for m in messages}
        last_access = (
            "2026-03-02 10:00:00 CET+0100" if channel_id == 1001 else "unparsable"
        )
        channels[str(channel_id)] = {
            "meta": {
                "refs": [f"@chan{channel_id}"],
                "last_msg_id": max(m.id for m in messages),
                "accessible": True,
                "last_access": last_access,
                "channel_users": [USER_ID],
            },
            "msgs": msgs,
        }
    channels["1001"]["msgs"]["4"] = {"type": "MessageEmpty", "id": 4}
    document = {
        "_default": {},
        "channels": channels,
        "name_id_map": {
            "1": {"channel_id": 1001, "channel_ref": "@chan1001"},
            "2": {"channel_id": 2002, "channel_ref": "Ärger-Kanal"},
        },
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    return source


@pytest.fixture
def legacy_file(tmp_path: Path) -> Path:
    path = tmp_path / "f-r-o-g_data.db"
    _write_legacy_file(path)
    return path


def _dump(db: Database) -> str:
    return "\n".join(db.connection().iterdump())


def test_import_counts_and_provenance(
    db: Database, pseudonymizer: Pseudonymizer, legacy_file: Path
) -> None:
    before = file_sha256(legacy_file)
    report = import_legacy_tinydb(db, pseudonymizer, legacy_file)
    assert not report.already_imported
    assert (
        report.channels,
        report.messages,
        report.skipped_messages,
        report.name_id_mappings,
    ) == (
        2,
        4,
        1,
        2,
    )
    assert any("MessageEmpty" in warning for warning in report.warnings)
    assert any("file modification time" in warning for warning in report.warnings)
    assert file_sha256(legacy_file) == before, "legacy file must stay untouched"
    run = (
        db.connection()
        .execute("SELECT * FROM scrape_runs WHERE run_id = ?", (report.run_id,))
        .fetchone()
    )
    assert (run["run_type"], run["status"]) == (
        "legacy_import",
        "completed_with_errors",
    )
    assert json.loads(run["config_json"])["source_sha256"] == before


def test_imported_values_are_utc_pseudonymised_and_flagged(
    db: Database, pseudonymizer: Pseudonymizer, legacy_file: Path
) -> None:
    import_legacy_tinydb(db, pseudonymizer, legacy_file)
    conn = db.connection()
    date_utc = conn.execute(
        "SELECT date_utc FROM messages WHERE channel_id = 1001 AND message_id = 1"
    ).fetchone()[0]
    assert date_utc == "2026-03-01T12:01:00.000000Z"
    snapshot = conn.execute(
        "SELECT * FROM engagement_snapshots WHERE channel_id = 1001 AND message_id = 1"
    ).fetchone()
    assert snapshot["timing_quality"] == "legacy_upper_bound"
    assert snapshot["source"] == "legacy_import"
    assert snapshot["scraped_at"] == "2026-03-02T09:00:00.000000Z"
    assert snapshot["views"] == 10
    assert str(USER_ID) not in _dump(db)
    assert conn.execute(
        "SELECT sender_user_key FROM messages WHERE message_id = 2 AND channel_id = 1001"
    ).fetchone()[0] == pseudonymizer.user(USER_ID)
    forward = conn.execute("SELECT * FROM message_forwards").fetchone()
    assert (forward["from_peer_id"], forward["orig_post_id"]) == (555, 77)
    assert (
        conn.execute("SELECT domain FROM message_urls").fetchone()[0] == "example.org"
    )
    assert (
        conn.execute(
            "SELECT last_msg_id FROM channels WHERE channel_id = 1001"
        ).fetchone()[0]
        == 3
    )


def test_import_is_idempotent_even_for_copies(
    db: Database, pseudonymizer: Pseudonymizer, legacy_file: Path, tmp_path: Path
) -> None:
    import_legacy_tinydb(db, pseudonymizer, legacy_file)
    assert import_legacy_tinydb(db, pseudonymizer, legacy_file).already_imported
    copy = tmp_path / "copy.db"
    copy.write_bytes(legacy_file.read_bytes())
    assert import_legacy_tinydb(db, pseudonymizer, copy).already_imported
    assert db.connection().execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 4


def test_failed_import_leaves_nothing_behind(
    db: Database,
    pseudonymizer: Pseudonymizer,
    legacy_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import frog.storage.legacy_tinydb as module

    original = module.record_observations
    calls = {"n": 0}

    def failing(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("disk full")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "record_observations", failing)
    with pytest.raises(RuntimeError):
        import_legacy_tinydb(db, pseudonymizer, legacy_file)
    for table in (
        "messages",
        "channels",
        "scrape_runs",
        "legacy_imports",
        "name_id_map",
    ):
        assert (
            db.connection().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        )
    monkeypatch.setattr(module, "record_observations", original)
    assert import_legacy_tinydb(db, pseudonymizer, legacy_file).messages == 4


def test_refetch_after_migration_is_not_an_edit(
    db: Database, pseudonymizer: Pseudonymizer, legacy_file: Path
) -> None:
    import_legacy_tinydb(db, pseudonymizer, legacy_file)
    channel = FakeChannel(1001)
    for message in _source_messages()[1001]:
        channel.add(message)
    channel.add(make_message(5, text="new after migration"))
    run_id = start_run(
        db,
        run_type="scrape",
        config={},
        pseudonymization_fingerprint=pseudonymizer.fingerprint,
    )
    result = asyncio.run(
        collect_channel(
            db=db,
            pseudonymizer=pseudonymizer,
            client=FakeTelegramClient(channel),
            channel_id=1001,
            run_id=run_id,
            account_key=None,
            config=CollectionConfig(force_full=True),
            clock=Clock(T0 + timedelta(days=60)),
        )
    )
    assert result.stats.new == 1
    assert result.stats.refetched == 3
    assert result.stats.edited == 0, "format change must not be mistaken for an edit"


def test_compat_export_after_migration(
    db: Database, pseudonymizer: Pseudonymizer, legacy_file: Path
) -> None:
    import_legacy_tinydb(db, pseudonymizer, legacy_file)
    msgs = compat.query_msgs_as_list(db, 1001)
    assert msgs is not None and [m["id"] for m in msgs] == [1, 2, 3]
    assert msgs[0]["date"] == "2026-03-01T13:01:00+01:00"
    assert msgs[0]["type"] == "Message"
    assert msgs[0]["frog_version"] == 1
    meta = compat.query_meta_data(db, 1001)
    assert meta is not None
    assert meta.refs() == ["@chan1001"]
    assert meta.as_dict()["channel_users"] == [pseudonymizer.user(USER_ID)]
    assert compat.query_all_mappings_sorted_by_ref(db) == [
        {"channel_ref": "@chan1001", "channel_id": 1001},
        {"channel_ref": "Ärger-Kanal", "channel_id": 2002},
    ]


def test_cli(
    tmp_path: Path, legacy_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "cli.sqlite3"
    key = tmp_path / "cli.key"
    assert main([str(legacy_file), str(target), str(key)]) == 0
    assert "Imported 4 messages" in capsys.readouterr().out
    assert key.exists() and os.path.getsize(key) == 64
    assert main([str(legacy_file), str(target), str(key)]) == 0
    assert "Already imported" in capsys.readouterr().out
