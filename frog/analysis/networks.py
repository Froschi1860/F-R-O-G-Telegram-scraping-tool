"""Networks between Telegram channels and groups.

Nodes are channels and groups (never individual users). Edges are built
from the stored messages of the collected chats:

``forward``
    A message in chat A is a forward of a post of channel/group B.
``link``
    A message in A contains a Telegram link to B (``t.me/B``, ``t.me/B/123``,
    ``t.me/c/<id>/…``). Invite links (``t.me/+…``) cannot be attributed.
``mention``
    A message in A mentions ``@B`` and B is a known channel/group, or an
    unknown username (marked ``unresolved``; usernames known to belong to
    users are dropped).

Direction: every edge points **from the chat that refers (A) to the chat
referred to (B)** — who amplifies, cites or points to whom. In-degree and
PageRank therefore measure how much attention a chat receives from the
collected chats. For diffusion "flow" from B to A, reverse the edges.

Weights count messages (one forward/link/mention message = 1); first and
last message dates are kept per edge. Self-references are dropped unless
requested. Only chats FROG collected can be sources of edges; referenced
chats can be outside the collection (``collected = false``), which matters
for interpretation: their own outgoing edges are unknown.
"""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

import frog
from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database

EDGE_TYPES = ("forward", "link", "mention")
NodeKey = str  # "1234567890" for known IDs, "@name" for unresolved usernames


class NetworkError(ValueError):
    """Invalid network options."""


@dataclass(frozen=True)
class NetworkOptions:
    edge_types: tuple[str, ...] = EDGE_TYPES
    date_from: date | None = None
    date_to: date | None = None  # inclusive
    collected_only: bool = False  # only edges between collected chats
    include_unresolved: bool = True  # @usernames FROG cannot map to a chat
    min_weight: int = 1
    self_loops: bool = False
    channel_ids: tuple[int, ...] = ()  # restrict sources (empty = all)

    def __post_init__(self) -> None:
        unknown = set(self.edge_types) - set(EDGE_TYPES)
        if unknown or not self.edge_types:
            raise NetworkError(f"edge types must be some of {EDGE_TYPES}")
        if self.min_weight < 1:
            raise NetworkError("min_weight must be at least 1")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise NetworkError("start date after end date")

    def as_dict(self) -> dict[str, Any]:
        return {
            "edge_types": list(self.edge_types),
            "date_from": self.date_from.isoformat() if self.date_from else None,
            "date_to": self.date_to.isoformat() if self.date_to else None,
            "collected_only": self.collected_only,
            "include_unresolved": self.include_unresolved,
            "min_weight": self.min_weight,
            "self_loops": self.self_loops,
            "channel_ids": list(self.channel_ids),
        }


@dataclass
class Edge:
    source: NodeKey
    target: NodeKey
    type: str
    weight: int = 0
    first_utc: str | None = None
    last_utc: str | None = None

    def add(self, when: str) -> None:
        self.weight += 1
        if self.first_utc is None or when < self.first_utc:
            self.first_utc = when
        if self.last_utc is None or when > self.last_utc:
            self.last_utc = when


@dataclass
class Node:
    key: NodeKey
    label: str
    kind: str  # channel | group | unresolved
    collected: bool
    channel_id: int | None = None
    username: str | None = None
    messages: int = 0
    subscribers: int | None = None
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass
class Network:
    nodes: dict[NodeKey, Node]
    edges: list[Edge]
    options: NetworkOptions

    def summary(self) -> dict[str, Any]:
        n = len(self.nodes)
        pairs = {(e.source, e.target) for e in self.edges}
        reciprocal = sum(1 for (s, t) in pairs if (t, s) in pairs and s != t)
        by_type: dict[str, int] = defaultdict(int)
        for edge in self.edges:
            by_type[edge.type] += edge.weight
        components = {node.metrics.get("component") for node in self.nodes.values()}
        return {
            "nodes": n,
            "collected_nodes": sum(1 for node in self.nodes.values() if node.collected),
            "edges": len(pairs),
            "edge_rows": len(self.edges),
            "messages_by_type": dict(by_type),
            "density": len(pairs) / (n * (n - 1)) if n > 1 else 0.0,
            "reciprocity": reciprocal / len(pairs) if pairs else 0.0,
            "components": len(components - {None}),
        }


