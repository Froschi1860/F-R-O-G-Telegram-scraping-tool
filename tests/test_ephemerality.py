"""Baustein 1b: monitoring, ID gaps, reconstruction, TTL, channel events, media."""

from __future__ import annotations

import asyncio
import csv
import hashlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from telethon.errors import ChannelInvalidError, ChannelPrivateError
from telethon.tl import types

from frog.collection.collector import CollectionConfig, collect_channel
from frog.collection.monitor import run_monitor, run_monitor_cycle
from frog.storage.database import Database
from frog.storage.dataset_export import ExportOptionsError, export_dataset
from frog.storage.messages import due_rechecks
from frog.storage.privacy import ExportPrivacy
from frog.storage.quality import channel_quality, quality_markdown
from frog.storage.runs import methods_summary, start_run
from frog.storage.schema import MIGRATIONS
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    document_media,
    make_message,
    photo_media,
)

ORIGIN = 1001
OTHER = 2002


def _run(db: Database) -> str:
    return start_run(db, run_type="scrape", config={})


def _collect(
    db: Database,
    client: FakeTelegramClient,
    channel_id: int,
    clock: Clock,
    config: CollectionConfig | None = None,
) -> Any:
    return asyncio.run(
        collect_channel(
            db=db,
            client=client,
            channel_id=channel_id,
            run_id=_run(db),
            account_key=None,
            config=config or CollectionConfig(),
            clock=clock,
        )
    )


def _rows(folder: Path, name: str) -> list[dict[str, str]]:
    with (folder / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _scalar(db: Database, sql: str, *params: object) -> Any:
    return db.connection().execute(sql, params).fetchone()[0]


# 4. Self-destruct timers -------------------------------------------------------


def test_expired_messages_are_not_counted_as_deletions(db: Database) -> None:
    channel = FakeChannel(ORIGIN)
    channel.add(make_message(1, text="timer", ttl_period=3600))
    channel.add(make_message(2, text="normal"))
    channel.add(make_message(3, text="timer, deleted early", ttl_period=86400))
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(minutes=10))
    _collect(db, client, ORIGIN, clock)
    for message_id in (1, 2, 3):
        del channel.messages[message_id]
    clock.advance(hours=2)
    result = _collect(db, client, ORIGIN, clock)
    assert (result.stats.expired, result.stats.deleted) == (1, 2)
    causes = dict(
        db.connection().execute("SELECT message_id, disappearance_cause FROM messages")
    )
    assert causes == {1: "ttl_expired", 2: "deleted", 3: "deleted"}
    events = [
        r[0]
        for r in db.connection().execute(
            "SELECT event_type FROM message_events ORDER BY message_id"
        )
    ]
    assert events == ["expired", "deleted", "deleted"]


# 5. Channel events --------------------------------------------------------------


def test_channel_accessibility_history(db: Database) -> None:
    channel = FakeChannel(ORIGIN)
    channel.add(make_message(1))
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(hours=1))
    _collect(db, client, ORIGIN, clock)
    channel.private = True
    clock.advance(hours=1)
    with pytest.raises(ChannelPrivateError):
        _collect(db, client, ORIGIN, clock)
    channel.private = False
    clock.advance(hours=1)
    _collect(db, client, ORIGIN, clock)
    channel.missing = True
    clock.advance(hours=1)
    with pytest.raises(ChannelInvalidError):
        _collect(db, client, ORIGIN, clock)
    events = [
        tuple(r)
        for r in db.connection().execute(
            "SELECT event_type, reason FROM channel_events ORDER BY event_id"
        )
    ]
    assert events == [
        ("inaccessible", "private"),
        ("accessible", "collected"),
        ("inaccessible", "not_found"),
    ]


# 1. Hour-based re-checks and monitoring -------------------------------------------


