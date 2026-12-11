"""Baustein 2: comments from linked discussion groups and channel snapshots."""

from __future__ import annotations

import asyncio
import csv
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from telethon.errors import FloodWaitError
from telethon.tl import types

from frog.collection.collector import CollectionConfig, collect_channel
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage.database import Database
from frog.storage.dataset_export import export_dataset
from frog.storage.privacy import ExportPrivacy
from frog.storage.runs import methods_summary, start_run
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    make_comment,
    make_message,
    make_user,
)

CHANNEL = 1001
GROUP = 2002
ALICE, BOB = 501, 502


def _setup(comments: int = 3) -> tuple[FakeChannel, FakeChannel, FakeTelegramClient]:
    """Channel with three posts; post 2 has a comment thread (top ID 50)."""
    group = FakeChannel(GROUP, username="testchat", title="Test Chat", megagroup=True)
    group.entities = [make_user(ALICE, username="alice"), make_user(BOB)]
    channel = FakeChannel(
        CHANNEL,
        discussion=group,
        thread_tops={2: 50},
        full={"participants_count": 1200, "online_count": 12},
    )
    for post_id in (1, 3):
        channel.add(make_message(post_id, text=f"post {post_id}"))
    for index in range(comments):
        comment_id = 51 + index
        # The third comment answers the second one (nested reply).
        reply_to = 52 if index == 2 else None
        group.add(
            make_comment(
                comment_id,
                group_id=GROUP,
                top_id=50,
                reply_to_msg_id=reply_to,
                from_user=ALICE if index % 2 == 0 else BOB,
                text=f"comment {comment_id}",
            )
        )
    _set_post(channel, comments, 50 + comments)
    return channel, group, FakeTelegramClient(channel)


def _set_post(channel: FakeChannel, count: int, max_id: int) -> None:
    channel.add(
        make_message(
            2,
            text="post with comments",
            replies=count,
            replies_channel_id=GROUP,
            replies_max_id=max_id,
        )
    )


def _collect(
    db: Database,
    client: FakeTelegramClient,
    clock: Clock,
    config: CollectionConfig | None = None,
    should_abort: Any = lambda: False,
) -> Any:
    return asyncio.run(
        collect_channel(
            db=db,
            client=client,
            channel_id=CHANNEL,
            run_id=start_run(db, run_type="scrape", config={}),
            account_key=None,
            config=config or CollectionConfig(collect_comments=True),
            should_abort=should_abort,
            clock=clock,
        )
    )


def _scalar(db: Database, sql: str, *params: object) -> Any:
    return db.connection().execute(sql, params).fetchone()[0]


def _thread(db: Database) -> dict[str, Any]:
    row = (
        db.connection()
        .execute(
            "SELECT * FROM comment_threads WHERE channel_id = ? AND message_id = 2",
            (CHANNEL,),
        )
        .fetchone()
    )
    return dict(row)


def test_channel_snapshot_time_series_and_skip(db: Database) -> None:
    channel, _group, client = _setup()
    clock = Clock(T0 + timedelta(hours=1))
    first = _collect(db, client, clock, CollectionConfig())
    channel.full["participants_count"] = 1350
    channel.full["available_reactions"] = types.ChatReactionsSome(
        reactions=[types.ReactionEmoji("👍"), types.ReactionCustomEmoji(42)]
    )
    clock.advance(days=1)
    _collect(db, client, clock, CollectionConfig())
    rows = (
        db.connection()
        .execute(
            "SELECT participants_count, online_count, linked_chat_id, reactions_mode, "
            "available_reactions_json, about FROM channel_snapshots ORDER BY observed_at"
        )
        .fetchall()
    )
    assert [tuple(r) for r in rows] == [
        (1200, 12, GROUP, None, None, "about Test Channel"),
        (1350, 12, GROUP, "some", '["👍","custom:42"]', "about Test Channel"),
    ]
    assert first.stats.channel_snapshot == 1
    # The linked discussion group's profile came with the same response.
    assert (
        _scalar(db, "SELECT title FROM peer_profiles WHERE peer_id = ?", GROUP)
        == "Test Chat"
    )

    # A flood wait skips only the snapshot; messages are still collected.
    channel.full_error = FloodWaitError(request=None, capture=30)
    channel.add(make_message(4, text="new"))
    clock.advance(hours=1)
    result = _collect(db, client, clock, CollectionConfig())
    assert result.status == "completed" and result.stats.new == 1
    assert result.skipped_steps == {"channel_snapshot": "flood_wait 30s"}
    logged = _scalar(
        db,
        "SELECT skipped_steps_json FROM scrape_run_channels ORDER BY id DESC LIMIT 1",
    )
    assert json.loads(logged) == {"channel_snapshot": "flood_wait 30s"}

    # Switched off: no request at all.
    requests = len(client.full_requests)
    clock.advance(hours=1)
    _collect(db, client, clock, CollectionConfig(collect_channel_stats=False))
    assert len(client.full_requests) == requests


