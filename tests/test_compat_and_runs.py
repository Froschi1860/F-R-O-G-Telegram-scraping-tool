from __future__ import annotations

import json
import time
from datetime import timedelta

import pytest

from frog.collection.normalize import RAW_FORMAT_TELETHON, normalize_message
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage import channels, compat
from frog.storage.database import Database
from frog.storage.messages import IngestStats, record_observations
from frog.storage.runs import (
    add_seeds,
    environment_info,
    finish_channel,
    finish_run,
    methods_summary,
    run_summary,
    start_channel,
    start_run,
)
from tests.fakes import T0, make_message


def test_channel_meta_roundtrip(db: Database) -> None:
    assert compat.query_meta_data(db, 5) is None
    meta = compat.ChannelMeta()
    meta.add_ref("@five")
    meta.add_ref("@five")
    meta.set_last_access(time.localtime(1_700_000_000))
    compat.save_meta_data(db, 5, meta)
    loaded = compat.query_meta_data(db, 5)
    assert loaded is not None
    assert loaded.refs() == ["@five"]
    assert loaded.last_access() == "2023-11-14T22:13:20.000000Z"
    assert loaded.accessible() is True
    assert compat.channel_is_known(db, 5)
    copy = compat.ChannelMeta(queried_meta=loaded.as_dict())
    assert copy.as_dict() == loaded.as_dict()


def test_compat_messages_and_deletion(db: Database, run_id: str) -> None:
    channels.ensure_channel(db, 7, T0)
    message = normalize_message(
        make_message(1, channel_id=7, text="hello", views=3).to_dict(),
        raw_format=RAW_FORMAT_TELETHON,
    )
    record_observations(
        db, 7, [message], run_id=run_id, observed_at=T0 + timedelta(hours=1)
    )
    msgs = compat.query_msgs(db, 7)
    assert msgs is not None and list(msgs) == ["1"]
    exported = msgs["1"]
    assert exported["type"] == "Message"
    assert exported["peer_id"] == {"type": "PeerChannel", "channel_id": 7}
    assert exported["date"] == "2026-03-01T13:01:00+01:00"
    assert compat.query_msgs(db, 999) is None
    assert compat.delete_msgs(db, 7) is True
    assert compat.query_msgs(db, 7) == {}
    assert compat.delete_msgs(db, 999) is False
    assert compat.delete_channel(db, 7) is True
    assert compat.query_meta_data(db, 7) is None


def test_name_id_map(db: Database) -> None:
    compat.save_name_id_mapping(db, compat.NameIdMap("b-ref", 2))
    compat.save_name_id_mapping(db, compat.NameIdMap("A-ref", 1))
    mapping = compat.query_name_id_mapping(db, "b-ref")
    assert mapping is not None and mapping.channel_id() == 2
    assert [m["channel_ref"] for m in compat.query_all_mappings_sorted_by_ref(db)] == [
        "A-ref",
        "b-ref",
    ]
    assert compat.delete_mappings_by_id(db, 2) is True
    assert compat.delete_mappings_by_id(db, 2) is False
    with pytest.raises(ValueError):
        compat.save_name_id_mapping(db, compat.NameIdMap("x"))


def test_run_lifecycle_and_methods_summary(
    db: Database, pseudonymizer: Pseudonymizer
) -> None:
    run_id = start_run(
        db,
        run_type="scrape",
        config={"recheck_days": [1, 7, 30], "start_date": T0.date()},
        seeds=["@a", "@b"],
        accounts=[
            pseudonymizer.account("+49 151 000"),
            pseudonymizer.account("+49151000"),
        ],
        started_at=T0,
    )
    add_seeds(db, run_id, ["@c"], T0)
    row_id = start_channel(
        db, run_id, 1, account_key="a_x", started_at=T0, watermark_before=0
    )
    finish_channel(
        db,
        row_id,
        status="completed",
        finished_at=T0 + timedelta(minutes=1),
        stats=IngestStats(new=10, rechecked=2, edited=1, deleted=1),
        watermark_after=10,
        stop_reason="exhausted",
    )
    row_id = start_channel(
        db, run_id, 2, account_key="a_x", started_at=T0, watermark_before=0
    )
    finish_channel(
        db,
        row_id,
        status="private",
        finished_at=T0,
        stats=IngestStats(),
        watermark_after=None,
        error_type="ChannelPrivateError",
    )
    with pytest.raises(ValueError):
        finish_channel(
            db,
            row_id,
            status="running",
            finished_at=T0,
            stats=IngestStats(),
            watermark_after=None,
        )
    assert (
        finish_run(
            db,
            run_id,
            status="completed_with_errors",
            finished_at=T0 + timedelta(minutes=5),
        )
        is True
    )
    assert finish_run(db, run_id, status="completed") is False

    summary = run_summary(db, run_id)
    assert summary.seeds == ("@a", "@b", "@c")
    assert summary.channel_status_counts == {"completed": 1, "private": 1}
    assert summary.totals["new_messages"] == 10
    assert json.loads(summary.run["accounts_json"]) == [
        pseudonymizer.account("+49151000")
    ]
    assert json.loads(summary.run["config_json"])["start_date"] == "2026-03-01"

    text = methods_summary(db, run_id)
    assert "3 channel reference(s)" in text
    assert "2 channel(s) were processed (1 completed, 1 private)" in text
    assert "10 new messages" in text and "1 edits" in text
    assert "Identifiers were stored as delivered by Telegram" in text
    with pytest.raises(KeyError):
        run_summary(db, "missing")


def test_environment_info() -> None:
    info = environment_info()
    assert info["tool_version"]
    assert info["telethon_version"] == "1.46.0"
    assert info["sqlite_version"]


def test_invalid_run_arguments(db: Database, pseudonymizer: Pseudonymizer) -> None:
    with pytest.raises(ValueError):
        start_run(
            db,
            run_type="magic",
            config={},
        )
    run_id = start_run(
        db,
        run_type="recheck",
        config={},
    )
    with pytest.raises(ValueError):
        finish_run(db, run_id, status="running")


def test_build_info_overrides_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types as pytypes

    from frog.storage import runs

    module = pytypes.ModuleType("frog._build_info")
    module.GIT_COMMIT = "abc123"  # type: ignore[attr-defined]
    module.GIT_DIRTY = True  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "frog._build_info", module)
    import frog

    monkeypatch.setattr(frog, "_build_info", module, raising=False)
    assert runs._git_commit() == "abc123-dirty"
    monkeypatch.delitem(sys.modules, "frog._build_info")
    monkeypatch.delattr(frog, "_build_info")
    assert runs._built_commit() is None