# Building ---------------------------------------------------------------------


def _norm(username: str | None) -> str | None:
    if not username:
        return None
    return username.strip().lstrip("@").lower() or None


_REF_NAME = re.compile(r"(?:t\.me/|telegram\.me/|@)?([A-Za-z0-9_]{4,})/?$")


class _Directory:
    """Maps usernames to chat IDs and knows which usernames are users."""

    def __init__(self, db: Database) -> None:
        conn = db.connection()
        self.chat_by_name: dict[str, int] = {}
        self.user_names: set[str] = set()
        self.titles: dict[int, str] = {}
        self.usernames: dict[int, str] = {}
        self.kinds: dict[int, str] = {}
        for row in conn.execute(
            "SELECT peer_type, peer_id, username, title, is_megagroup, is_broadcast "
            "FROM peer_profiles"
        ):
            name = _norm(row["username"])
            if row["peer_type"] == "user":
                if name:
                    self.user_names.add(name)
                continue
            channel_id = int(row["peer_id"])
            if name:
                self.chat_by_name[name] = channel_id
                self.usernames.setdefault(channel_id, row["username"])
            if row["title"]:
                self.titles.setdefault(channel_id, row["title"])
            if row["peer_type"] == "chat" or row["is_megagroup"]:
                self.kinds[channel_id] = "group"
            elif row["is_broadcast"]:
                self.kinds[channel_id] = "channel"
        for row in conn.execute("SELECT channel_id, username, title FROM channels"):
            channel_id = int(row["channel_id"])
            name = _norm(row["username"])
            if name:
                self.chat_by_name[name] = channel_id
                self.usernames[channel_id] = row["username"]
            if row["title"]:
                self.titles[channel_id] = row["title"]
        for row in conn.execute("SELECT channel_ref, channel_id FROM name_id_map"):
            match = _REF_NAME.search(str(row["channel_ref"]).strip())
            if match:
                self.chat_by_name.setdefault(
                    match.group(1).lower(), int(row["channel_id"])
                )
        for row in conn.execute(
            "SELECT DISTINCT discussion_channel_id FROM comment_threads"
        ):
            self.kinds[int(row[0])] = "group"
        self.user_names -= set(self.chat_by_name)

    def resolve(self, username: str | None) -> NodeKey | None:
        name = _norm(username)
        if name is None:
            return None
        if name in self.chat_by_name:
            return str(self.chat_by_name[name])
        if name in self.user_names:
            return None  # a person, not a chat
        return "@" + name


def _date_clause(options: NetworkOptions, column: str) -> tuple[str, list[Any]]:
    parts: list[str] = []
    params: list[Any] = []
    if options.date_from:
        parts.append(f"{column} >= ?")
        params.append(f"{options.date_from.isoformat()}T00:00:00.000000Z")
    if options.date_to:
        parts.append(f"{column} < ?")
        params.append(
            f"{(options.date_to + timedelta(days=1)).isoformat()}T00:00:00.000000Z"
        )
    if options.channel_ids:
        parts.append(f"m.channel_id IN ({','.join('?' * len(options.channel_ids))})")
        params.extend(int(c) for c in options.channel_ids)
    return (" AND " + " AND ".join(parts)) if parts else "", params


