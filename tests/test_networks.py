"""Baustein 3: channel networks (forwards, links, mentions)."""

from __future__ import annotations

import asyncio
import csv
import json
import random
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from telethon.tl import types

from frog import cli
from frog.analysis.networks import (
    Network,
    NetworkError,
    NetworkOptions,
    _adjacency,
    betweenness,
    build_network,
    export_network,
    pagerank,
)
from frog.collection.collector import CollectionConfig, collect_channel
from frog.storage.database import Database
from frog.storage.runs import start_run
from tests.fakes import (
    T0,
    Clock,
    FakeChannel,
    FakeTelegramClient,
    make_message,
    make_user,
)

A, B, C = 1001, 1002, 1003  # A, B collected; C only referenced
ALICE = 501


def _forward(message_id: int, channel_id: int, source: int, day: int, **kw: Any) -> Any:
    return make_message(
        message_id,
        channel_id=channel_id,
        date=T0 + timedelta(days=day),
        fwd_from=types.MessageFwdHeader(
            date=T0, from_id=types.PeerChannel(source), channel_post=1
        ),
        **kw,
    )


def _text(
    message_id: int,
    channel_id: int,
    text: str,
    day: int,
    *spans: tuple[str, str],
    **kw: Any,
) -> Any:
    entities: list[Any] = []
    for token, kind in spans:
        offset = text.index(token)
        if kind == "url":
            entities.append(types.MessageEntityUrl(offset=offset, length=len(token)))
        else:
            entities.append(
                types.MessageEntityMention(offset=offset, length=len(token))
            )
    return make_message(
        message_id,
        channel_id=channel_id,
        text=text,
        date=T0 + timedelta(days=day),
        entities=entities,
        **kw,
    )


@pytest.fixture
def net_db(db: Database) -> Database:
    a = FakeChannel(A, username="achannel", title="Channel A")
    a.entities = [make_user(ALICE, username="alice")]
    b = FakeChannel(B, username="bchannel", title="Channel B")
    a.add(_forward(1, A, B, day=1))
    a.add(_forward(2, A, B, day=3))
    a.add(_forward(3, A, C, day=2))
    a.add(_forward(4, A, A, day=2))  # self-forward
    text = "see t.me/bchannel and @BChannel"
    a.add(_text(5, A, text, 4, ("t.me/bchannel", "url"), ("@BChannel", "mention")))
    text = "hi @alice and @someoneelse, join t.me/+AbCdEf and t.me/c/1003/7"
    a.add(
        _text(
            6,
            A,
            text,
            5,
            ("@alice", "mention"),
            ("@someoneelse", "mention"),
            ("t.me/+AbCdEf", "url"),
            ("t.me/c/1003/7", "url"),
            from_user=ALICE,
        )
    )
    b.add(_forward(1, B, A, day=2))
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


def _edges(network: Network) -> dict[tuple[str, str, str], int]:
    return {(e.source, e.target, e.type): e.weight for e in network.edges}


def test_edges_nodes_and_direction(net_db: Database) -> None:
    network = build_network(net_db)
    assert _edges(network) == {
        ("1001", "1002", "forward"): 2,
        ("1001", "1003", "forward"): 1,
        ("1001", "1002", "link"): 1,
        ("1001", "1003", "link"): 1,  # t.me/c/1003/7
        ("1001", "1002", "mention"): 1,
        ("1001", "@someoneelse", "mention"): 1,  # unresolved, @alice is a user
        ("1002", "1001", "forward"): 1,
    }
    forward = next(
        e
        for e in network.edges
        if (e.source, e.target, e.type) == ("1001", "1002", "forward")
    )
    assert (forward.first_utc or "").startswith("2026-03-02") and (
        forward.last_utc or ""
    ).startswith("2026-03-04")
    nodes = network.nodes
    assert (nodes["1001"].label, nodes["1001"].collected, nodes["1001"].kind) == (
        "Channel A",
        True,
        "channel",
    )
    assert nodes["1003"].collected is False and nodes["1003"].messages == 0
    assert nodes["@someoneelse"].kind == "unresolved"
    summary = network.summary()
    assert (summary["nodes"], summary["collected_nodes"], summary["edges"]) == (4, 2, 4)
    assert summary["reciprocity"] == pytest.approx(0.5)  # A<->B of 4 directed pairs
    assert summary["messages_by_type"] == {"forward": 4, "link": 2, "mention": 2}
    metrics = nodes["1002"].metrics
    assert (metrics["in_degree"], metrics["in_strength"], metrics["out_degree"]) == (
        1,
        4,
        1,
    )
    assert nodes["1001"].metrics["out_strength"] == 7
    # B receives the most forwards, but B forwards only A and passes its whole
    # rank on, so A ranks first (same result as networkx).
    ranking = sorted(network.nodes.values(), key=lambda n: -n.metrics["pagerank"])
    assert [n.key for n in ranking[:2]] == ["1001", "1002"]


