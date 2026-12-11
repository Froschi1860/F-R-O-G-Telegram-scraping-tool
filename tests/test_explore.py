"""Baustein 3: exploration overview (activity, posting times, top lists)."""

from __future__ import annotations

import asyncio
import csv
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from telethon.tl import types

from frog import cli
from frog.analysis.explore import (
    ExploreError,
    ExploreOptions,
    chat_list,
    export_overview,
    overview,
)
from frog.collection.collector import CollectionConfig, collect_channel
from frog.storage.database import Database
from frog.storage.runs import start_run
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    make_comment,
    make_message,
)

A, B, GROUP, SOURCE = 1001, 1003, 2002, 9999  # T0 = Sunday 2026-03-01 12:00 UTC


def _msg(
    message_id: int, chat: int, text: str, when: Any, *spans: tuple[str, str], **kw: Any
) -> Any:
    kinds = {
        "url": types.MessageEntityUrl,
        "hashtag": types.MessageEntityHashtag,
        "cashtag": types.MessageEntityCashtag,
        "mention": types.MessageEntityMention,
    }
    entities = [
        kinds[kind](offset=text.index(token), length=len(token))
        for token, kind in spans
    ]
    return make_message(
        message_id, channel_id=chat, text=text, date=when, entities=entities, **kw
    )


@pytest.fixture
def explore_db(db: Database) -> Database:
    group = FakeChannel(GROUP, username="talk", title="Talk", megagroup=True)
    for comment_id in (51, 52):
        group.add(
            make_comment(
                comment_id, group_id=GROUP, top_id=50, text=f"comment {comment_id}"
            )
        )
    a = FakeChannel(
        A, username="a", title="Channel A", discussion=group, thread_tops={2: 50}
    )
    text1 = "Read https://example.org/a #Impfung @someone"
    a.add(
        _msg(
            1,
            A,
            text1,
            T0,
            ("https://example.org/a", "url"),
            ("#Impfung", "hashtag"),
            ("@someone", "mention"),
            views=100,
        )
    )
    a.add(
        make_message(
            2,
            channel_id=A,
            text="post with comments",
            date=T0 + timedelta(hours=1),
            views=300,
            replies=2,
            replies_channel_id=GROUP,
            replies_max_id=52,
        )
    )
    a.add(
        make_message(
            3,
            channel_id=A,
            text="forwarded",
            date=T0 + timedelta(days=1),
            views=50,
            fwd_from=types.MessageFwdHeader(
                date=T0, from_id=types.PeerChannel(SOURCE), channel_post=4
            ),
        )
    )
    text4 = (
        "See https://t.me/x and https://example.org/b and https://news.test/c #impfung"
    )
    a.add(
        _msg(
            4,
            A,
            text4,
            T0 + timedelta(days=8, hours=-4),
            ("https://t.me/x", "url"),
            ("https://example.org/b", "url"),
            ("https://news.test/c", "url"),
            ("#impfung", "hashtag"),
        )
    )
    b = FakeChannel(B, username="b", title="Channel B")
    text5 = "Price https://example.org/z $BTC"
    b.add(
        _msg(
            5,
            B,
            text5,
            T0 + timedelta(days=1, hours=8),
            ("https://example.org/z", "url"),
            ("$BTC", "cashtag"),
        )
    )
    client = FakeTelegramClient(a, b)
    for chat in (A, B):
        asyncio.run(
            collect_channel(
                db=db,
                client=client,
                channel_id=chat,
                run_id=start_run(db, run_type="scrape", config={}),
                account_key=None,
                config=CollectionConfig(collect_comments=True),
                clock=Clock(T0 + timedelta(days=10)),
            )
        )
    return db


def test_totals_and_activity(explore_db: Database) -> None:
    data = overview(explore_db)
    totals = data["totals"]
    assert (totals["messages"], totals["chats"]) == (
        5,
        2,
    ), "comments left out by default"
    assert (totals["forwarded"], totals["with_links"], totals["with_text"]) == (1, 3, 5)
    assert totals["first_utc"].startswith("2026-03-01T12:00") and totals[
        "last_utc"
    ].startswith("2026-03-09T08:00")
    assert [(a["period"], a["messages"], a["forwarded"]) for a in data["activity"]] == [
        ("2026-03-01", 2, 0),
        ("2026-03-02", 2, 1),
        ("2026-03-09", 1, 0),
    ]
    assert data["activity"][0]["views_median"] == 200  # median of 100 and 300
    weeks = overview(explore_db, ExploreOptions(bucket="week"))["activity"]
    assert [(a["period"], a["messages"]) for a in weeks] == [
        ("2026-02-23", 2),
        ("2026-03-02", 2),
        ("2026-03-09", 1),
    ]
    months = overview(explore_db, ExploreOptions(bucket="month"))["activity"]
    assert [(a["period"], a["messages"]) for a in months] == [("2026-03", 5)]