def build_network(db: Database, options: NetworkOptions | None = None) -> Network:
    options = options or NetworkOptions()
    directory = _Directory(db)
    conn = db.connection()
    collected = {
        int(row[0]): int(row[1])
        for row in conn.execute(
            "SELECT channel_id, COUNT(*) FROM messages GROUP BY channel_id"
        )
    }
    where, params = _date_clause(options, "m.date_utc")
    edges: dict[tuple[NodeKey, NodeKey, str], Edge] = {}
    counted: set[tuple[int, int, NodeKey, str]] = set()

    def add(
        source: int, message_id: int, target: NodeKey | None, kind: str, when: str
    ) -> None:
        """Count each message once per target and type (e.g. @Foo and t.me/foo)."""
        if target is None or (source, message_id, target, kind) in counted:
            return
        counted.add((source, message_id, target, kind))
        key = (str(source), target, kind)
        edge = edges.get(key)
        if edge is None:
            edge = edges[key] = Edge(str(source), target, kind)
        edge.add(when)

    if "forward" in options.edge_types:
        for row in conn.execute(
            "SELECT m.channel_id, m.message_id, f.from_peer_id, m.date_utc "
            "FROM message_forwards AS f "
            "JOIN messages AS m USING (channel_id, message_id) "
            f"WHERE f.from_peer_type = 'channel' AND f.from_peer_id IS NOT NULL{where}",
            params,
        ):
            add(int(row[0]), int(row[1]), str(int(row[2])), "forward", row[3])
    if "link" in options.edge_types:
        for row in conn.execute(
            "SELECT DISTINCT m.channel_id, m.message_id, u.tg_username, u.tg_channel_id, "
            "m.date_utc FROM message_urls AS u JOIN messages AS m "
            "USING (channel_id, message_id) "
            "WHERE (u.tg_username IS NOT NULL OR u.tg_channel_id IS NOT NULL) "
            f"AND u.tg_invite = 0{where}",
            params,
        ):
            target = (
                str(int(row["tg_channel_id"]))
                if row["tg_channel_id"] is not None
                else directory.resolve(row["tg_username"])
            )
            add(
                int(row["channel_id"]),
                int(row["message_id"]),
                target,
                "link",
                row["date_utc"],
            )
    if "mention" in options.edge_types:
        for row in conn.execute(
            "SELECT DISTINCT m.channel_id, m.message_id, mm.username, m.date_utc "
            "FROM message_mentions AS mm JOIN messages AS m "
            "USING (channel_id, message_id) "
            f"WHERE mm.kind = 'username'{where}",
            params,
        ):
            add(int(row[0]), int(row[1]), directory.resolve(row[2]), "mention", row[3])

    kept: list[Edge] = []
    for edge in edges.values():
        if edge.weight < options.min_weight:
            continue
        if not options.self_loops and edge.source == edge.target:
            continue
        if edge.target.startswith("@") and not options.include_unresolved:
            continue
        if options.collected_only and not (
            edge.target.lstrip("-").isdigit() and int(edge.target) in collected
        ):
            continue
        kept.append(edge)

    subscribers = {
        int(row[0]): row[1]
        for row in conn.execute(
            "SELECT channel_id, participants_count FROM channel_snapshots AS s "
            "WHERE observed_at = (SELECT MAX(observed_at) FROM channel_snapshots AS x "
            "WHERE x.channel_id = s.channel_id)"
        )
    }
    nodes: dict[NodeKey, Node] = {}
    for key in {e.source for e in kept} | {e.target for e in kept}:
        if key.startswith("@"):
            nodes[key] = Node(key, key, "unresolved", False, username=key[1:])
            continue
        channel_id = int(key)
        username = directory.usernames.get(channel_id)
        nodes[key] = Node(
            key=key,
            label=directory.titles.get(channel_id)
            or (f"@{username}" if username else key),
            kind=directory.kinds.get(channel_id, "channel"),
            collected=channel_id in collected,
            channel_id=channel_id,
            username=username,
            messages=collected.get(channel_id, 0),
            subscribers=subscribers.get(channel_id),
        )
    network = Network(
        nodes=nodes,
        edges=sorted(kept, key=lambda e: (e.source, e.target, e.type)),
        options=options,
    )
    compute_metrics(network)
    return network


# Metrics ----------------------------------------------------------------------


def _adjacency(
    network: Network,
) -> tuple[dict[NodeKey, dict[NodeKey, float]], list[NodeKey]]:
    """Weighted directed adjacency (edge types summed)."""
    out: dict[NodeKey, dict[NodeKey, float]] = {key: {} for key in network.nodes}
    for edge in network.edges:
        out[edge.source][edge.target] = (
            out[edge.source].get(edge.target, 0.0) + edge.weight
        )
    return out, sorted(network.nodes)


