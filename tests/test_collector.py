from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

import pytest
from telethon.errors import ChannelPrivateError, FloodWaitError

from frog.collection.collector import (
    CollectionConfig,
    ChannelCollectionResult,
    collect_channel,
)
from frog.storage import channels
from frog.storage.database import Database
from frog.storage.runs import start_run
from tests.fakes import T0, Clock, FakeChannel, FakeTelegramClient, make_message

CHANNEL = 1001


def _channel(count: int, **kwargs: Any) -> FakeChannel:
    channel = FakeChannel(CHANNEL, **kwargs)
    for message_id in range(1, count + 1):
        channel.add(
            make_message(message_id, text=f"post {message_id}", views=message_id)
        )
    return channel


def _collect(
    db: Database,
    client: FakeTelegramClient,
    run_id: str,
    clock: Clock,
    config: CollectionConfig | None = None,
    should_abort: Any = lambda: False,
) -> ChannelCollectionResult:
    return asyncio.run(
        collect_channel(
            db=db,
            client=client,
            channel_id=CHANNEL,
            run_id=run_id,
            account_key="a_test",
            config=config or CollectionConfig(batch_size=10),
            should_abort=should_abort,
            clock=clock,
        )
    )


def _new_run(db: Database) -> str:
    return start_run(db, run_type="scrape", config={})


def _count(db: Database, sql: str, *params: object) -> int:
    return int(db.connection().execute(sql, params).fetchone()[0])


def test_first_and_incremental_collection(db: Database, run_id: str) -> None:
    channel = _channel(25)
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(hours=1))
    result = _collect(db, client, run_id, clock)
    assert (result.status, result.stop_reason, result.stats.new) == (
        "completed",
        "exhausted",
        25,
    )
    assert channels.get_watermark(db, CHANNEL) == 25
    record = channels.get_channel(db, CHANNEL)
    assert (
        record is not None
        and record.username == "testchannel"
        and record.title == "Test Channel"
    )

    for message_id in (26, 27):
        channel.add(make_message(message_id, text="new"))
    clock.advance(minutes=30)
    client.calls.clear()
    second = _collect(db, client, _new_run(db), clock)
    assert second.stats.new == 2 and second.stats.refetched == 0
    assert client.calls[0]["min_id"] == 25
    assert channels.get_watermark(db, CHANNEL) == 27
    row = (
        db.connection()
        .execute(
            "SELECT status, stop_reason, watermark_before, watermark_after, new_messages "
            "FROM scrape_run_channels ORDER BY id DESC LIMIT 1"
        )
        .fetchone()
    )
    assert tuple(row) == ("completed", "exhausted", 25, 27, 2)


def test_abort_does_not_advance_the_watermark(db: Database, run_id: str) -> None:
    client = FakeTelegramClient(_channel(30))
    calls = {"n": 0}

    def abort_after_first_batch() -> bool:
        calls["n"] += 1
        return calls["n"] > 1

    result = _collect(
        db,
        client,
        run_id,
        Clock(T0 + timedelta(hours=1)),
        should_abort=abort_after_first_batch,
    )
    assert (result.status, result.stats.new) == ("aborted", 10)
    assert (
        channels.get_watermark(db, CHANNEL) == 0
    ), "gap 1..20 must be fetched next time"
    follow_up = _collect(
        db,
        client,
        _new_run(db),
        Clock(T0 + timedelta(hours=2)),
    )
    assert follow_up.stats.new == 20 and follow_up.stats.refetched == 10
    assert channels.get_watermark(db, CHANNEL) == 30


def test_date_bounds_and_message_limit(db: Database, run_id: str) -> None:
    channel = FakeChannel(CHANNEL)
    for day in range(10):
        channel.add(make_message(day + 1, date=T0 + timedelta(days=day)))
    client = FakeTelegramClient(channel)
    config = CollectionConfig(
        batch_size=3, start_date=date(2026, 3, 3), end_date=date(2026, 3, 7)
    )
    result = _collect(db, client, run_id, Clock(T0 + timedelta(days=20)), config)
    ids = [
        r[0]
        for r in db.connection().execute("SELECT message_id FROM messages ORDER BY 1")
    ]
    assert ids == [3, 4, 5, 6, 7]
    assert result.stop_reason == "start_date"

    limited = FakeTelegramClient(_channel(50))
    other = Database(db.path.with_name("other.sqlite3"))
    try:
        other_run = _new_run(other)
        res = _collect(
            other,
            limited,
            other_run,
            Clock(T0 + timedelta(days=1)),
            CollectionConfig(batch_size=7, max_messages=12),
        )
        assert (res.stats.new, res.stop_reason) == (12, "max_messages")
        assert _count(other, "SELECT MIN(message_id) FROM messages") == 39
    finally:
        other.close()