def test_posting_times(explore_db: Database) -> None:
    data = overview(explore_db)
    hours = data["hours_utc"]
    assert (hours[12], hours[13], hours[20], hours[8], sum(hours)) == (2, 1, 1, 1, 5)
    assert data["weekdays"] == [3, 0, 0, 0, 0, 0, 2]  # Monday first; T0 is a Sunday


def test_top_lists(explore_db: Database) -> None:
    data = overview(explore_db)
    assert data["domains"] == [
        {"domain": "example.org", "messages": 3, "chats": 2},
        {"domain": "news.test", "messages": 1, "chats": 1},
    ], "t.me left out, each post counted once per domain"
    assert data["hashtags"] == [
        {"tag": "impfung", "kind": "hashtag", "messages": 2, "chats": 1},
        {"tag": "btc", "kind": "cashtag", "messages": 1, "chats": 1},
    ]
    assert [(s["channel_id"], s["messages"]) for s in data["forward_sources"]] == [
        (SOURCE, 1)
    ]
    assert data["mentions"] == [{"username": "someone", "messages": 1, "chats": 1}]
    assert overview(explore_db, ExploreOptions(top=1))["domains"] == data["domains"][:1]


def test_filters_and_comments(explore_db: Database) -> None:
    only_b = overview(explore_db, ExploreOptions(channel_ids=(B,)))
    assert (only_b["totals"]["messages"], only_b["hashtags"][0]["tag"]) == (1, "btc")
    day = overview(
        explore_db, ExploreOptions(date_from=date(2026, 3, 2), date_to=date(2026, 3, 2))
    )
    assert day["totals"]["messages"] == 2
    stored = (
        explore_db.connection().execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    )
    with_comments = overview(explore_db, ExploreOptions(include_comments=True))[
        "totals"
    ]
    assert (
        stored > 5
        and with_comments["messages"] == stored
        and with_comments["chats"] == 3
    )
    group = overview(explore_db, ExploreOptions(channel_ids=(GROUP,)))["totals"]
    assert group["messages"] == stored - 5, "selecting the group shows its comments"
    chats = {c["channel_id"]: c for c in chat_list(explore_db)}
    assert (
        chats[GROUP]["discussion_group"] is True
        and chats[A]["discussion_group"] is False
    )
    assert chats[A]["messages"] == 4 and chats[A]["title"] == "Channel A"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"bucket": "year"},
        {"top": 0},
        {"date_from": date(2026, 3, 2), "date_to": date(2026, 3, 1)},
    ],
)
def test_invalid_options(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ExploreError):
        ExploreOptions(**kwargs)


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_export_and_cli(explore_db: Database, tmp_path: Path) -> None:
    folder = export_overview(
        explore_db, ExploreOptions(bucket="week"), tmp_path, clock=Clock(T0)
    )
    assert folder.name == "frog_explore_20260301T120000Z"
    assert {p.name for p in folder.iterdir()} == {
        "activity.csv",
        "hours_utc.csv",
        "weekdays.csv",
        "domains.csv",
        "hashtags.csv",
        "forward_sources.csv",
        "mentions.csv",
        "media.csv",
        "manifest.json",
        "README.md",
    }
    assert [r["messages"] for r in _rows(folder / "activity.csv")] == ["2", "2", "1"]
    assert _rows(folder / "weekdays.csv")[6] == {"weekday": "Sunday", "messages": "2"}
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert (
        manifest["options"]["bucket"] == "week" and manifest["totals"]["messages"] == 5
    )
    with pytest.raises(FileNotFoundError):
        export_overview(explore_db, ExploreOptions(), tmp_path / "missing")

    path = explore_db.path
    explore_db.close()
    out = tmp_path / "cli"
    assert (
        cli.main(
            [
                "explore",
                "--db",
                str(path),
                "--out",
                str(out),
                "--chat",
                str(B),
                "--bucket",
                "month",
            ]
        )
        == 0
    )
    (exported,) = out.iterdir()
    assert _rows(exported / "activity.csv") == [
        {
            "period": "2026-03",
            "messages": "1",
            "forwarded": "0",
            "deleted": "0",
            "views_median": "",
        }
    ]
    assert cli.main(["recipes", str(tmp_path / "recipes")]) == 0
    assert (tmp_path / "recipes" / "R" / "00_prepare.R").exists()
