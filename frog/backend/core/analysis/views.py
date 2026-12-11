"""Analysis pages (Baustein 3): channel networks."""

import datetime

from flask import jsonify, make_response, render_template, request

from frog.analysis.networks import (
    EDGE_TYPES,
    NetworkError,
    NetworkOptions,
    build_network,
    export_network,
    node_rows,
)
from frog.backend.core.db import sqlite_db
from frog.backend.core.globals import scrape_handler
from frog.backend.core.paths import output_dir

from . import analysis_route

# The graph view shows the most central chats only; exports contain all.
MAX_GRAPH_NODES = 150


def _flag(name: str, default: bool) -> bool:
    value = request.values.get(name)
    if value is None:
        return default
    return value.lower() in ("1", "true", "yes", "on")


def _options() -> NetworkOptions:
    def day(name: str):
        value = request.values.get(name)
        return datetime.date.fromisoformat(value) if value else None

    types = request.values.get("types")
    return NetworkOptions(
        edge_types=tuple(t for t in (types or ",".join(EDGE_TYPES)).split(",") if t),
        date_from=day("from"),
        date_to=day("to"),
        collected_only=_flag("collected_only", False),
        include_unresolved=_flag("include_unresolved", True),
        min_weight=int(request.values.get("min_weight", 1)),
        self_loops=_flag("self_loops", False),
    )


@analysis_route.route("/networks")
def analysis_networks_page():
    return render_template(
        "networks.html", active_scrapers=scrape_handler.any_active_scraper()
    )


@analysis_route.route("/network")
def analysis_network():
    try:
        network = build_network(sqlite_db, _options())
    except (NetworkError, ValueError) as e:
        return make_response({"message": f"Invalid options: {e}"}, 400)
    rows = node_rows(network)  # sorted by PageRank
    shown = {row["id"] for row in rows[:MAX_GRAPH_NODES]}
    return jsonify(
        {
            "summary": network.summary(),
            "nodes": rows,
            "graph": {
                "nodes": [row for row in rows if row["id"] in shown],
                "edges": [
                    {
                        "source": e.source,
                        "target": e.target,
                        "type": e.type,
                        "weight": e.weight,
                    }
                    for e in network.edges
                    if e.source in shown and e.target in shown
                ],
                "truncated": len(rows) > MAX_GRAPH_NODES,
            },
        }
    )


@analysis_route.route("/network/export", methods=["POST"])
def analysis_network_export():
    try:
        network = build_network(sqlite_db, _options())
    except (NetworkError, ValueError) as e:
        return make_response({"message": f"Invalid options: {e}"}, 400)
    try:
        folder = export_network(network, output_dir)
    except FileNotFoundError:
        return make_response({"message": "Output directory does not exist."}, 409)
    return make_response({"path": str(folder), "summary": network.summary()}, 201)