def test_options_filter_the_network(net_db: Database) -> None:
    only_collected = build_network(net_db, NetworkOptions(collected_only=True))
    assert set(only_collected.nodes) == {"1001", "1002"}
    no_unresolved = build_network(net_db, NetworkOptions(include_unresolved=False))
    assert "@someoneelse" not in no_unresolved.nodes
    forwards = build_network(net_db, NetworkOptions(edge_types=("forward",)))
    assert {e.type for e in forwards.edges} == {"forward"}
    loops = build_network(
        net_db, NetworkOptions(edge_types=("forward",), self_loops=True)
    )
    assert ("1001", "1001", "forward") in _edges(loops)
    heavy = build_network(net_db, NetworkOptions(min_weight=2))
    assert _edges(heavy) == {("1001", "1002", "forward"): 2}
    dated = build_network(
        net_db, NetworkOptions(date_from=date(2026, 3, 3), date_to=date(2026, 3, 4))
    )
    # 2026-03-03 to 03-04: A forwards B (msg 2) and C (msg 3), B forwards A.
    assert _edges(dated) == {
        ("1001", "1002", "forward"): 1,
        ("1001", "1003", "forward"): 1,
        ("1002", "1001", "forward"): 1,
    }
    sources = build_network(net_db, NetworkOptions(channel_ids=(B,)))
    assert {e.source for e in sources.edges} == {"1002"}
    for bad in (
        {"edge_types": ("likes",)},
        {"edge_types": ()},
        {"min_weight": 0},
        {"date_from": date(2026, 3, 5), "date_to": date(2026, 3, 1)},
    ):
        with pytest.raises(NetworkError):
            NetworkOptions(**bad)


def test_metrics_match_networkx() -> None:
    nx = pytest.importorskip("networkx")
    pytest.importorskip("scipy")
    rng = random.Random(7)
    for trial in range(5):
        nodes = [str(i) for i in range(12)]
        out: dict[str, dict[str, float]] = {n: {} for n in nodes}
        graph = nx.DiGraph()
        graph.add_nodes_from(nodes)
        for _ in range(30):
            s, t = rng.sample(nodes, 2)
            w = float(rng.randint(1, 5))
            out[s][t] = out[s].get(t, 0.0) + w
        for s, targets in out.items():
            for t, w in targets.items():
                graph.add_edge(s, t, weight=w)
        ours = pagerank(out, nodes)
        theirs = nx.pagerank(
            graph, alpha=0.85, weight="weight", tol=1e-12, max_iter=2000
        )
        for n in nodes:
            assert ours[n] == pytest.approx(theirs[n], abs=1e-6)
        ours_b = betweenness(out, nodes)
        theirs_b = nx.betweenness_centrality(graph, normalized=True)
        for n in nodes:
            assert ours_b[n] == pytest.approx(theirs_b[n], abs=1e-9)
    assert pagerank({}, []) == {}


def test_export_files_open_in_standard_tools(net_db: Database, tmp_path: Path) -> None:
    network = build_network(net_db)
    folder = export_network(network, tmp_path, clock=Clock(T0))
    assert {p.name for p in folder.iterdir()} == {
        "nodes.csv",
        "edges.csv",
        "network.gexf",
        "network.graphml",
        "manifest.json",
        "README.md",
    }
    with (folder / "nodes.csv").open(encoding="utf-8") as handle:
        nodes = list(csv.DictReader(handle))
    assert nodes[0]["id"] == "1001", "sorted by PageRank"
    assert {n["id"] for n in nodes} == set(network.nodes)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert (
        manifest["summary"]["nodes"] == 4
        and "source refers to target" in manifest["direction"]
    )
    ET.parse(folder / "network.gexf")
    nx = pytest.importorskip("networkx")
    gexf = nx.read_gexf(folder / "network.gexf")
    assert gexf.is_directed() and gexf.number_of_nodes() == 4
    assert gexf.nodes["1001"]["label"] == "Channel A"
    graphml = nx.read_graphml(folder / "network.graphml")
    # One edge per type: forward, link and mention between A and B.
    assert graphml.number_of_nodes() == 4 and graphml.number_of_edges() == 7
    with pytest.raises(FileNotFoundError):
        export_network(network, tmp_path / "missing")


def test_cli_network(
    net_db: Database, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "nets"
    code = cli.main(
        [
            "network",
            "--db",
            str(net_db.path),
            "--out",
            str(out),
            "--types",
            "forward,link",
            "--collected-only",
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "2 nodes" in printed and "frog_network_" in printed
    assert (
        cli.main(
            ["network", "--db", str(net_db.path), "--out", str(out), "--types", "likes"]
        )
        == 2
    )
