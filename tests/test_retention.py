"""Baustein 2: retention, erasure (data subject requests) and the DMP report."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from telethon.tl import types

from frog import cli
from frog.collection.collector import CollectionConfig, collect_channel
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage.compat import query_msgs
from frog.storage.database import Database
from frog.storage.dataset_export import export_dataset
from frog.storage.dmp import StoragePaths, data_management_report, report_facts
from frog.storage.privacy import ExportPrivacy
from frog.storage.retention import (
    ERASED_RAW_JSON,
    RetentionAction,
    RetentionError,
    management_log,
    resolve_user,
    run_retention,
)
from frog.storage.runs import start_run
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    make_comment,
    make_message,
    make_user,
    photo_media,
)

CHANNEL, GROUP = 1001, 2002
ALICE, BOB, BOT = 501, 502, 777
SECRET = "Geheimtext-XQ7"  # text of the post that will be deleted


def _entities(text: str, *pairs: tuple[str, Any]) -> list[Any]:
    out: list[Any] = []
    for token, kind in pairs:
        offset = text.index(token)
        if kind == "url":
            out.append(types.MessageEntityUrl(offset=offset, length=len(token)))
        elif kind == "mention":
            out.append(types.MessageEntityMention(offset=offset, length=len(token)))
        elif kind == "hashtag":
            out.append(types.MessageEntityHashtag(offset=offset, length=len(token)))
    return out


class World:
    def __init__(self, db: Database, media: Path) -> None:
        self.db = db
        self.media = media
        self.group = FakeChannel(GROUP, username="chat", title="Chat", megagroup=True)
        self.group.entities = [
            make_user(ALICE, username="alice", first_name="Alice", phone="4915"),
            make_user(BOB, username="bob", first_name="Bob"),
            make_user(BOT, username="newsbot", first_name="News Bot", bot=True),
        ]
        self.main = FakeChannel(
            CHANNEL,
            title="Main",
            discussion=self.group,
            thread_tops={1: 90},
            full={"participants_count": 10},
        )
        text = f"{SECRET} https://example.org @bob #tag"
        self.main.add(
            make_message(
                1,
                text=text,
                views=5015,  # contains 501 as digits, must not count as Alice's ID
                media=photo_media(11),
                entities=_entities(
                    text,
                    ("https://example.org", "url"),
                    ("@bob", "mention"),
                    ("#tag", "hashtag"),
                ),
                replies=4,
                replies_channel_id=GROUP,
                replies_max_id=94,
            )
        )
        # Message 2 uses the same photo (same file, deduplicated on disk).
        self.main.add(make_message(2, text="Same photo again", media=photo_media(11)))
        self.main.files = {1: b"photo-bytes", 2: b"photo-bytes"}
        self.group.add(
            make_comment(
                91, group_id=GROUP, top_id=90, from_user=ALICE, text="Alice says hi"
            )
        )
        self.group.add(
            make_comment(
                92, group_id=GROUP, top_id=90, from_user=BOB, text="Bob answers"
            )
        )
        self.group.add(
            make_comment(
                93,
                group_id=GROUP,
                top_id=90,
                reply_to_msg_id=91,
                from_user=ALICE,
                text="Alice again",
            )
        )
        self.group.add(
            make_comment(94, group_id=GROUP, top_id=90, from_user=BOT, text="Bot link")
        )
        self.client = FakeTelegramClient(self.main)
        self.clock = Clock(T0 + timedelta(hours=1))

    def collect(self) -> None:
        asyncio.run(
            collect_channel(
                db=self.db,
                client=self.client,
                channel_id=CHANNEL,
                run_id=start_run(
                    self.db, run_type="scrape", config={"collect_comments": True}
                ),
                account_key=None,
                config=CollectionConfig(
                    collect_comments=True,
                    media_download=True,
                    media_dir=str(self.media),
                ),
                clock=self.clock,
            )
        )


@pytest.fixture
def world(db: Database, tmp_path: Path) -> World:
    w = World(db, tmp_path / "media")
    w.collect()
    # Post 1 is deleted on Telegram; detected at the 6-hour re-check.
    del w.main.messages[1]
    w.clock.advance(hours=6)
    w.collect()
    return w


def _scalar(db: Database, sql: str, *params: object) -> Any:
    return db.connection().execute(sql, params).fetchone()[0]


def _file_bytes(db: Database) -> bytes:
    data = b""
    for suffix in ("", "-wal"):
        path = db.path.with_name(db.path.name + suffix)
        if path.exists():
            data += path.read_bytes()
    return data


def test_actions_are_validated() -> None:
    with pytest.raises(RetentionError):
        RetentionAction("nope")
    with pytest.raises(RetentionError):
        RetentionAction("strip_raw_json", older_than_days=-1)
    with pytest.raises(RetentionError):
        RetentionAction("erase_user")
    with pytest.raises(RetentionError):
        RetentionAction("strip_raw_json", user_id=5)


def test_erase_deleted_content_preview_apply_and_physical_removal(world: World) -> None:
    db = world.db
    assert (
        _scalar(
            db,
            "SELECT deleted_detected_at IS NOT NULL FROM messages WHERE message_id = 1 AND channel_id = ?",
            CHANNEL,
        )
        == 1
    )
    assert SECRET.encode() in _file_bytes(db)
    files = list(world.media.rglob("*.jpg"))
    assert len(files) == 1

    # Deleted only 6 hours ago: a 30-day rule does not apply yet.
    not_yet = run_retention(
        db,
        RetentionAction("erase_deleted_content", older_than_days=30),
        apply=False,
        clock=world.clock,
    )
    assert sum(not_yet.counts.values()) == 0

    action = RetentionAction("erase_deleted_content", older_than_days=0, note="DMP 5")
    preview = run_retention(
        db, action, apply=False, media_dir=world.media, clock=world.clock
    )
    assert preview.counts == {
        "message_versions": 1,
        "message_urls": 1,
        "message_mentions": 1,
        "message_hashtags": 1,
        "media_file_names": 0,
        "messages": 1,
        "media_files": 1,
    }
    assert _scalar(
        db, "SELECT text FROM messages WHERE channel_id = ? AND message_id = 1", CHANNEL
    )
    assert management_log(db) == []

    applied = run_retention(
        db, action, apply=True, media_dir=world.media, clock=world.clock
    )
    assert applied.applied and applied.log_id
    row = (
        db.connection()
        .execute(
            "SELECT text, content_erased_at, deleted_detected_at FROM messages "
            "WHERE channel_id = ? AND message_id = 1",
            (CHANNEL,),
        )
        .fetchone()
    )
    assert (
        row["text"] is None and row["content_erased_at"] and row["deleted_detected_at"]
    )
    assert (
        _scalar(
            db,
            "SELECT raw_json FROM message_versions WHERE channel_id = ? AND message_id = 1",
            CHANNEL,
        )
        == ERASED_RAW_JSON
    )
    assert (
        _scalar(
            db,
            "SELECT COUNT(*) FROM message_urls WHERE channel_id = ? AND message_id = 1",
            CHANNEL,
        )
        == 0
    )
    # Kept for deletion analyses: the event and the engagement history.
    assert (
        _scalar(
            db,
            "SELECT COUNT(*) FROM message_events WHERE channel_id = ? AND message_id = 1 AND event_type = 'deleted'",
            CHANNEL,
        )
        == 1
    )
    assert (
        _scalar(
            db,
            "SELECT COUNT(*) FROM engagement_snapshots WHERE channel_id = ? AND message_id = 1",
            CHANNEL,
        )
        >= 1
    )
    # The media record is marked, but the shared file stays for message 2.
    assert (
        _scalar(
            db,
            "SELECT download_status FROM message_media WHERE channel_id = ? AND message_id = 1",
            CHANNEL,
        )
        == "erased"
    )
    assert applied.files_deleted == 0 and files[0].exists()
    # Full-text search and the file on disk no longer contain the text.
    assert (
        _scalar(
            db,
            "SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH ?",
            '"Geheimtext"',
        )
        == 0
    )
    assert SECRET.encode() not in _file_bytes(db)
    log = management_log(db)
    assert [entry["action"] for entry in log] == ["erase_deleted_content"]
    assert (
        json.loads(log[0]["affected_json"])["messages"] == 1
        and log[0]["note"] == "DMP 5"
    )
    # Idempotent.
    again = run_retention(
        db, action, apply=False, media_dir=world.media, clock=world.clock
    )
    assert sum(again.counts.values()) == 0

    # Deleting the remaining media files removes the shared file now.
    media = run_retention(
        db,
        RetentionAction("delete_media_files"),
        apply=True,
        media_dir=world.media,
        clock=world.clock,
    )
    assert (media.counts["media_files"], media.files_deleted) == (1, 1)
    assert media.bytes_freed == len(b"photo-bytes") and not files[0].exists()
    assert (
        _scalar(
            db,
            "SELECT sha256 IS NOT NULL FROM message_media WHERE channel_id = ? AND message_id = 2",
            CHANNEL,
        )
        == 1
    )


def test_strip_raw_json_and_minimise_profiles(world: World) -> None:
    db = world.db
    stripped = run_retention(
        db, RetentionAction("strip_raw_json"), apply=True, clock=world.clock
    )
    assert stripped.counts["message_versions"] == _scalar(
        db, "SELECT COUNT(*) FROM message_versions"
    )
    assert stripped.counts["channel_snapshots"] == 2
    assert (
        _scalar(
            db,
            f"SELECT COUNT(*) FROM message_versions WHERE raw_json <> '{ERASED_RAW_JSON}'",
        )
        == 0
    )
    # The v1.0-style export keeps working with the structured fields.
    legacy = query_msgs(db, CHANNEL)
    assert legacy is not None
    assert (
        legacy["2"]["message"] == "Same photo again"
        and legacy["2"]["frog_raw_json_erased"]
    )
    # Research export and pseudonymisation also work on erased raw JSON.
    out = world.media.parent / "export"
    out.mkdir()
    export_dataset(
        db,
        out,
        ExportPrivacy(pseudonymizer=Pseudonymizer(b"k" * 32), key_mode="project"),
    )

    minimised = run_retention(
        db, RetentionAction("minimise_user_profiles"), apply=True, clock=world.clock
    )
    assert minimised.counts["peer_profiles"] == 2  # Alice and Bob, not the bot
    names = dict(
        db.connection()
        .execute(
            "SELECT peer_id, first_name FROM peer_profiles WHERE peer_type = 'user'"
        )
        .fetchall()
    )
    assert names == {ALICE: None, BOB: None, BOT: "News Bot"}
    assert (
        _scalar(db, "SELECT phone FROM peer_profiles WHERE peer_id = ?", ALICE) is None
    )
    assert _scalar(
        db, "SELECT is_premium IS NULL FROM peer_profiles WHERE peer_id = ?", ALICE
    ) in (0, 1)


def test_erase_user_data_subject_request(world: World) -> None:
    db = world.db
    assert resolve_user(db, "@Alice") == ALICE
    assert resolve_user(db, str(ALICE)) == ALICE
    assert resolve_user(db, "@unknown") is None
    action = RetentionAction("erase_user", user_id=ALICE)
    preview = run_retention(db, action, apply=False, clock=world.clock)
    assert preview.counts["messages_of_user"] == 2
    assert preview.counts["peer_profiles"] == 1
    # Raw JSON containing Alice's ID: her two comments; the post with
    # views=5015 must not match.
    assert preview.counts["raw_json_mentioning_user"] == 2

    key = Pseudonymizer(b"z" * 32)
    applied = run_retention(
        db, action, apply=True, pseudonymizer=key, clock=world.clock
    )
    assert applied.applied
    rows = (
        db.connection()
        .execute(
            "SELECT comment_id, text, sender_peer_id FROM v_comments ORDER BY comment_id"
        )
        .fetchall()
    )
    assert [tuple(r) for r in rows] == [
        (91, None, None),
        (92, "Bob answers", BOB),
        (93, None, None),
        (94, "Bot link", BOT),
    ]
    assert (
        _scalar(db, "SELECT COUNT(*) FROM peer_profiles WHERE peer_id = ?", ALICE) == 0
    )
    assert (
        _scalar(
            db, "SELECT COUNT(*) FROM peer_profile_versions WHERE peer_id = ?", ALICE
        )
        == 0
    )
    assert (
        _scalar(
            db,
            "SELECT COUNT(*) FROM message_versions WHERE raw_json LIKE '%501,%' OR raw_json LIKE '%501}%'",
        )
        == 0
    )
    assert (
        _scalar(
            db,
            "SELECT raw_json <> ? FROM message_versions WHERE channel_id = ? AND message_id = 2",
            ERASED_RAW_JSON,
            CHANNEL,
        )
        == 1
    )
    log = management_log(db)[0]
    assert str(ALICE) not in log["parameters_json"]
    assert json.loads(log["parameters_json"])["user"] == key.user(ALICE)
    assert b"Alice says hi" not in _file_bytes(db)


def test_report_states_facts_and_open_decisions(world: World) -> None:
    db = world.db
    paths = StoragePaths(database=db.path, media_dir=world.media)
    facts = report_facts(db, paths)
    assert (facts["channels"], facts["discussion_groups"]) == (1, 1)
    assert (facts["messages"], facts["comments"]) == (2, 4)
    assert (facts["commenters"], facts["users_with_phone"]) == (3, 1)
    assert (facts["disappeared"], facts["disappeared_with_content"]) == (1, 1)
    assert facts["media_bytes"] == len(b"photo-bytes") and facts["database_bytes"] > 0
    run_retention(
        db,
        RetentionAction("erase_deleted_content"),
        apply=True,
        media_dir=world.media,
        clock=world.clock,
    )
    text = data_management_report(db, paths, clock=world.clock)
    for snippet in (
        "## 1. Data description",
        "1 public Telegram channel(s)/group(s) and 1 linked discussion group(s)",
        "commenters: 3 distinct users",
        "the content of 0 of them is still held, 1 message(s) had their content erased",
        "| erase_deleted_content |",
        "To be completed by the research team",
        "| 1001 | @testchannel | Main | channel | 2 |",
        "| 2002 | @chat | Chat | discussion group | 4 |",
    ):
        assert snippet in text, snippet


def test_cli_dmp_and_retention(
    world: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = str(world.db.path)
    assert cli.main(["dmp", "--db", db_path]) == 0
    assert "# Data management report" in capsys.readouterr().out
    out = tmp_path / "reports"
    assert cli.main(["dmp", "--db", db_path, "--out", str(out)]) == 0
    assert len(list(out.glob("frog_data_management_*.md"))) == 1
    capsys.readouterr()

    assert (
        cli.main(
            ["retention", "--db", db_path, "--action", "erase_user", "--user", "@bob"]
        )
        == 0
    )
    assert "Preview" in capsys.readouterr().out
    assert (
        cli.main(
            [
                "retention",
                "--db",
                db_path,
                "--action",
                "erase_user",
                "--user",
                "@bob",
                "--apply",
            ]
        )
        == 2
    )
    assert "--confirm DELETE" in capsys.readouterr().err
    assert (
        cli.main(
            [
                "retention",
                "--db",
                db_path,
                "--action",
                "erase_user",
                "--user",
                "@nobody",
            ]
        )
        == 2
    )
    code = cli.main(
        [
            "retention",
            "--db",
            db_path,
            "--action",
            "erase_user",
            "--user",
            "@bob",
            "--apply",
            "--confirm",
            "DELETE",
            "--key",
            str(tmp_path / "missing.key"),
        ]
    )
    assert code == 0 and "Applied" in capsys.readouterr().out
    check = Database(world.db.path)
    try:
        assert (
            _scalar(check, "SELECT COUNT(*) FROM peer_profiles WHERE peer_id = ?", BOB)
            == 0
        )
        entry = management_log(check)[0]
        assert (
            json.loads(entry["parameters_json"])["user"]
            == "erased user (ID not logged)"
        )
    finally:
        check.close()


def test_report_on_an_empty_database(db: Database, tmp_path: Path) -> None:
    """Regression: the report failed on a fresh install without any scrape run."""
    paths = StoragePaths(database=db.path, media_dir=tmp_path / "media")
    facts = report_facts(db, paths)
    assert facts["messages"] == 0 and facts["latest_config"] in (None, {})
    text = data_management_report(db, paths)
    assert "To be completed by the research team" in text