def pagerank(
    out: dict[NodeKey, dict[NodeKey, float]],
    nodes: Sequence[NodeKey],
    damping: float = 0.85,
    tolerance: float = 1e-10,
    max_iterations: int = 200,
) -> dict[NodeKey, float]:
    """Weighted PageRank by power iteration (dangling nodes spread uniformly)."""
    n = len(nodes)
    if n == 0:
        return {}
    rank = {node: 1.0 / n for node in nodes}
    strength = {node: sum(out[node].values()) for node in nodes}
    for _ in range(max_iterations):
        dangling = sum(rank[node] for node in nodes if strength[node] == 0)
        new = {node: (1 - damping) / n + damping * dangling / n for node in nodes}
        for node in nodes:
            if strength[node] == 0:
                continue
            share = damping * rank[node] / strength[node]
            for target, weight in out[node].items():
                new[target] += share * weight
        delta = sum(abs(new[node] - rank[node]) for node in nodes)
        rank = new
        if delta < n * tolerance:
            break
    return rank


def betweenness(
    out: dict[NodeKey, dict[NodeKey, float]], nodes: Sequence[NodeKey]
) -> dict[NodeKey, float]:
    """Directed, unweighted betweenness (Brandes), normalised by (n-1)(n-2)."""
    result = {node: 0.0 for node in nodes}
    for source in nodes:
        stack: list[NodeKey] = []
        predecessors: dict[NodeKey, list[NodeKey]] = {node: [] for node in nodes}
        paths = {node: 0.0 for node in nodes}
        paths[source] = 1.0
        distance = {node: -1 for node in nodes}
        distance[source] = 0
        queue = [source]
        head = 0
        while head < len(queue):
            node = queue[head]
            head += 1
            stack.append(node)
            for target in out[node]:
                if distance[target] < 0:
                    distance[target] = distance[node] + 1
                    queue.append(target)
                if distance[target] == distance[node] + 1:
                    paths[target] += paths[node]
                    predecessors[target].append(node)
        dependency = {node: 0.0 for node in nodes}
        while stack:
            node = stack.pop()
            for previous in predecessors[node]:
                dependency[previous] += (
                    paths[previous] / paths[node] * (1 + dependency[node])
                )
            if node != source:
                result[node] += dependency[node]
    n = len(nodes)
    scale = 1.0 / ((n - 1) * (n - 2)) if n > 2 else 0.0
    return {node: value * scale for node, value in result.items()}


def compute_metrics(network: Network) -> None:
    out, nodes = _adjacency(network)
    incoming: dict[NodeKey, dict[NodeKey, float]] = {key: {} for key in nodes}
    for source, targets in out.items():
        for target, weight in targets.items():
            incoming[target][source] = weight
    ranks = pagerank(out, nodes)
    between = betweenness(out, nodes)
    # Weakly connected components, numbered by size (1 = largest).
    undirected: dict[NodeKey, set[NodeKey]] = {key: set() for key in nodes}
    for source, targets in out.items():
        for target in targets:
            undirected[source].add(target)
            undirected[target].add(source)
    seen: set[NodeKey] = set()
    components: list[list[NodeKey]] = []
    for node in nodes:
        if node in seen:
            continue
        members, todo = [], [node]
        seen.add(node)
        while todo:
            current = todo.pop()
            members.append(current)
            for neighbour in undirected[current] - seen:
                seen.add(neighbour)
                todo.append(neighbour)
        components.append(members)
    components.sort(key=lambda c: (-len(c), min(c)))
    component_of = {member: i + 1 for i, c in enumerate(components) for member in c}
    for key, item in network.nodes.items():
        item.metrics = {
            "in_degree": float(len(incoming[key])),
            "out_degree": float(len(out[key])),
            "in_strength": float(sum(incoming[key].values())),
            "out_strength": float(sum(out[key].values())),
            "pagerank": ranks[key],
            "betweenness": between[key],
            "component": float(component_of[key]),
        }


# Export -----------------------------------------------------------------------

NODE_COLUMNS = (
    "id",
    "label",
    "kind",
    "collected",
    "channel_id",
    "username",
    "messages",
    "subscribers",
    "in_degree",
    "out_degree",
    "in_strength",
    "out_strength",
    "pagerank",
    "betweenness",
    "component",
)
EDGE_COLUMNS = ("source", "target", "type", "weight", "first_utc", "last_utc")


