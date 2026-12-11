"""Baustein 3: snowball sampling (candidates, waves, methods text)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest
from telethon.tl import types

from frog import cli
from frog.analysis.snowball import (
    SnowballError,
    SnowballRules,
    propose,
    save_wave,
    snowball_methods,
    waves,
)
from frog.collection.collector import CollectionConfig, collect_channel
from frog.storage.database import Database
from frog.storage.runs import start_run
from tests.fakes import T0, Clock, FakeChannel, FakeTelegramClient, make_message

A, B = 1001, 1002  # collected
C, D = 1003, 1004  # referenced only


def _fwd(message_id: int, channel_id: int, source: int, day: int) -> Any:
    return make_message(
        message_id,
        channel_id=channel_id,
        date=T0 + timedelta(days=day),
        fwd_from=types.MessageFwdHeader(
            date=T0, from_id=types.PeerChannel(source), channel_post=1
        ),
    )


def _link(message_id: int, channel_id: int, url: str, day: int) -> Any:
    text = f"see {url}"
    return make_message(
        message_id,
        channel_id=channel_id,
        text=text,
        date=T0 + timedelta(days=day),
        entities=[types.MessageEntityUrl(offset=4, length=len(url))],
    )


@pytest.fixture
def sb_db(db: Database) -> Database:
    c_entity = types.Channel(
        id=C,
        title="Channel C",
        photo=types.ChatPhotoEmpty(),
        date=T0,
        broadcast=True,
        username="cchannel",
    )
    a = FakeChannel(A, username="achannel", title="A")
    b = FakeChannel(B, username="bchannel", title="B")
    a.entities = [c_entity]
    b.entities = [c_entity]
    a.add(_fwd(1, A, C, 1))
    a.add(_fwd(2, A, C, 2))
    a.add(_fwd(3, A, D, 3))
    a.add(_link(4, A, "t.me/unknownchan", 4))
    a.add(_fwd(5, A, B, 1))  # B is collected: never a candidate
    b.add(_link(1, B, "t.me/cchannel/5", 2))
    client = FakeTelegramClient(a, b)
    for channel_id in (A, B):
        asyncio.run(
            collect_channel(
                db=db,
                client=client,
                channel_id=channel_id,
                run_id=start_run(db, run_type="scrape", config={}),
                account_key=None,
                config=CollectionConfig(),
                clock=Clock(T0 + timedelta(days=10)),
            )
        )
    return db


def test_rules_select_and_rank_candidates(sb_db: Database) -> None:
    default = propose(sb_db)
    assert [c.node for c in default] == [str(C)]
    c = default[0]
    assert (c.referring_chats, c.messages, c.forward_messages, c.link_messages) == (
        2,
        3,
        2,
        1,
    )
    assert (c.reference, c.title) == ("@cchannel", "Channel C")
    wide = propose(sb_db, SnowballRules(min_referring_chats=1))
    assert [x.node for x in wide] == [str(C), str(D)]
    assert wide[1].reference == str(D), "no username known: ID only"
    assert propose(sb_db, SnowballRules(min_referring_chats=1, min_messages=2))[
        0
    ].node == str(C)
    unresolved = propose(
        sb_db, SnowballRules(min_referring_chats=1, include_unresolved=True)
    )
    assert "@unknownchan" in [x.node for x in unresolved]
    capped = propose(sb_db, SnowballRules(min_referring_chats=1, max_candidates=1))
    assert len(capped) == 1
    links_only = propose(
        sb_db, SnowballRules(min_referring_chats=1, edge_types=("link",))
    )
    assert [x.node for x in links_only] == [str(C)]
    for bad in (
        {"min_referring_chats": 0},
        {"max_candidates": 0},
        {"edge_types": ("likes",)},
    ):
        with pytest.raises(SnowballError):
            SnowballRules(**bad)


def test_waves_store_decisions_and_exclude_decided(sb_db: Database) -> None:
    rules = SnowballRules(min_referring_chats=1)
    candidates = propose(sb_db, rules)
    wave = save_wave(
        sb_db,
        rules,
        candidates,
        [str(C)],
        note="first wave",
        clock=Clock(T0 + timedelta(days=11)),
    )
    assert (wave.wave_id, wave.candidates, wave.accepted, wave.collected_chats) == (
        1,
        2,
        1,
        2,
    )
    assert wave.references == ["@cchannel"]
    # Accepted and rejected chats are not proposed again.
    assert propose(sb_db, rules) == []
    again = propose(sb_db, SnowballRules(min_referring_chats=1, include_rejected=True))
    assert [(x.node, x.previous_decision) for x in again] == [(str(D), "rejected")]
    with pytest.raises(SnowballError, match="not proposed"):
        save_wave(sb_db, rules, again, ["9999"])
    with pytest.raises(SnowballError, match="no candidates"):
        save_wave(sb_db, rules, [], [])
    stored = waves(sb_db)
    assert (
        stored[0].note == "first wave" and stored[0].rules["min_referring_chats"] == 1
    )
    decisions = dict(
        sb_db.connection()
        .execute("SELECT node, decision FROM snowball_candidates")
        .fetchall()
    )
    assert decisions == {str(C): "accepted", str(D): "rejected"}
    text = snowball_methods(sb_db)
    assert "1 snowball wave(s)" in text
    assert (
        "referred to (forwards, links) by at least 1 different collected chat(s)"
        in text
    )
    assert "2 candidate(s) proposed, 1 accepted (note: first wave)" in text


def test_cli_snowball(sb_db: Database, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(sb_db.path)
    assert cli.main(["snowball", "--db", db, "--min-chats", "1"]) == 0
    out = capsys.readouterr().out
    assert "Preview only" in out and "Channel C" in out
    assert (
        cli.main(
            [
                "snowball",
                "--db",
                db,
                "--min-chats",
                "1",
                "--accept",
                "all",
                "--note",
                "cli",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Wave 1 saved: 2 accepted." in out and "@cchannel" in out and str(D) in out
    assert cli.main(["snowball", "--db", db, "--report"]) == 0
    assert "Wave 1" in capsys.readouterr().out
    assert cli.main(["snowball", "--db", db, "--types", "likes"]) == 2
