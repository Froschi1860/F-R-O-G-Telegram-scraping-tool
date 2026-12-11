from __future__ import annotations

import json
from datetime import timedelta

from telethon.tl import types

from frog.collection.normalize import (
    RAW_FORMAT_TELETHON,
    NormalizedMessage,
    normalize_message,
)
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage import channels
from frog.storage.database import Database
from frog.storage.messages import due_rechecks, record_missing, record_observations
from tests.fakes import T0, make_message

CHANNEL = 1001


def _n(p: Pseudonymizer, *args, **kwargs) -> NormalizedMessage:  # type: ignore[no-untyped-def]
    return normalize_message(
        make_message(*args, **kwargs).to_dict(), p, raw_format=RAW_FORMAT_TELETHON
    )


def _scalar(db: Database, sql: str, *params: object) -> object:
    return db.connection().execute(sql, params).fetchone()[0]


def test_new_message_creates_version_snapshot_and_structures(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    message = _n(
        pseudonymizer,
        1,
        text="see https://example.org",
        views=10,
        entities=[types.MessageEntityUrl(offset=4, length=19)],
    )
    stats = record_observations(
        db, CHANNEL, [message], run_id=run_id, observed_at=T0 + timedelta(hours=2)
    )
    assert stats.new == 1
    assert _scalar(db, "SELECT current_version FROM messages") == 1
    snap = db.connection().execute("SELECT * FROM engagement_snapshots").fetchone()
    assert (
        snap["views"],
        snap["age_seconds"],
        snap["source"],
        snap["timing_quality"],
    ) == (
        10,
        7140,
        "initial",
        "exact",
    )
    assert _scalar(db, "SELECT domain FROM message_urls") == "example.org"


def test_refetch_adds_snapshot_but_no_version(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1, text="a", views=1)],
        run_id=run_id,
        observed_at=T0 + timedelta(hours=1),
    )
    stats = record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1, text="a", views=50)],
        run_id=None,
        observed_at=T0 + timedelta(days=2),
        recheck=True,
    )
    assert (stats.rechecked, stats.edited) == (1, 0)
    views = [
        r[0]
        for r in db.connection().execute(
            "SELECT views FROM engagement_snapshots ORDER BY scraped_at"
        )
    ]
    assert views == [1, 50]
    assert _scalar(db, "SELECT COUNT(*) FROM message_versions") == 1
    assert _scalar(db, "SELECT last_seen_at FROM messages").startswith("2026-03-03")  # type: ignore[union-attr]


def test_same_run_does_not_duplicate_snapshots(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    for _ in range(2):
        record_observations(
            db,
            CHANNEL,
            [_n(pseudonymizer, 1, views=1)],
            run_id=run_id,
            observed_at=T0 + timedelta(hours=1),
        )
    assert _scalar(db, "SELECT COUNT(*) FROM engagement_snapshots") == 1


def test_edit_creates_new_version_event_and_updates_structures(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    original = _n(
        pseudonymizer, 1, text="#old tag", entities=[types.MessageEntityHashtag(0, 4)]
    )
    record_observations(
        db, CHANNEL, [original], run_id=run_id, observed_at=T0 + timedelta(hours=1)
    )
    edited = _n(
        pseudonymizer,
        1,
        text="#new tag",
        entities=[types.MessageEntityHashtag(0, 4)],
        edit_date=T0 + timedelta(hours=3),
    )
    stats = record_observations(
        db, CHANNEL, [edited], run_id=None, observed_at=T0 + timedelta(hours=5)
    )
    assert stats.edited == 1
    assert _scalar(db, "SELECT current_version FROM messages") == 2
    assert _scalar(db, "SELECT text FROM messages") == "#new tag"
    assert [
        r[0]
        for r in db.connection().execute(
            "SELECT text FROM message_versions ORDER BY version"
        )
    ] == ["#old tag", "#new tag"]
    assert _scalar(db, "SELECT tag FROM message_hashtags") == "new"
    event = db.connection().execute("SELECT * FROM message_events").fetchone()
    assert event["event_type"] == "edited"
    detail = json.loads(event["detail_json"])
    assert detail["from_version"] == 1 and detail["to_version"] == 2
    assert detail["content_changed"] is True
    # Full-text index follows the current version.
    hits = (
        db.connection()
        .execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'new'")
        .fetchall()
    )
    assert len(hits) == 1
    assert (
        db.connection()
        .execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'old'")
        .fetchall()
        == []
    )


def test_edit_date_alone_counts_as_edit(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1, text="x")],
        run_id=run_id,
        observed_at=T0 + timedelta(hours=1),
    )
    stats = record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1, text="x", edit_date=T0 + timedelta(hours=2))],
        run_id=None,
        observed_at=T0 + timedelta(hours=3),
    )
    assert stats.edited == 1
    detail = json.loads(str(_scalar(db, "SELECT detail_json FROM message_events")))
    assert detail["content_changed"] is False