def node_rows(network: Network) -> list[dict[str, Any]]:
    rows = []
    for node in sorted(network.nodes.values(), key=lambda n: -n.metrics["pagerank"]):
        rows.append(
            {
                "id": node.key,
                "label": node.label,
                "kind": node.kind,
                "collected": node.collected,
                "channel_id": node.channel_id,
                "username": node.username,
                "messages": node.messages,
                "subscribers": node.subscribers,
                **{
                    k: (
                        int(v)
                        if k in ("in_degree", "out_degree", "component")
                        else round(v, 8)
                    )
                    for k, v in node.metrics.items()
                },
            }
        )
    return rows


def edge_rows(network: Network) -> list[dict[str, Any]]:
    return [{c: getattr(edge, c) for c in EDGE_COLUMNS} for edge in network.edges]


def _csv(path: Path, columns: Iterable[str], rows: Iterable[dict[str, Any]]) -> None:
    columns = list(columns)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if row.get(c) is None else row[c] for c in columns])


_GEXF_NODE_ATTRS = (
    ("kind", "string"),
    ("collected", "boolean"),
    ("username", "string"),
    ("messages", "integer"),
    ("subscribers", "integer"),
    ("in_degree", "integer"),
    ("out_degree", "integer"),
    ("in_strength", "double"),
    ("out_strength", "double"),
    ("pagerank", "double"),
    ("betweenness", "double"),
    ("component", "integer"),
)
_GEXF_EDGE_ATTRS = (("type", "string"), ("first_utc", "string"), ("last_utc", "string"))


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def to_gexf(network: Network) -> str:
    """GEXF 1.2 for Gephi (directed; node and edge attributes).

    1.2 rather than 1.3: Gephi reads both, but older networkx releases (the
    newest for Python 3.10) only read 1.1/1.2.
    """
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gexf xmlns="http://www.gexf.net/1.2draft" version="1.2">',
        f"  <meta><creator>F-R-O-G {escape(frog.__version__)}</creator></meta>",
        '  <graph defaultedgetype="directed" mode="static">',
        '    <attributes class="node">',
        *[
            f'      <attribute id="{i}" title="{n}" type="{t}"/>'
            for i, (n, t) in enumerate(_GEXF_NODE_ATTRS)
        ],
        "    </attributes>",
        '    <attributes class="edge">',
        *[
            f'      <attribute id="e{i}" title="{n}" type="{t}"/>'
            for i, (n, t) in enumerate(_GEXF_EDGE_ATTRS)
        ],
        "    </attributes>",
        "    <nodes>",
    ]
    for row in node_rows(network):
        values = "".join(
            f'<attvalue for="{i}" value={quoteattr(_value(row[n]))}/>'
            for i, (n, _t) in enumerate(_GEXF_NODE_ATTRS)
            if row[n] is not None
        )
        lines.append(
            f"      <node id={quoteattr(row['id'])} label={quoteattr(str(row['label']))}>"
            f"<attvalues>{values}</attvalues></node>"
        )
    lines.append("    </nodes>")
    lines.append("    <edges>")
    for index, edge in enumerate(network.edges):
        values = "".join(
            f'<attvalue for="e{i}" value={quoteattr(_value(getattr(edge, n)))}/>'
            for i, (n, _t) in enumerate(_GEXF_EDGE_ATTRS)
            if getattr(edge, n) is not None
        )
        lines.append(
            f'      <edge id="{index}" source={quoteattr(edge.source)} '
            f'target={quoteattr(edge.target)} weight="{edge.weight}">'
            f"<attvalues>{values}</attvalues></edge>"
        )
    lines += ["    </edges>", "  </graph>", "</gexf>", ""]
    return "\n".join(lines)


