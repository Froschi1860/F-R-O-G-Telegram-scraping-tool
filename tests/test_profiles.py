from __future__ import annotations

import asyncio
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from telethon.tl import types

from frog.collection.collector import CollectionConfig, collect_channel
from frog.collection.profiles import (
    DESCRIPTIVE_COLUMNS,
    VOLATILE_COLUMNS,
    profile_from_entity,
    profiles_from_messages,
)
from frog.storage.database import Database
from frog.storage.dataset_export import export_dataset
from frog.storage.privacy import ExportPrivacy, explanation_markdown
from frog.storage.profiles import record_profiles
from frog.storage.runs import run_summary, start_run
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    make_message,
    make_user,
)

UTC = timezone.utc
GROUP = 1001
MEMBER = 987654321
BOT = 5550001
ORIGIN = 2002


def _origin_channel(**kwargs: Any) -> types.Channel:
    return types.Channel(
        id=ORIGIN,
        title="Origin News",
        photo=types.ChatPhoto(photo_id=77, dc_id=2),
        date=datetime(2019, 5, 1, tzinfo=UTC),
        username="originnews",
        broadcast=True,
        verified=True,
        participants_count=12000,
        level=3,
        **kwargs,
    )


def test_user_profile_variables() -> None:
    user = make_user(
        MEMBER,
        username="member",
        first_name="Erika",
        last_name="Muster",
        phone="491701234567",
        premium=True,
        scam=True,
        photo_id=99,
        status=types.UserStatusOffline(was_online=datetime(2026, 3, 1, 8, tzinfo=UTC)),
    )
    profile = profile_from_entity(user)
    assert profile is not None
    assert (profile.peer_type, profile.peer_id) == ("user", MEMBER)
    assert (profile.username, profile.first_name, profile.phone) == (
        "member",
        "Erika",
        "491701234567",
    )
    assert (profile.is_premium, profile.is_scam, profile.is_bot) == (True, True, None)
    assert (profile.has_photo, profile.photo_id) == (True, 99)
    assert (profile.status_kind, profile.last_online_utc) == (
        "offline",
        "2026-03-01T08:00:00.000000Z",
    )
    assert "access_hash" not in profile.raw_json


def test_channel_chat_and_forbidden_profiles() -> None:
    channel = profile_from_entity(_origin_channel())
    assert channel is not None
    assert (
        channel.peer_type,
        channel.title,
        channel.is_broadcast,
        channel.is_verified,
    ) == ("channel", "Origin News", True, True)
    assert (channel.participants_count, channel.boost_level, channel.date_utc) == (
        12000,
        3,
        "2019-05-01T00:00:00.000000Z",
    )
    chat = profile_from_entity(
        types.Chat(
            id=33,
            title="Old group",
            photo=types.ChatPhotoEmpty(),
            participants_count=5,
            date=T0,
            version=1,
            deactivated=True,
        )
    )
    assert chat is not None and (chat.peer_type, chat.is_deactivated) == ("chat", True)
    forbidden = profile_from_entity(
        types.ChannelForbidden(id=44, access_hash=1, title="Gone")
    )
    assert forbidden is not None and forbidden.is_forbidden is True
    assert profile_from_entity(types.UserEmpty(id=1)) is None


def test_hash_ignores_volatile_values() -> None:
    base = profile_from_entity(
        make_user(1, username="a", status=types.UserStatusRecently())
    )
    online = profile_from_entity(
        make_user(1, username="a", status=types.UserStatusOnline(expires=T0))
    )
    renamed = profile_from_entity(make_user(1, username="b"))
    assert base is not None and online is not None and renamed is not None
    assert base.profile_hash == online.profile_hash
    assert base.profile_hash != renamed.profile_hash
    bigger = profile_from_entity(_origin_channel())
    shrunk = _origin_channel()
    shrunk.participants_count = 10
    shrunk.level = 1
    smaller = profile_from_entity(shrunk)
    assert bigger is not None and smaller is not None
    assert bigger.profile_hash == smaller.profile_hash
    assert smaller.participants_count == 10


def test_versions_status_and_min_profiles(db: Database, run_id: str) -> None:
    def store(entity: Any, hours: float) -> Any:
        profile = profile_from_entity(entity)
        assert profile is not None
        return record_profiles(
            db, [profile], run_id=run_id, observed_at=T0 + timedelta(hours=hours)
        )

    stats = store(make_user(MEMBER, username="old", premium=True), 1)
    assert (stats.new, stats.changed) == (1, 0)
    stats = store(
        make_user(
            MEMBER, username="old", premium=True, status=types.UserStatusLastWeek()
        ),
        2,
    )
    assert (stats.new, stats.changed, stats.seen) == (0, 0, 1)
    stats = store(make_user(MEMBER, username="old", is_min=True, first_name=None), 3)
    assert stats.changed == 0, "min profile must not overwrite a full one"
    stats = store(make_user(MEMBER, username="new", premium=True, scam=True), 4)
    assert stats.changed == 1
    conn = db.connection()
    row = conn.execute("SELECT * FROM peer_profiles").fetchone()
    assert (row["username"], row["is_scam"], row["current_version"]) == ("new", 1, 2)
    assert (row["status_kind"], row["is_min"]) == ("last_week", 0)
    assert row["last_seen_at"] == "2026-03-01T16:00:00.000000Z"
    usernames = [
        r[0]
        for r in conn.execute(
            "SELECT username FROM peer_profile_versions ORDER BY version"
        )
    ]
    assert usernames == ["old", "new"]