def test_hour_based_rechecks(db: Database) -> None:
    channel = FakeChannel(ORIGIN)
    channel.add(make_message(1, date=T0, views=1))
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(minutes=5))
    _collect(db, client, ORIGIN, clock)
    assert due_rechecks(db, ORIGIN, now=T0 + timedelta(minutes=50)) == []
    assert due_rechecks(db, ORIGIN, now=T0 + timedelta(hours=1, minutes=1)) == [1]
    channel.messages[1] = make_message(1, date=T0, views=40)
    clock.now = T0 + timedelta(hours=1, minutes=2)
    assert _collect(db, client, ORIGIN, clock).stats.rechecked == 1
    clock.now = T0 + timedelta(hours=6, minutes=1)
    assert _collect(db, client, ORIGIN, clock).stats.rechecked == 1
    ages = [
        r[0] // 60
        for r in db.connection().execute(
            "SELECT age_seconds FROM engagement_snapshots ORDER BY scraped_at"
        )
    ]
    assert ages == [5, 62, 361]


def test_monitor_catches_messages_before_deletion(db: Database) -> None:
    channel = FakeChannel(ORIGIN)
    channel.add(make_message(1, date=T0))
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(minutes=1))
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds=seconds)
        if len(sleeps) == 1:  # a message is posted and deleted between cycles
            channel.add(make_message(2, date=clock.now - timedelta(minutes=10)))
        if len(sleeps) == 2:
            del channel.messages[2]

    reports = asyncio.run(
        run_monitor(
            db=db,
            client=client,
            channel_ids=[ORIGIN],
            config=CollectionConfig(),
            interval_minutes=30,
            cycles=4,
            clock=clock,
            sleep=fake_sleep,
        )
    )
    # Cycle 3 is too early (message younger than the 1-hour re-check),
    # cycle 4 re-checks it and detects the deletion.
    assert len(reports) == 4 and sleeps == [1800.0] * 3
    assert [r.new_messages for r in reports] == [1, 1, 0, 0]
    assert _scalar(
        db, "SELECT disappearance_cause FROM messages WHERE message_id = 2"
    ) == ("deleted")
    configs = [
        r[0] for r in db.connection().execute("SELECT config_json FROM scrape_runs")
    ]
    assert all('"mode": "monitor"' in c for c in configs)


def test_monitor_cycle_survives_failing_channels(db: Database) -> None:
    good = FakeChannel(ORIGIN)
    good.add(make_message(1))
    flooded = FakeChannel(OTHER, username="other", flood_wait=5)
    waited: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    report = asyncio.run(
        run_monitor_cycle(
            db=db,
            client=FakeTelegramClient(flooded, good),
            channel_ids=[OTHER, ORIGIN],
            config=CollectionConfig(),
            clock=Clock(T0 + timedelta(hours=1)),
            sleep=fake_sleep,
        )
    )
    assert waited == [5.0]
    assert report.new_messages == 1
    assert set(report.failures) == {OTHER}
    assert _scalar(db, "SELECT status FROM scrape_runs") == "completed_with_errors"
    with pytest.raises(ValueError):
        asyncio.run(
            run_monitor(
                db=db,
                client=FakeTelegramClient(good),
                channel_ids=[ORIGIN],
                config=CollectionConfig(),
                interval_minutes=0,
            )
        )


# 2./3. ID gaps, quality, reconstruction -----------------------------------------------


@pytest.fixture
def zombie_db(db: Database) -> Database:
    origin = FakeChannel(ORIGIN, username="origin")
    for message_id in range(1, 11):
        if message_id not in (4, 5):  # deleted before FROG ever saw them
            origin.add(
                make_message(message_id, date=T0 + timedelta(minutes=message_id))
            )
    other = FakeChannel(OTHER, username="other")
    # 4: gap inside the collected range, 7: deleted later, 99: never collected
    for copy_id, original in ((1, 4), (2, 7), (3, 99)):
        other.add(
            make_message(
                copy_id,
                channel_id=OTHER,
                text=f"copy of {original}",
                fwd_from=types.MessageFwdHeader(
                    date=T0 + timedelta(minutes=original),
                    from_id=types.PeerChannel(ORIGIN),
                    channel_post=original,
                ),
            )
        )
    client = FakeTelegramClient(origin, other)
    clock = Clock(T0 + timedelta(hours=2))
    _collect(db, client, ORIGIN, clock)
    _collect(db, client, OTHER, clock)
    del origin.messages[7]
    clock.advance(hours=24)
    _collect(db, client, ORIGIN, clock)
    return db