def to_graphml(network: Network) -> str:
    """GraphML (igraph, networkx, Gephi, yEd)."""
    types = {
        "string": "string",
        "boolean": "boolean",
        "integer": "long",
        "double": "double",
    }
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">',
        '  <key id="label" for="node" attr.name="label" attr.type="string"/>',
        *[
            f'  <key id="{n}" for="node" attr.name="{n}" attr.type="{types[t]}"/>'
            for n, t in _GEXF_NODE_ATTRS
        ],
        '  <key id="weight" for="edge" attr.name="weight" attr.type="long"/>',
        *[
            f'  <key id="{n}" for="edge" attr.name="{n}" attr.type="{types[t]}"/>'
            for n, t in _GEXF_EDGE_ATTRS
        ],
        '  <graph id="frog" edgedefault="directed">',
    ]
    for row in node_rows(network):
        data = f'<data key="label">{escape(str(row["label"]))}</data>' + "".join(
            f'<data key="{n}">{escape(_value(row[n]))}</data>'
            for n, _t in _GEXF_NODE_ATTRS
            if row[n] is not None
        )
        lines.append(f"    <node id={quoteattr(row['id'])}>{data}</node>")
    for edge in network.edges:
        data = f'<data key="weight">{edge.weight}</data>' + "".join(
            f'<data key="{n}">{escape(_value(getattr(edge, n)))}</data>'
            for n, _t in _GEXF_EDGE_ATTRS
            if getattr(edge, n) is not None
        )
        lines.append(
            f"    <edge source={quoteattr(edge.source)} target={quoteattr(edge.target)}>{data}</edge>"
        )
    lines += ["  </graph>", "</graphml>", ""]
    return "\n".join(lines)


README = """# F-R-O-G channel network

Created {created} (UTC) with F-R-O-G {version}.

* `nodes.csv`, `edges.csv` – tables for R (igraph), Python (networkx), Excel
* `network.gexf` – open in Gephi (directed, with all attributes)
* `network.graphml` – igraph, networkx, yEd, Gephi
* `manifest.json` – options and summary

## Definitions

Nodes are Telegram channels and groups (no individual users). Edges point
**from the chat that refers to another chat to the chat referred to**:

* `forward`: a message in *source* is a forward of a post of *target*;
* `link`: a message in *source* contains a t.me link to *target*;
* `mention`: a message in *source* mentions @*target*.

`weight` = number of messages; `first_utc` / `last_utc` = dates of the first
and last such message. Usernames that could not be matched to a chat appear
as nodes `@name` with `kind = unresolved`; usernames known to be users were
dropped. `collected = false` marks chats FROG has not collected: only their
incoming edges are known. In-degree, in-strength and PageRank measure
attention received from the collected chats; betweenness is computed on
the directed, unweighted graph; `component` numbers weakly connected
components by size.

Options: {options}

Summary: {summary}

In R:

```r
library(igraph)
nodes <- read.csv("nodes.csv"); edges <- read.csv("edges.csv")
g <- graph_from_data_frame(edges, directed = TRUE, vertices = nodes)
```
"""


def export_network(
    network: Network,
    output_root: str | Path,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> Path:
    root = Path(output_root)
    if not root.is_dir():
        raise FileNotFoundError(f"output directory {root} does not exist")
    created = clock()
    folder = root / f"frog_network_{created:%Y%m%dT%H%M%SZ}"
    counter = 2
    while folder.exists():
        folder = root / f"frog_network_{created:%Y%m%dT%H%M%SZ}_{counter}"
        counter += 1
    folder.mkdir()
    _csv(folder / "nodes.csv", NODE_COLUMNS, node_rows(network))
    _csv(folder / "edges.csv", EDGE_COLUMNS, edge_rows(network))
    (folder / "network.gexf").write_text(to_gexf(network), encoding="utf-8")
    (folder / "network.graphml").write_text(to_graphml(network), encoding="utf-8")
    summary = network.summary()
    manifest = {
        "format": "frog-network/1",
        "created_at": to_utc_iso(created),
        "tool_version": frog.__version__,
        "direction": "source refers to target (forward of / link to / mention of)",
        "options": network.options.as_dict(),
        "summary": summary,
    }
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (folder / "README.md").write_text(
        README.format(
            created=to_utc_iso(created),
            version=frog.__version__,
            options=json.dumps(network.options.as_dict()),
            summary=json.dumps(summary),
        ),
        encoding="utf-8",
    )
    return folder