def test_moderation_change_is_tracked_separately(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1, text="x")],
        run_id=run_id,
        observed_at=T0 + timedelta(hours=1),
    )
    stats = record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1, text="x", restriction=[("all", "terms", "blocked")])],
        run_id=None,
        observed_at=T0 + timedelta(hours=2),
    )
    assert (stats.edited, stats.moderation_changes) == (0, 1)
    assert _scalar(db, "SELECT event_type FROM message_events") == "moderation_changed"


def test_deletion_and_reappearance(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1), _n(pseudonymizer, 2)],
        run_id=run_id,
        observed_at=T0 + timedelta(hours=1),
    )
    assert (
        record_missing(
            db, CHANNEL, [2, 99], run_id=None, observed_at=T0 + timedelta(days=1)
        )
        == 1
    )
    assert (
        record_missing(
            db, CHANNEL, [2], run_id=None, observed_at=T0 + timedelta(days=2)
        )
        == 0
    )
    event = db.connection().execute("SELECT * FROM message_events").fetchone()
    assert event["event_type"] == "deleted"
    assert event["previous_seen_at"] == "2026-03-01T13:00:00.000000Z"
    stats = record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 2)],
        run_id=None,
        observed_at=T0 + timedelta(days=3),
        recheck=True,
    )
    assert stats.reappeared == 1
    assert (
        _scalar(db, "SELECT deleted_detected_at FROM messages WHERE message_id = 2")
        is None
    )


def test_due_rechecks_follow_the_schedule(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    message = _n(pseudonymizer, 1, date=T0)
    record_observations(
        db, CHANNEL, [message], run_id=run_id, observed_at=T0 + timedelta(minutes=5)
    )

    def due(days: float) -> list[int]:
        return due_rechecks(
            db, CHANNEL, now=T0 + timedelta(days=days), schedule_days=(1, 7, 30)
        )

    assert due(0.5) == []
    assert due(1.01) == [1]
    record_observations(
        db,
        CHANNEL,
        [message],
        run_id=None,
        observed_at=T0 + timedelta(days=1, hours=1),
        recheck=True,
    )
    assert due(3) == []
    assert due(7.5) == [1]
    record_observations(
        db,
        CHANNEL,
        [message],
        run_id=None,
        observed_at=T0 + timedelta(days=40),
        recheck=True,
    )
    assert due(100) == [], "a late snapshot satisfies all earlier thresholds"


def test_due_rechecks_skip_deleted_and_respect_limit(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    messages = [
        _n(pseudonymizer, i, date=T0 + timedelta(minutes=i)) for i in range(1, 6)
    ]
    record_observations(
        db, CHANNEL, messages, run_id=run_id, observed_at=T0 + timedelta(hours=1)
    )
    record_missing(db, CHANNEL, [5], run_id=None, observed_at=T0 + timedelta(hours=2))
    due = due_rechecks(db, CHANNEL, now=T0 + timedelta(days=2), limit=2)
    assert due == [4, 3], "newest first, deleted messages excluded"


def test_cascading_delete_cleans_everything(
    db: Database, pseudonymizer: Pseudonymizer, run_id: str
) -> None:
    channels.ensure_channel(db, CHANNEL, T0)
    record_observations(
        db,
        CHANNEL,
        [_n(pseudonymizer, 1, text="findme")],
        run_id=run_id,
        observed_at=T0 + timedelta(hours=1),
    )
    assert channels.delete_channel(db, CHANNEL) is True
    for table in ("messages", "message_versions", "engagement_snapshots"):
        assert _scalar(db, f"SELECT COUNT(*) FROM {table}") == 0
    assert (
        db.connection()
        .execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH 'findme'")
        .fetchall()
        == []
    )
    assert channels.delete_channel(db, CHANNEL) is False
