"""Data View browser (search, filters, pagination) and Parquet export."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from frog.collection.collector import CollectionConfig, collect_channel
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage import parquet_export
from frog.storage.browse import (
    BrowseQueryError,
    BrowseRequest,
    browse_messages,
    channel_overview,
    fts_query,
    message_detail,
)
from frog.storage.database import Database
from frog.storage.dataset_export import ExportOptionsError, export_dataset
from frog.storage.privacy import ExportPrivacy
from frog.storage.runs import start_run
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    make_comment,
    make_message,
    make_user,
)

CHANNEL, OTHER, GROUP = 1001, 1002, 2002
TEXTS = {
    1: "Die Impfung ist freiwillig",
    2: "Impfpflicht? Nein danke!",
    3: "Freie Wahl für alle",
    4: "Wetterbericht für Montag",
    5: "Café und Kuchen",  # accent
}


def _collect(
    db: Database, client: FakeTelegramClient, channel_id: int, clock: Clock, **cfg: Any
) -> None:
    asyncio.run(
        collect_channel(
            db=db,
            client=client,
            channel_id=channel_id,
            run_id=start_run(db, run_type="scrape", config={}),
            account_key=None,
            config=CollectionConfig(**cfg),
            clock=clock,
        )
    )


@pytest.fixture
def filled(db: Database) -> Database:
    group = FakeChannel(GROUP, username="chat", title="Chat", megagroup=True)
    group.entities = [make_user(501)]
    main = FakeChannel(
        CHANNEL,
        title="Main",
        discussion=group,
        thread_tops={1: 70},
        full={"participants_count": 900},
    )
    for message_id, text in TEXTS.items():
        main.add(
            make_message(
                message_id,
                text=text,
                views=message_id * 100,
                date=T0 + timedelta(days=message_id),
                replies=1 if message_id == 1 else None,
                replies_channel_id=GROUP if message_id == 1 else None,
                replies_max_id=71 if message_id == 1 else None,
            )
        )
    group.add(
        make_comment(71, group_id=GROUP, top_id=70, from_user=501, text="Impfung? Gut.")
    )
    other = FakeChannel(OTHER, username="other", title="Other")
    other.add(make_message(1, channel_id=OTHER, text="Impfung im Ausland", views=5))
    client = FakeTelegramClient(main, other)
    clock = Clock(T0 + timedelta(days=6))
    _collect(db, client, CHANNEL, clock, collect_comments=True)
    _collect(db, client, OTHER, clock)
    # Eight days later (7-day re-check due): post 2 edited, post 4 deleted.
    main.messages[2] = make_message(
        2, text="Impfpflicht? Nein!", views=999, edit_date=T0 + timedelta(days=7)
    )
    del main.messages[4]
    clock.advance(days=8)
    _collect(db, client, CHANNEL, clock, collect_comments=True)
    return db


def _ids(page: Any) -> list[tuple[int, int]]:
    return [(row["channel_id"], row["message_id"]) for row in page.rows]


def test_fts_query_is_safe_and_supports_operators() -> None:
    assert fts_query("impfung pflicht") == '"impfung" "pflicht"'
    assert fts_query('"freie wahl" OR impf*') == '"freie wahl" OR "impf"*'
    assert fts_query("a NOT b") == '"a" NOT "b"'
    assert fts_query('c++ (x) "quote""') == '"c++" "(x)" "quote"'
    assert fts_query("OR word OR") == '"word"'
    with pytest.raises(BrowseQueryError):
        fts_query('  "" * ')


def test_search_filters_sorting_and_pagination(filled: Database) -> None:
    db = filled
    every = browse_messages(db, BrowseRequest(page_size=200))
    assert every.total == 7  # 5 posts + 1 other + 1 comment

    hits = browse_messages(db, BrowseRequest(search="impf*"))
    assert sorted(_ids(hits)) == [(CHANNEL, 1), (CHANNEL, 2), (OTHER, 1), (GROUP, 71)]
    marked = {
        r["message_id"]: r["snippet"] for r in hits.rows if r["channel_id"] == CHANNEL
    }
    assert "⁣[[Impfung]]⁣" in marked[1]

    assert _ids(browse_messages(db, BrowseRequest(search='"freie wahl"'))) == [
        (CHANNEL, 3)
    ]
    assert _ids(browse_messages(db, BrowseRequest(search="cafe"))) == [(CHANNEL, 5)]
    assert (
        len(browse_messages(db, BrowseRequest(search="impfung NOT ausland")).rows) == 2
    )

    only_main = browse_messages(
        db, BrowseRequest(channel_ids=[CHANNEL], search="impf*")
    )
    assert sorted(_ids(only_main)) == [(CHANNEL, 1), (CHANNEL, 2)]

    dated = browse_messages(
        db,
        BrowseRequest(
            channel_ids=[CHANNEL],
            date_from=date(2026, 3, 3),
            date_to=date(2026, 3, 4),
            sort="date_asc",
        ),
    )
    assert _ids(dated) == [(CHANNEL, 2), (CHANNEL, 3)]

    assert _ids(browse_messages(db, BrowseRequest(state="deleted"))) == [(CHANNEL, 4)]
    assert _ids(browse_messages(db, BrowseRequest(state="edited"))) == [(CHANNEL, 2)]
    assert _ids(browse_messages(db, BrowseRequest(state="comments"))) == [(GROUP, 71)]

    by_views = browse_messages(
        db, BrowseRequest(channel_ids=[CHANNEL], sort="views_desc")
    )
    assert by_views.rows[0]["message_id"] == 2 and by_views.rows[0]["views"] == 999

    first = browse_messages(
        db, BrowseRequest(channel_ids=[CHANNEL], page=1, page_size=2)
    )
    third = browse_messages(
        db, BrowseRequest(channel_ids=[CHANNEL], page=3, page_size=2)
    )
    assert (first.total, first.pages, len(third.rows)) == (5, 3, 1)
    assert _ids(first) == [(CHANNEL, 5), (CHANNEL, 4)]

    for bad in (
        {"sort": "nope"},
        {"state": "nope"},
        {"page": 0},
        {"page_size": 500},
        {"sort": "relevance"},
        {"date_from": date(2026, 3, 5), "date_to": date(2026, 3, 1)},
    ):
        with pytest.raises(BrowseQueryError):
            BrowseRequest(**bad)
    assert (
        browse_messages(db, BrowseRequest(search="impf*", sort="relevance")).total == 4
    )


def test_message_detail_and_channel_overview(filled: Database) -> None:
    detail = message_detail(filled, CHANNEL, 2)
    assert detail is not None
    assert [v["text"] for v in detail["versions"]] == [
        "Impfpflicht? Nein danke!",
        "Impfpflicht? Nein!",
    ]
    assert [e["views"] for e in detail["engagement"]] == [200, 999]
    assert [e["event_type"] for e in detail["events"]] == ["edited"]
    thread = message_detail(filled, CHANNEL, 1)
    assert thread is not None and thread["comment_thread"][0]["comments_stored"] == 1
    comment = message_detail(filled, GROUP, 71)
    assert comment is not None and comment["comment_of"] == [
        {"post_channel_id": CHANNEL, "post_message_id": 1}
    ]
    assert message_detail(filled, CHANNEL, 999) is None

    overview = {row["channel_id"]: row for row in channel_overview(filled)}
    assert overview[CHANNEL]["messages"] == 5 and overview[CHANNEL]["deleted"] == 1
    assert overview[CHANNEL]["subscribers"] == 900
    assert overview[GROUP]["is_discussion_group"] == 1
    assert overview[OTHER]["is_discussion_group"] == 0


@pytest.mark.skipif(not parquet_export.available(), reason="pyarrow not installed")
def test_parquet_export_types_and_loaders(filled: Database, tmp_path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    pseudonymizer = Pseudonymizer(b"p" * 32)
    report = export_dataset(
        filled,
        tmp_path,
        ExportPrivacy(pseudonymizer=pseudonymizer, key_mode="project"),
        parquet=True,
    )
    folder = report.path
    messages = pq.read_table(folder / "messages.parquet")
    assert messages.num_rows == report.row_counts["messages"] == 7
    schema = messages.schema
    assert schema.field("channel_id").type == pa.int64()
    assert schema.field("date_utc").type == pa.timestamp("us", tz="UTC")
    assert schema.field("deleted_detected_at").type == pa.timestamp("us", tz="UTC")
    assert schema.field("sender_peer_id").type == pa.string()
    senders = set(messages.column("sender_peer_id").to_pylist()) - {None}
    assert senders == {pseudonymizer.user(501)}
    comments = pq.read_table(folder / "comments.parquet")
    assert comments.column("sender_peer_id").to_pylist() == [pseudonymizer.user(501)]
    quality = pq.read_table(folder / "quality_channels.parquet")
    assert quality.num_rows == report.row_counts["quality_channels"]
    empty = pq.read_table(folder / "legacy_imports.parquet")
    assert empty.num_rows == 0
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["parquet"] is True
    assert manifest["tables"][0]["parquet_file"] == "channels.parquet"

    # The Python loader reads Parquet when present, CSV otherwise.
    if importlib.util.find_spec("pandas") is not None:
        spec = importlib.util.spec_from_file_location(
            "load_frog", folder / "load_frog.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        tables = module.load_frog(folder)
        assert len(tables["messages"]) == 7
        assert str(tables["messages"]["date_utc"].dtype).startswith("datetime64")
        for path in folder.glob("*.parquet"):
            path.unlink()
        from_csv = module.load_frog(folder)
        assert len(from_csv["messages"]) == 7
        assert str(from_csv["messages"]["date_utc"].dtype).startswith("datetime64")
    assert "load_frog" in (folder / "load_frog.R").read_text(encoding="utf-8")


def test_parquet_needs_pyarrow(
    filled: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parquet_export, "available", lambda: False)
    with pytest.raises(ExportOptionsError, match="pyarrow"):
        export_dataset(filled, tmp_path, ExportPrivacy.disabled(), parquet=True)
    plain = export_dataset(filled, tmp_path, ExportPrivacy.disabled())
    assert not list(plain.path.glob("*.parquet"))
