"""Snowball sampling: find new channels and groups through the collected ones.

Telegram has no search API for research, so samples of channels are usually
grown from seeds by following forwards and links ("snowball sampling").
FROG proposes candidates from the channel network (:mod:`frog.analysis.
networks`): chats that the collected chats refer to but that are not
collected yet. The selection rule is explicit and saved with every wave:

* a candidate must be referred to by at least ``min_referring_chats``
  different collected chats and by at least ``min_messages`` messages,
* counting only the chosen edge types (forwards, links, mentions) and the
  chosen period of the referring messages,
* candidates are ranked by number of referring chats, then messages, then
  the date of the latest reference; at most ``max_candidates`` are proposed,
* chats rejected in an earlier wave are not proposed again (unless asked).

The researcher accepts or rejects each candidate. A *wave* stores the rules,
all candidates with their figures and the decisions, so the sample can be
reported (``snowball_methods``) and reproduced.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any

import frog
from frog.analysis.networks import (
    EDGE_TYPES,
    NetworkError,
    NetworkOptions,
    build_network,
)
from frog.collection.timeutil import to_utc_iso, utc_now
from frog.storage.database import Database


class SnowballError(ValueError):
    """Invalid snowball rules or decisions."""


@dataclass(frozen=True)
class SnowballRules:
    min_referring_chats: int = 2
    min_messages: int = 1
    max_candidates: int = 50
    edge_types: tuple[str, ...] = ("forward", "link")
    date_from: date | None = None
    date_to: date | None = None
    include_unresolved: bool = False
    include_rejected: bool = False

    def __post_init__(self) -> None:
        if self.min_referring_chats < 1 or self.min_messages < 1:
            raise SnowballError("thresholds must be at least 1")
        if not 1 <= self.max_candidates <= 1000:
            raise SnowballError("max_candidates must be between 1 and 1000")
        try:
            self.network_options()
        except NetworkError as exc:
            raise SnowballError(str(exc)) from exc

    def network_options(self) -> NetworkOptions:
        return NetworkOptions(
            edge_types=self.edge_types,
            date_from=self.date_from,
            date_to=self.date_to,
            include_unresolved=self.include_unresolved,
        )

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["edge_types"] = list(self.edge_types)
        data["date_from"] = self.date_from.isoformat() if self.date_from else None
        data["date_to"] = self.date_to.isoformat() if self.date_to else None
        return data

    def describe(self) -> str:
        types = ", ".join(
            {"forward": "forwards", "link": "links", "mention": "mentions"}[t]
            for t in self.edge_types
        )
        period = ""
        if self.date_from or self.date_to:
            period = (
                f" in messages from {self.date_from or 'the beginning'} to "
                f"{self.date_to or 'the end of collection'}"
            )
        return (
            f"referred to ({types}) by at least {self.min_referring_chats} different "
            f"collected chat(s) and at least {self.min_messages} message(s){period}; "
            f"ranked by referring chats, messages and recency; at most "
            f"{self.max_candidates} candidates"
            + ("; unknown @usernames included" if self.include_unresolved else "")
            + ("; earlier rejections proposed again" if self.include_rejected else "")
        )


@dataclass
class Candidate:
    node: str
    channel_id: int | None
    username: str | None
    title: str | None
    referring_chats: int
    messages: int
    forward_messages: int
    link_messages: int
    mention_messages: int
    first_utc: str | None
    last_utc: str | None
    meets_rules: bool
    reference: str | None  # what the scraper is given (@name or ID)
    previous_decision: str | None = None  # in an earlier wave
    inaccessible: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _previous_decisions(db: Database) -> dict[str, tuple[int, str]]:
    rows = db.connection().execute(
        "SELECT node, wave_id, decision FROM snowball_candidates ORDER BY wave_id"
    )
    return {str(r["node"]): (int(r["wave_id"]), str(r["decision"])) for r in rows}


def propose(db: Database, rules: SnowballRules | None = None) -> list[Candidate]:
    """Candidates for the next wave (nothing is saved)."""
    rules = rules or SnowballRules()
    network = build_network(db, rules.network_options())
    previous = _previous_decisions(db)
    inaccessible = {
        str(r[0])
        for r in db.connection().execute(
            "SELECT channel_id FROM channels WHERE accessible = 0"
        )
    }
    per_type: dict[str, dict[str, int]] = {}
    for edge in network.edges:
        counts = per_type.setdefault(edge.target, {t: 0 for t in EDGE_TYPES})
        counts[edge.type] += edge.weight
    first: dict[str, str] = {}
    last: dict[str, str] = {}
    for edge in network.edges:
        if edge.first_utc and (
            edge.target not in first or edge.first_utc < first[edge.target]
        ):
            first[edge.target] = edge.first_utc
        if edge.last_utc and (
            edge.target not in last or edge.last_utc > last[edge.target]
        ):
            last[edge.target] = edge.last_utc

    candidates: list[Candidate] = []
    for key, node in network.nodes.items():
        if node.collected:
            continue
        decision = previous.get(key)
        if decision and decision[1] == "accepted":
            continue  # accepted earlier; collected soon or not accessible
        if decision and decision[1] == "rejected" and not rules.include_rejected:
            continue
        referring = int(node.metrics["in_degree"])
        messages = int(node.metrics["in_strength"])
        counts = per_type.get(key, {t: 0 for t in EDGE_TYPES})
        # Usernames resolve reliably; a bare ID only if Telegram already sent
        # the chat to this account (e.g. with a forward).
        reference = f"@{node.username}" if node.username else key
        candidates.append(
            Candidate(
                node=key,
                channel_id=node.channel_id,
                username=node.username,
                title=None if node.label in (key, f"@{node.username}") else node.label,
                referring_chats=referring,
                messages=messages,
                forward_messages=counts["forward"],
                link_messages=counts["link"],
                mention_messages=counts["mention"],
                first_utc=first.get(key),
                last_utc=last.get(key),
                meets_rules=referring >= rules.min_referring_chats
                and messages >= rules.min_messages,
                reference=reference,
                previous_decision=decision[1] if decision else None,
                inaccessible=key in inaccessible,
            )
        )
    candidates = [c for c in candidates if c.meets_rules]
    # Most referring chats first, then most messages, then most recent reference.
    candidates.sort(key=lambda c: c.last_utc or "", reverse=True)
    candidates.sort(key=lambda c: (-c.referring_chats, -c.messages))
    return candidates[: rules.max_candidates]


@dataclass(frozen=True)
class Wave:
    wave_id: int
    created_at: str
    rules: dict[str, Any]
    collected_chats: int
    candidates: int
    accepted: int
    note: str | None
    references: list[str]


def save_wave(
    db: Database,
    rules: SnowballRules,
    candidates: Iterable[Candidate],
    accepted: Iterable[str],
    *,
    note: str | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> Wave:
    """Store a wave: all proposed candidates and which ones were accepted."""
    candidates = list(candidates)
    accepted_nodes = set(accepted)
    unknown = accepted_nodes - {c.node for c in candidates}
    if unknown:
        raise SnowballError(f"accepted chats were not proposed: {sorted(unknown)}")
    if not candidates:
        raise SnowballError("no candidates to decide on")
    created = to_utc_iso(clock())
    conn = db.connection()
    collected = int(
        conn.execute("SELECT COUNT(DISTINCT channel_id) FROM messages").fetchone()[0]
    )
    with db.transaction() as tx:
        cursor = tx.execute(
            "INSERT INTO snowball_waves (created_at, rules_json, collected_chats, "
            "candidates, accepted, tool_version, note) VALUES (?,?,?,?,?,?,?)",
            (
                created,
                json.dumps(rules.as_dict(), sort_keys=True),
                collected,
                len(candidates),
                len(accepted_nodes),
                frog.__version__,
                note,
            ),
        )
        wave_id = int(cursor.lastrowid or 0)
        for c in candidates:
            tx.execute(
                "INSERT INTO snowball_candidates (wave_id, node, channel_id, username, "
                "title, referring_chats, messages, forward_messages, link_messages, "
                "mention_messages, first_utc, last_utc, meets_rules, decision, reference) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    wave_id,
                    c.node,
                    c.channel_id,
                    c.username,
                    c.title,
                    c.referring_chats,
                    c.messages,
                    c.forward_messages,
                    c.link_messages,
                    c.mention_messages,
                    c.first_utc,
                    c.last_utc,
                    int(c.meets_rules),
                    "accepted" if c.node in accepted_nodes else "rejected",
                    c.reference,
                ),
            )
    references = [
        c.reference for c in candidates if c.node in accepted_nodes and c.reference
    ]
    return Wave(
        wave_id,
        created,
        rules.as_dict(),
        collected,
        len(candidates),
        len(accepted_nodes),
        note,
        references,
    )


def waves(db: Database) -> list[Wave]:
    out: list[Wave] = []
    for row in db.connection().execute("SELECT * FROM snowball_waves ORDER BY wave_id"):
        refs = [
            str(r[0])
            for r in db.connection().execute(
                "SELECT reference FROM snowball_candidates WHERE wave_id = ? "
                "AND decision = 'accepted' AND reference IS NOT NULL ORDER BY node",
                (row["wave_id"],),
            )
        ]
        out.append(
            Wave(
                int(row["wave_id"]),
                str(row["created_at"]),
                json.loads(row["rules_json"]),
                int(row["collected_chats"]),
                int(row["candidates"]),
                int(row["accepted"]),
                row["note"],
                refs,
            )
        )
    return out


def snowball_methods(db: Database) -> str:
    """Methods paragraph describing all waves (Markdown)."""
    items = waves(db)
    if not items:
        return ""
    lines = [
        "### Snowball sampling",
        "",
        f"The sample was extended in {len(items)} snowball wave(s). In each wave, "
        "F-R-O-G proposed channels and groups that the collected chats referred to "
        "but that had not been collected; the research team accepted or rejected "
        "each candidate.",
        "",
    ]
    for wave in items:
        rules = SnowballRules(
            min_referring_chats=wave.rules["min_referring_chats"],
            min_messages=wave.rules["min_messages"],
            max_candidates=wave.rules["max_candidates"],
            edge_types=tuple(wave.rules["edge_types"]),
            date_from=(
                date.fromisoformat(wave.rules["date_from"])
                if wave.rules["date_from"]
                else None
            ),
            date_to=(
                date.fromisoformat(wave.rules["date_to"])
                if wave.rules["date_to"]
                else None
            ),
            include_unresolved=wave.rules["include_unresolved"],
            include_rejected=wave.rules["include_rejected"],
        )
        lines.append(
            f"* Wave {wave.wave_id} ({wave.created_at[:10]}): {wave.collected_chats} "
            f"collected chat(s) at the time; rule: {rules.describe()}. "
            f"{wave.candidates} candidate(s) proposed, {wave.accepted} accepted"
            + (f" (note: {wave.note})" if wave.note else "")
            + "."
        )
    lines += [
        "",
        "All candidates, their figures and the decisions are stored in the tables "
        "`snowball_waves` and `snowball_candidates`.",
    ]
    return "\n".join(lines)