def test_rechecks_capture_engagement_edits_and_deletions(
    db: Database, run_id: str
) -> None:
    channel = _channel(5)
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(hours=1))
    _collect(db, client, run_id, clock)

    # Two days later: views grew, one post edited, one deleted.
    channel.messages[1] = make_message(1, text="post 1", views=500)
    channel.messages[2] = make_message(
        2, text="post 2 (corrected)", views=80, edit_date=T0 + timedelta(days=1)
    )
    del channel.messages[3]
    clock.advance(days=2)
    result = _collect(db, client, _new_run(db), clock)
    assert result.stats.rechecked == 4
    assert result.stats.edited == 1
    assert result.stats.deleted == 1
    views = [
        r[0]
        for r in db.connection().execute(
            "SELECT views FROM engagement_snapshots WHERE message_id = 1 ORDER BY scraped_at"
        )
    ]
    assert views == [1, 500]
    assert (
        _count(db, "SELECT COUNT(*) FROM message_events WHERE event_type = 'deleted'")
        == 1
    )
    assert _count(db, "SELECT current_version FROM messages WHERE message_id = 2") == 2

    # Nothing is due again until the 7-day threshold.
    clock.advance(days=1)
    again = _collect(db, client, _new_run(db), clock)
    assert again.stats.rechecked == 0


def test_full_recheck_audits_every_message(db: Database, run_id: str) -> None:
    channel = _channel(12)
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(hours=1))
    _collect(db, client, run_id, clock)
    del channel.messages[4]
    clock.advance(minutes=10)
    result = _collect(
        db,
        client,
        _new_run(db),
        clock,
        CollectionConfig(batch_size=10, full_recheck=True),
    )
    assert (result.stats.rechecked, result.stats.deleted) == (11, 1)


def test_private_channel_is_logged_and_reraised(db: Database, run_id: str) -> None:
    client = FakeTelegramClient(_channel(3, private=True))
    with pytest.raises(ChannelPrivateError):
        _collect(db, client, run_id, Clock(T0))
    record = channels.get_channel(db, CHANNEL)
    assert record is not None and record.accessible is False
    row = (
        db.connection()
        .execute("SELECT status, error_type FROM scrape_run_channels")
        .fetchone()
    )
    assert tuple(row) == ("private", "ChannelPrivateError")


def test_flood_wait_is_logged_and_reraised(db: Database, run_id: str) -> None:
    client = FakeTelegramClient(_channel(3, flood_wait=42))
    with pytest.raises(FloodWaitError):
        _collect(db, client, run_id, Clock(T0))
    assert (
        db.connection().execute("SELECT status FROM scrape_run_channels").fetchone()[0]
        == "flood_wait"
    )


def test_config_validation_and_legacy_mapping() -> None:
    with pytest.raises(ValueError):
        CollectionConfig(batch_size=0)
    with pytest.raises(ValueError):
        CollectionConfig(recheck_hours=(0,))
    with pytest.raises(ValueError):
        CollectionConfig(start_date=date(2026, 2, 1), end_date=date(2026, 1, 1))
    legacy = {
        "limit": 100,
        "start_date": date(2026, 1, 1),
        "offset_date": None,
        "total_count_limit": 300,
        "force_full": False,
    }
    config = CollectionConfig.from_legacy_cfg(legacy)
    assert (config.start_date, config.max_messages, config.recheck_hours) == (
        date(2026, 1, 1),
        300,
        (1, 6, 24, 168, 720),
    )
    draft = CollectionConfig.from_legacy_cfg({**legacy, "recheck_days": [1, 7]})
    assert draft.recheck_hours == (24.0, 168.0)
    forced = CollectionConfig.from_legacy_cfg({**legacy, "force_full": True})
    assert (forced.start_date, forced.max_messages, forced.force_full) == (
        None,
        0,
        True,
    )
    assert config.to_json_dict()["start_date"] == "2026-01-01"


def test_abort_during_rechecks_stops_without_false_deletions(
    db: Database, run_id: str
) -> None:
    channel = _channel(250)
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(hours=1))
    _collect(db, client, run_id, clock, CollectionConfig(batch_size=100))
    for message_id in (10, 200):
        del channel.messages[message_id]
    clock.advance(days=2)
    client.calls.clear()

    def abort_once_rechecks_started() -> bool:
        # The user presses "Abort" while the first ID re-request is running.
        return any(call["ids"] is not None for call in client.calls)

    result = _collect(
        db,
        client,
        _new_run(db),
        clock,
        CollectionConfig(batch_size=100),
        should_abort=abort_once_rechecks_started,
    )
    assert result.status == "aborted"
    id_requests = [call for call in client.calls if call["ids"] is not None]
    assert len(id_requests) == 1, "no further re-check chunks after the abort"
    assert result.stats.rechecked == 99
    # Only the chunk that was actually re-requested can produce a deletion.
    assert result.stats.deleted == 1
    assert (
        _count(db, "SELECT COUNT(*) FROM message_events WHERE event_type = 'deleted'")
        == 1
    )
    assert channels.get_watermark(db, CHANNEL) == 250, "fetch itself was complete"
    assert (
        _count(
            db,
            "SELECT COUNT(*) FROM scrape_run_channels "
            "WHERE channel_id = ? AND status = 'aborted'",
            CHANNEL,
        )
        == 1
    )
    # The rest of the due re-checks simply happen in the next run.
    follow_up = _collect(
        db, client, _new_run(db), clock, CollectionConfig(batch_size=100)
    )
    assert follow_up.status == "completed"
    assert follow_up.stats.deleted == 1