def test_comments_are_linked_to_posts_with_commenter_profiles(db: Database) -> None:
    _channel, _group, client = _setup()
    result = _collect(db, client, Clock(T0 + timedelta(hours=1)))
    assert (result.stats.comments_new, result.stats.comment_threads) == (3, 1)
    assert result.stats.new == 3, "channel posts are counted separately"
    thread = _thread(db)
    assert thread["discussion_channel_id"] == GROUP
    assert thread["discussion_top_id"] == 50
    assert (thread["max_seen_id"], thread["status"]) == (53, "complete")
    assert (thread["replies_reported"], thread["comments_stored"]) == (3, 3)
    rows = (
        db.connection()
        .execute(
            "SELECT post_message_id, comment_id, sender_peer_id, direct_reply, text "
            "FROM v_comments ORDER BY comment_id"
        )
        .fetchall()
    )
    assert [tuple(r) for r in rows] == [
        (2, 51, ALICE, 1, "comment 51"),
        (2, 52, BOB, 1, "comment 52"),
        (2, 53, ALICE, 0, "comment 53"),
    ]
    assert _scalar(db, "SELECT title FROM channels WHERE channel_id = ?", GROUP) == (
        "Test Chat"
    )
    # Comments are messages of the discussion group.
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE channel_id = ?", GROUP) == 3
    assert (
        _scalar(db, "SELECT username FROM peer_profiles WHERE peer_id = ?", ALICE)
        == "alice"
    )
    assert (
        _scalar(
            db, "SELECT comments_new FROM scrape_run_channels ORDER BY id DESC LIMIT 1"
        )
        == 3
    )


def test_new_comments_are_fetched_incrementally(db: Database) -> None:
    channel, group, client = _setup()
    clock = Clock(T0 + timedelta(hours=1))
    _collect(db, client, clock)

    # Nothing new: the thread is not requested again.
    client.calls.clear()
    clock.advance(minutes=10)
    again = _collect(db, client, clock)
    assert again.stats.comments_new == 0
    assert not [call for call in client.calls if call.get("reply_to")]

    # A new comment; the post reports it at its next re-check.
    group.add(make_comment(54, group_id=GROUP, top_id=50, from_user=BOB, text="late"))
    _set_post(channel, 4, 54)
    clock.advance(hours=6)
    client.calls.clear()
    result = _collect(db, client, clock)
    assert result.stats.comments_new == 1
    thread_calls = [call for call in client.calls if call.get("reply_to")]
    assert thread_calls[0]["min_id"] == 53, "only comments newer than the watermark"
    assert _thread(db)["max_seen_id"] == 54
    assert _thread(db)["comments_stored"] == 4


def test_deleted_comment_is_detected_by_comment_recheck(db: Database) -> None:
    _channel, group, client = _setup()
    clock = Clock(T0 + timedelta(hours=1))
    _collect(db, client, clock)
    del group.messages[52]
    clock.advance(days=2)
    result = _collect(db, client, clock)
    assert result.stats.comments_deleted == 1
    assert result.stats.comments_rechecked == 2
    assert result.stats.deleted == 0, "post deletions are counted separately"
    assert (
        _scalar(
            db,
            "SELECT disappearance_cause FROM v_comments WHERE comment_id = 52",
        )
        == "deleted"
    )
    assert (
        _scalar(
            db,
            "SELECT COUNT(*) FROM message_events WHERE channel_id = ? "
            "AND event_type = 'deleted'",
            GROUP,
        )
        == 1
    )

    # Re-checking comments can be switched off.
    del group.messages[53]
    clock.advance(days=10)
    quiet = _collect(
        db,
        client,
        clock,
        CollectionConfig(collect_comments=True, recheck_comments=False),
    )
    assert quiet.stats.comments_rechecked == 0


def test_per_thread_limit_keeps_newest_comments(db: Database) -> None:
    # Limit: newest N comments, watermark advances (intentional limit).
    _channel, _group, client = _setup(comments=5)
    clock = Clock(T0 + timedelta(hours=1))
    limited = _collect(
        db,
        client,
        clock,
        CollectionConfig(collect_comments=True, comments_max_per_thread=2),
    )
    assert limited.stats.comments_new == 2
    assert (_thread(db)["status"], _thread(db)["max_seen_id"]) == ("limited", 55)
    assert sorted(
        r[0] for r in db.connection().execute("SELECT comment_id FROM v_comments")
    ) == [54, 55]