def test_quality_indicators(zombie_db: Database) -> None:
    quality = {q.channel_id: q for q in channel_quality(zombie_db)}[ORIGIN]
    assert (quality.min_message_id, quality.max_message_id, quality.id_span) == (
        1,
        10,
        10,
    )
    assert (quality.observed_messages, quality.never_observed_ids) == (8, 2)
    assert quality.id_coverage == pytest.approx(0.8)
    assert (quality.deleted_after_observation, quality.deleted_text) == (1, 1)
    assert (
        quality.reconstructable_never_observed,
        quality.reconstructable_deleted,
    ) == (
        1,
        1,
    )
    assert quality.lag_median_hours is not None and 1.8 < quality.lag_median_hours < 2
    gaps = [
        tuple(r)
        for r in zombie_db.connection().execute(
            "SELECT channel_id, gap_start, gap_end, missing_ids FROM v_id_gaps"
        )
    ]
    assert gaps == [(ORIGIN, 4, 5, 2)]
    text = quality_markdown([quality])
    assert "2 IDs (20.0%) were never observed" in text
    assert "reconstruction of 2 missing messages" in text


def test_methods_summary_reports_quality(zombie_db: Database) -> None:
    run_id = (
        zombie_db.connection()
        .execute(
            "SELECT run_id FROM scrape_run_channels WHERE channel_id = ? ORDER BY id DESC",
            (ORIGIN,),
        )
        .fetchone()[0]
    )
    assert "were never observed" in methods_summary(zombie_db, run_id)


def test_reconstruction_and_redaction_in_export(
    zombie_db: Database, tmp_path: Path
) -> None:
    privacy = ExportPrivacy.disabled()
    plain = export_dataset(zombie_db, tmp_path, privacy, clock=Clock(T0)).path
    assert not (plain / "reconstructed_messages.csv").exists()
    assert {r["gap_start"] for r in _rows(plain, "id_gaps")} == {"4"}
    assert any(r["channel_id"] == str(ORIGIN) for r in _rows(plain, "quality_channels"))

    with_zombies = export_dataset(
        zombie_db,
        tmp_path,
        privacy,
        include_reconstructions=True,
        clock=Clock(T0 + timedelta(seconds=1)),
    ).path
    zombies = {
        (r["message_id"], r["original_status"], r["text"])
        for r in _rows(with_zombies, "reconstructed_messages")
    }
    assert zombies == {
        ("4", "missing_in_range", "copy of 4"),
        ("7", "deleted", "copy of 7"),
        ("99", "outside_collected_range", "copy of 99"),
    }

    redacted = export_dataset(
        zombie_db,
        tmp_path,
        privacy,
        redact_deleted=True,
        clock=Clock(T0 + timedelta(seconds=2)),
    ).path
    message_7 = [
        r
        for r in _rows(redacted, "messages")
        if r["channel_id"] == str(ORIGIN) and r["message_id"] == "7"
    ][0]
    assert (message_7["text"], message_7["disappearance_cause"]) == ("", "deleted")
    version_7 = [
        r
        for r in _rows(redacted, "message_versions")
        if r["channel_id"] == str(ORIGIN) and r["message_id"] == "7"
    ][0]
    assert version_7["raw_json"] == ""
    readme = (redacted / "README.md").read_text(encoding="utf-8")
    assert "Content of disappeared messages redacted: yes" in readme

    with pytest.raises(ExportOptionsError):
        export_dataset(
            zombie_db,
            tmp_path,
            privacy,
            include_reconstructions=True,
            redact_deleted=True,
        )


