"""Baustein 3: diffusion cascades (forwarded copies of original posts)."""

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
from frog.analysis.diffusion import (
    DiffusionError,
    DiffusionOptions,
    adopter_stats,
    adoption_curve,
    build_cascades,
    cascade_detail,
    export_diffusion,
)
from frog.collection.collector import CollectionConfig, collect_channel
from frog.storage.database import Database
from frog.storage.runs import start_run
from tests.fakes import T0, Clock, FakeChannel, FakeTelegramClient, make_message

S, A, B, C = 1000, 1001, 1002, 1003  # S = source channel


def _copy(message_id: int, chat: int, post: int, published: Any, after_h: float) -> Any:
    return make_message(
        message_id,
        channel_id=chat,
        text=f"copy of {post}",
        date=published + timedelta(hours=after_h),
        views=100 * message_id,
        fwd_from=types.MessageFwdHeader(
            date=published, from_id=types.PeerChannel(S), channel_post=post
        ),
    )


@pytest.fixture
def cascade_db(db: Database) -> Database:
    day1, day3 = T0, T0 + timedelta(days=2)
    source = FakeChannel(S, username="source", title="Source")
    source.add(
        make_message(7, channel_id=S, text="Original seven", date=day1, forwards=42)
    )
    source.add(make_message(8, channel_id=S, text="Original eight", date=day3))
    source.add(_copy(9, S, 7, day1, 5))  # the source forwards its own post
    chats = {
        A: FakeChannel(A, username="a"),
        B: FakeChannel(B, username="b"),
        C: FakeChannel(C, username="c"),
    }
    chats[A].add(_copy(1, A, 7, day1, 1))
    chats[B].add(_copy(1, B, 7, day1, 3))
    chats[C].add(_copy(1, C, 7, day1, 10))
    chats[A].add(_copy(2, A, 8, day3, 2))
    chats[B].add(_copy(2, B, 8, day3, 1))
    chats[C].add(_copy(2, C, 99, day3, 1))  # single copy of another post
    client = FakeTelegramClient(source, *chats.values())
    for chat in (S, A, B, C):
        asyncio.run(
            collect_channel(
                db=db,
                client=client,
                channel_id=chat,
                run_id=start_run(db, run_type="scrape", config={}),
                account_key=None,
                config=CollectionConfig(),
                clock=Clock(T0 + timedelta(days=5)),
            )
        )
    return db


def test_cascades_sizes_timing_and_order(cascade_db: Database) -> None:
    diffusion = build_cascades(cascade_db)
    assert [c.key for c in diffusion.cascades] == [f"{S}:7", f"{S}:8"]
    seven = diffusion.cascades[0].summary()
    assert (seven["size"], seven["reach"], seven["first_spreader"]) == (3, 3, A)
    assert (
        seven["lag_first_h"],
        seven["lag_50pct_h"],
        seven["lag_90pct_h"],
        seven["duration_h"],
    ) == (1, 3, 10, 10)
    assert seven["lag_median_h"] == 3
    assert (seven["original_collected"], seven["original_forwards_reported"]) == (
        True,
        42,
    )
    assert seven["text"] == "Original seven", "text of the original if collected"
    assert [c.rank for c in diffusion.cascades[0].copies] == [1, 2, 3]
    assert adoption_curve(diffusion.cascades[0]) == [(1.0, 1), (3.0, 2), (10.0, 3)]
    eight = diffusion.cascades[1].summary()
    assert (eight["size"], eight["first_spreader"]) == (2, B)
    summary = diffusion.summary()
    assert summary == {
        "cascades": 2,
        "copies": 5,
        "sources": 1,
        "adopting_chats": 3,
        "size_median": 2.5,
        "size_max": 3,
        "lag_first_median_h": 1.0,
    }

    adopters = {row["channel_id"]: row for row in adopter_stats(diffusion)}
    assert (adopters[A]["first_spreader"], adopters[B]["first_spreader"]) == (1, 1)
    assert adopters[C]["first_spreader"] == 0 and adopters[C]["lag_median_h"] == 10
    assert adopters[A]["lag_median_h"] == 1.5 and adopters[B]["first_share"] == 0.5

    detail = cascade_detail(diffusion, f"{S}:8")
    assert detail is not None and [c["channel_id"] for c in detail["copies"]] == [B, A]
    assert cascade_detail(diffusion, "nope") is None


def test_options(cascade_db: Database) -> None:
    with_self = build_cascades(cascade_db, DiffusionOptions(include_self=True))
    assert with_self.cascades[0].size == 4
    singles = build_cascades(cascade_db, DiffusionOptions(min_size=1))
    assert f"{S}:99" in [c.key for c in singles.cascades]
    assert (
        build_cascades(cascade_db, DiffusionOptions(min_size=3)).summary()["cascades"]
        == 1
    )
    dated = build_cascades(cascade_db, DiffusionOptions(date_from=date(2026, 3, 2)))
    assert [c.key for c in dated.cascades] == [f"{S}:8"]
    assert (
        build_cascades(cascade_db, DiffusionOptions(source_channel_ids=(A,))).cascades
        == []
    )
    for bad in (
        {"min_size": 0},
        {"date_from": date(2026, 3, 5), "date_to": date(2026, 3, 1)},
    ):
        with pytest.raises(DiffusionError):
            DiffusionOptions(**bad)


def test_export_and_cli(
    cascade_db: Database, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    diffusion = build_cascades(cascade_db)
    folder = export_diffusion(cascade_db, diffusion, tmp_path, clock=Clock(T0))
    with (folder / "cascades.csv").open(encoding="utf-8") as handle:
        cascades = list(csv.DictReader(handle))
    assert [r["cascade"] for r in cascades] == [f"{S}:7", f"{S}:8"]
    assert (
        cascades[0]["source_title"] == "Source" and cascades[0]["lag_90pct_h"] == "10.0"
    )
    with (folder / "cascade_copies.csv").open(encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 5
    with (folder / "adopters.csv").open(encoding="utf-8") as handle:
        assert {r["channel_id"] for r in csv.DictReader(handle)} == {
            str(A),
            str(B),
            str(C),
        }
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["summary"]["cascades"] == 2
    assert "not observable" in (folder / "README.md").read_text(encoding="utf-8")

    out = tmp_path / "cli"
    assert (
        cli.main(
            [
                "diffusion",
                "--db",
                str(cascade_db.path),
                "--out",
                str(out),
                "--min-size",
                "3",
            ]
        )
        == 0
    )
    assert "1 cascades" in capsys.readouterr().out
    assert (
        cli.main(
            [
                "diffusion",
                "--db",
                str(cascade_db.path),
                "--out",
                str(out),
                "--min-size",
                "0",
            ]
        )
        == 2
    )