def test_abort_and_flood_wait_keep_the_thread_open(tmp_path: Path) -> None:
    db = Database(tmp_path / "abort.sqlite3")
    try:
        channel, group, client = _setup(comments=3)
        clock = Clock(T0 + timedelta(hours=1))
        # Abort right after the first batch of the thread was stored.
        aborted = _collect(
            db,
            client,
            clock,
            should_abort=lambda: any(call.get("reply_to") for call in client.calls),
        )
        assert aborted.status == "aborted"
        assert aborted.stats.comments_new == 3, "stored data is kept"
        assert (_thread(db)["status"], _thread(db)["max_seen_id"]) == ("partial", 0)
        clock.advance(minutes=5)
        follow_up = _collect(db, client, clock)
        assert follow_up.stats.comment_threads == 1, "partial threads are resumed"
        assert (_thread(db)["status"], _thread(db)["max_seen_id"]) == ("complete", 53)

        # Flood wait while reading a thread: channel completes, thread stays open.
        group.add(make_comment(54, group_id=GROUP, top_id=50, text="x"))
        _set_post(channel, 4, 54)
        group.flood_wait = 60
        clock.advance(hours=6)
        flooded = _collect(db, client, clock)
        assert flooded.status == "completed"
        assert flooded.skipped_steps["comments"] == "flood_wait 60s"
        assert (_thread(db)["status"], _thread(db)["max_seen_id"]) == ("partial", 53)
        group.flood_wait = None
        clock.advance(minutes=5)
        assert _collect(db, client, clock).stats.comments_new == 1

        # Thread that cannot be read (e.g. comments switched off afterwards).
        channel.thread_tops.clear()
        group.add(make_comment(55, group_id=GROUP, top_id=50, text="y"))
        _set_post(channel, 5, 55)
        clock.advance(days=2)
        unavailable = _collect(db, client, clock)
        assert _thread(db)["status"] == "unavailable"
        assert unavailable.skipped_steps["comments"] == "MsgIdInvalidError"
        client.calls.clear()
        clock.advance(days=6)
        _collect(db, client, clock)
        assert not [c for c in client.calls if c.get("reply_to")], "not retried"
    finally:
        db.close()


def _csv(folder: Path, name: str) -> list[dict[str, str]]:
    with (folder / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_export_and_methods_text(db: Database, tmp_path: Path) -> None:
    _channel, group, client = _setup()
    clock = Clock(T0 + timedelta(hours=1))
    config = CollectionConfig(collect_comments=True, comments_max_posts=50)
    run_id = start_run(db, run_type="scrape", config=config.to_json_dict())
    asyncio.run(
        collect_channel(
            db=db,
            client=client,
            channel_id=CHANNEL,
            run_id=run_id,
            account_key=None,
            config=config,
            clock=clock,
        )
    )
    (tmp_path / "plain").mkdir()
    (tmp_path / "pseudo").mkdir()
    plain = export_dataset(db, tmp_path / "plain", ExportPrivacy.disabled()).path
    comments = _csv(plain, "comments")
    assert [
        (r["post_message_id"], r["comment_id"], r["sender_peer_id"]) for r in comments
    ] == [
        ("2", "51", str(ALICE)),
        ("2", "52", str(BOB)),
        ("2", "53", str(ALICE)),
    ]
    assert _csv(plain, "comment_threads")[0]["status"] == "complete"
    assert _csv(plain, "channel_snapshots")[0]["participants_count"] == "1200"

    pseudonymizer = Pseudonymizer(b"k" * 32)
    pseudo = export_dataset(
        db,
        tmp_path / "pseudo",
        ExportPrivacy(pseudonymizer=pseudonymizer, key_mode="project"),
    ).path
    senders = [r["sender_peer_id"] for r in _csv(pseudo, "comments")]
    assert senders == [
        pseudonymizer.user(ALICE),
        pseudonymizer.user(BOB),
        pseudonymizer.user(ALICE),
    ]
    assert str(ALICE) not in (pseudo / "comments.csv").read_text(encoding="utf-8")

    text = methods_summary(db, run_id)
    assert "getFullChannel" in text and "1 time-stamped snapshot" in text
    assert "at most 50 thread(s)" in text and "3 new comments in 1 thread(s)" in text