# 6. Media ------------------------------------------------------------------------


def test_media_metadata_without_download(db: Database) -> None:
    channel = FakeChannel(ORIGIN)
    channel.add(make_message(1, media=photo_media(111, size=2048)))
    channel.add(make_message(2, media=document_media(222, file_name="clip.mp4")))
    client = FakeTelegramClient(channel)
    _collect(db, client, ORIGIN, Clock(T0 + timedelta(hours=1)))
    rows = {
        r["message_id"]: dict(r)
        for r in db.connection().execute("SELECT * FROM message_media")
    }
    assert (rows[1]["category"], rows[1]["tg_file_id"], rows[1]["size_bytes"]) == (
        "photo",
        111,
        2048,
    )
    assert (rows[2]["category"], rows[2]["duration_s"], rows[2]["file_name"]) == (
        "video",
        12.5,
        "clip.mp4",
    )
    assert {r["download_status"] for r in rows.values()} == {"not_requested"}
    assert client.downloads == []


def test_media_download_filters_dedupe_and_failures(
    db: Database, tmp_path: Path
) -> None:
    origin = FakeChannel(ORIGIN)
    other = FakeChannel(OTHER, username="other")
    origin.add(make_message(1, media=photo_media(111)))
    origin.add(
        make_message(2, media=document_media(222, mime="application/pdf", video=False))
    )
    origin.add(make_message(3, media=document_media(333, size=50 * 1024 * 1024)))
    origin.add(make_message(4, media=photo_media(444)))
    other.add(make_message(1, channel_id=OTHER, media=photo_media(111)))
    origin.files = {1: b"photo-bytes", 4: b"x"}
    origin.failing_downloads = {4}
    other.files = {1: b"photo-bytes"}
    client = FakeTelegramClient(origin, other)
    config = CollectionConfig(
        media_download=True,
        media_dir=str(tmp_path / "media"),
        media_categories=("photo", "video"),
        media_max_mb=10,
    )
    result = _collect(db, client, ORIGIN, Clock(T0 + timedelta(hours=1)), config)
    _collect(db, client, OTHER, Clock(T0 + timedelta(hours=1)), config)
    status = {
        (r[0], r[1]): r[2]
        for r in db.connection().execute(
            "SELECT channel_id, message_id, download_status FROM message_media"
        )
    }
    assert status == {
        (ORIGIN, 1): "downloaded",
        (ORIGIN, 2): "skipped_type",
        (ORIGIN, 3): "skipped_size",
        (ORIGIN, 4): "failed",
        (OTHER, 1): "downloaded",
    }
    assert result.stats.media_downloaded == 1
    assert sorted(client.downloads) == [1, 4], "same Telegram file is downloaded once"
    digest = hashlib.sha256(b"photo-bytes").hexdigest()
    path = _scalar(
        db,
        "SELECT local_path FROM message_media WHERE channel_id = ? "
        "AND message_id = 1",
        OTHER,
    )
    assert path == f"{digest[:2]}/{digest}.jpg"
    assert (tmp_path / "media" / path).read_bytes() == b"photo-bytes"
    with pytest.raises(ValueError):
        CollectionConfig(media_download=True)
    with pytest.raises(ValueError):
        CollectionConfig(media_categories=("hologram",))


def test_edit_with_new_media_resets_download(db: Database, tmp_path: Path) -> None:
    channel = FakeChannel(ORIGIN)
    channel.add(make_message(1, media=photo_media(111)))
    channel.files = {1: b"first"}
    client = FakeTelegramClient(channel)
    config = CollectionConfig(media_download=True, media_dir=str(tmp_path))
    clock = Clock(T0 + timedelta(minutes=5))
    _collect(db, client, ORIGIN, clock, config)
    channel.messages[1] = make_message(
        1, media=photo_media(999), edit_date=T0 + timedelta(minutes=30)
    )
    channel.files = {1: b"second"}
    clock.advance(hours=1)
    _collect(db, client, ORIGIN, clock, config)
    row = (
        db.connection()
        .execute("SELECT tg_file_id, sha256 FROM message_media")
        .fetchone()
    )
    assert (row[0], row[1]) == (999, hashlib.sha256(b"second").hexdigest())