def test_min_profile_is_upgraded_by_full_profile(db: Database, run_id: str) -> None:
    for entity, hours in (
        (make_user(7, is_min=True), 1),
        (make_user(7, username="full"), 2),
    ):
        profile = profile_from_entity(entity)
        assert profile is not None
        record_profiles(
            db, [profile], run_id=run_id, observed_at=T0 + timedelta(hours=hours)
        )
    row = (
        db.connection()
        .execute("SELECT is_min, username, current_version " "FROM peer_profiles")
        .fetchone()
    )
    assert tuple(row) == (0, "full", 2)


def _group_with_activity() -> FakeChannel:
    group = FakeChannel(GROUP, username="testgroup", title="Test Group")
    group.entities = [
        make_user(
            MEMBER,
            username="member",
            first_name="Erika",
            phone="491701234567",
            premium=True,
        ),
        make_user(BOT, username="helperbot", first_name="Helper", bot=True),
        _origin_channel(),
    ]
    group.add(make_message(1, channel_id=GROUP, text="hi", from_user=MEMBER))
    group.add(
        make_message(
            2,
            channel_id=GROUP,
            text="forwarded",
            fwd_from=types.MessageFwdHeader(
                date=T0, from_id=types.PeerChannel(ORIGIN), channel_post=5
            ),
        )
    )
    via_bot = make_message(3, channel_id=GROUP, text="inline", from_user=MEMBER)
    via_bot.via_bot_id = BOT
    group.add(via_bot)
    return group


def _collect(
    db: Database, run_id: str, group: FakeChannel, config: CollectionConfig
) -> Any:
    return asyncio.run(
        collect_channel(
            db=db,
            client=FakeTelegramClient(group),
            channel_id=GROUP,
            run_id=run_id,
            account_key="a_x",
            config=config,
            clock=Clock(T0 + timedelta(hours=1)),
        )
    )


def test_collector_stores_attached_profiles(db: Database, run_id: str) -> None:
    result = _collect(db, run_id, _group_with_activity(), CollectionConfig())
    stored = {
        (r[0], r[1])
        for r in db.connection().execute("SELECT peer_type, peer_id FROM peer_profiles")
    }
    assert stored == {
        ("user", MEMBER),
        ("user", BOT),
        ("channel", ORIGIN),
        ("channel", GROUP),
    }
    assert result.stats.profiles_new == 4
    assert run_summary(db, run_id).totals["profiles_new"] == 4
    assert profiles_from_messages([None]) == []


def test_profile_collection_can_be_switched_off(db: Database, run_id: str) -> None:
    _collect(
        db, run_id, _group_with_activity(), CollectionConfig(collect_profiles=False)
    )
    assert (
        db.connection().execute("SELECT COUNT(*) FROM peer_profiles").fetchone()[0] == 0
    )


def _rows(folder: Path, table: str) -> list[dict[str, str]]:
    with (folder / f"{table}.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_profile_export_rules(db: Database, run_id: str, tmp_path: Path) -> None:
    _collect(db, run_id, _group_with_activity(), CollectionConfig())
    plain = export_dataset(db, tmp_path, ExportPrivacy.disabled(), clock=Clock(T0)).path
    profiles = {
        (r["peer_type"], r["peer_id"]): r for r in _rows(plain, "peer_profiles")
    }
    member = profiles[("user", str(MEMBER))]
    assert (member["username"], member["phone"], member["id_bucket"]) == (
        "member",
        "491701234567",
        "9",
    )
    assert profiles[("channel", str(ORIGIN))]["id_bucket"] == ""

    privacy = ExportPrivacy.from_options(
        pseudonymize=True, key_mode="project", project_key_path=tmp_path / "k.key"
    )
    folder = export_dataset(
        db, tmp_path, privacy, clock=Clock(T0 + timedelta(seconds=1))
    ).path
    everything = "\n".join(p.read_text(encoding="utf-8") for p in folder.glob("*.csv"))
    for secret in (str(MEMBER), "Erika", "491701234567", '"member"'):
        assert secret not in everything, secret
    pseudo = {(r["peer_type"], r["peer_id"]): r for r in _rows(folder, "peer_profiles")}
    member = pseudo[("user", privacy.user(MEMBER))]
    assert (member["username"], member["first_name"], member["phone"]) == ("", "", "")
    assert (member["is_premium"], member["id_bucket"]) == ("1", "9")
    bot = pseudo[("user", privacy.user(BOT))]
    assert (bot["username"], bot["is_bot"]) == (
        "helperbot",
        "1",
    ), "bots keep public names"
    assert pseudo[("channel", str(ORIGIN))]["title"] == "Origin News"
    senders = {
        r["sender_peer_id"] for r in _rows(folder, "messages") if r["sender_type"]
    }
    assert (
        privacy.user(MEMBER) in senders
    ), "profiles join to messages via the pseudonym"
    versions = _rows(folder, "peer_profile_versions")
    assert all(v["raw_json"] == "" for v in versions if v["peer_type"] == "user")
    assert any(
        json.loads(v["raw_json"])["title"] == "Origin News"
        for v in versions
        if v["peer_type"] == "channel"
    )
    assert "## User profiles" in (folder / "README.md").read_text(encoding="utf-8")
    assert "id_bucket" in explanation_markdown()


def test_schema_matches_profile_fields(db: Database) -> None:
    conn = db.connection()
    current = {row[1] for row in conn.execute("PRAGMA table_info(peer_profiles)")}
    versions = {
        row[1] for row in conn.execute("PRAGMA table_info(peer_profile_versions)")
    }
    assert set(DESCRIPTIVE_COLUMNS) | set(VOLATILE_COLUMNS) <= current
    assert set(DESCRIPTIVE_COLUMNS) <= versions
    assert not set(VOLATILE_COLUMNS) & versions