# Migration ------------------------------------------------------------------------


def test_upgrade_from_schema_3_keeps_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "old.sqlite3"
    monkeypatch.setattr("frog.storage.database.MIGRATIONS", MIGRATIONS[:3])
    db = Database(path)
    channel = FakeChannel(ORIGIN)
    channel.add(make_message(1))
    channel.add(make_message(2))
    client = FakeTelegramClient(channel)
    clock = Clock(T0 + timedelta(hours=1))
    run = start_run(db, run_type="scrape", config={})
    conn = db.connection()
    conn.execute(
        "INSERT INTO channels (channel_id, first_seen_at) VALUES (?, ?)",
        (ORIGIN, "2026-03-01T12:00:00.000000Z"),
    )
    conn.execute(
        "INSERT INTO messages (channel_id, message_id, message_kind, date_utc, first_seen_at, "
        "last_seen_at, current_version, content_hash, deleted_detected_at) "
        "VALUES (?, 2, 'message', '2026-03-01T12:00:00.000000Z', '2026-03-01T12:00:00.000000Z', "
        "'2026-03-01T12:00:00.000000Z', 1, 'h', '2026-03-02T12:00:00.000000Z')",
        (ORIGIN,),
    )
    conn.execute(
        "INSERT INTO message_events (channel_id, message_id, event_type, observed_at, run_id) "
        "VALUES (?, 2, 'deleted', '2026-03-02T12:00:00.000000Z', ?)",
        (ORIGIN, run),
    )
    db.close()
    monkeypatch.setattr("frog.storage.database.MIGRATIONS", MIGRATIONS)
    upgraded = Database(path)
    try:
        assert upgraded.schema_version() == MIGRATIONS[-1].version
        assert _scalar(upgraded, "SELECT event_type FROM message_events") == "deleted"
        assert (
            _scalar(upgraded, "SELECT disappearance_cause FROM messages") == "deleted"
        )
        _collect(upgraded, client, ORIGIN, clock)
    finally:
        upgraded.close()


def test_abort_during_media_downloads_keeps_the_gap_open(
    db: Database, tmp_path: Path
) -> None:
    channel = FakeChannel(ORIGIN)
    for message_id in range(1, 6):
        channel.add(make_message(message_id, media=photo_media(message_id * 100)))
    channel.files = {i: f"file-{i}".encode() for i in range(1, 6)}
    client = FakeTelegramClient(channel)
    config = CollectionConfig(
        batch_size=10, media_download=True, media_dir=str(tmp_path / "media")
    )
    result = asyncio.run(
        collect_channel(
            db=db,
            client=client,
            channel_id=ORIGIN,
            run_id=_run(db),
            account_key=None,
            config=config,
            should_abort=lambda: len(client.downloads) >= 2,
            clock=Clock(T0 + timedelta(hours=1)),
        )
    )
    assert result.status == "aborted"
    assert len(client.downloads) == 2, "no downloads after the abort"
    assert _scalar(db, "SELECT COUNT(*) FROM messages") == 5, "metadata is kept"
    assert _scalar(
        db, "SELECT last_msg_id FROM channels WHERE channel_id = ?", ORIGIN
    ) in (0, None)
    pending = _scalar(
        db, "SELECT COUNT(*) FROM message_media WHERE download_status = 'not_requested'"
    )
    assert pending == 3, "remaining files are downloaded in the next run"
    _collect(db, client, ORIGIN, Clock(T0 + timedelta(hours=2)), config)
    assert (
        _scalar(
            db,
            "SELECT COUNT(*) FROM message_media WHERE download_status = 'downloaded'",
        )
        == 5
    )
