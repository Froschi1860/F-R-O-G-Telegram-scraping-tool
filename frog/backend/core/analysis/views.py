"""Analysis pages (Baustein 3): networks, snowball, diffusion, exploration."""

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
from frog.analysis.snowball import (
    SnowballError,
    SnowballRules,
    propose,
    save_wave,
    snowball_methods,
    waves,
)
from frog.analysis.diffusion import (
    DiffusionError,
    DiffusionOptions,
    adopter_stats,
    build_cascades,
    cascade_detail,
    chat_titles,
    export_diffusion,
)
from frog.analysis.explore import (
    ExploreError,
    ExploreOptions,
    chat_list,
    export_overview,
    overview,
)
from frog.background import BackgroundJob, load_job, save_job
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


# Snowball sampling -------------------------------------------------------------


def _rules(values) -> SnowballRules:
    def day(name: str):
        value = values.get(name)
        return datetime.date.fromisoformat(value) if value else None

    def flag(name: str) -> bool:
        value = values.get(name)
        return value is True or str(value).lower() in ("1", "true", "yes", "on")

    types = values.get("types") or "forward,link"
    if isinstance(types, list):
        types = ",".join(types)
    return SnowballRules(
        min_referring_chats=int(values.get("min_chats", 2)),
        min_messages=int(values.get("min_messages", 1)),
        max_candidates=int(values.get("max_candidates", 50)),
        edge_types=tuple(t for t in str(types).split(",") if t),
        date_from=day("from"),
        date_to=day("to"),
        include_unresolved=flag("include_unresolved"),
        include_rejected=flag("include_rejected"),
    )


@analysis_route.route("/snowball/propose")
def analysis_snowball_propose():
    try:
        rules = _rules(request.args)
    except (SnowballError, ValueError) as e:
        return make_response({"message": f"Invalid rules: {e}"}, 400)
    candidates = propose(sqlite_db, rules)
    return jsonify(
        {
            "rule": rules.describe(),
            "rules": rules.as_dict(),
            "candidates": [c.as_dict() for c in candidates],
        }
    )


@analysis_route.route("/snowball/waves", methods=["GET", "POST"])
def analysis_snowball_waves():
    if request.method == "GET":
        return jsonify(
            {
                "waves": [w.__dict__ for w in waves(sqlite_db)],
                "methods": snowball_methods(sqlite_db),
            }
        )
    body = request.json or {}
    try:
        rules = _rules(body)
        accepted = [str(node) for node in body.get("accepted", [])]
        # The wave is stored with exactly the candidates the rules give now.
        wave = save_wave(
            sqlite_db,
            rules,
            propose(sqlite_db, rules),
            accepted,
            note=(str(body.get("note")).strip() or None) if body.get("note") else None,
        )
    except (SnowballError, ValueError) as e:
        return make_response({"message": str(e)}, 400)
    return make_response(jsonify(wave.__dict__), 201)


@analysis_route.route("/snowball/add-to-background", methods=["POST"])
def analysis_snowball_add_to_background():
    """Add accepted chats to the saved background monitoring job."""
    refs = [str(r) for r in (request.json or {}).get("refs", []) if str(r).strip()]
    job = load_job()
    if job is None:
        return make_response({"message": "No background monitoring set up."}, 404)
    if not refs:
        return make_response({"message": "No channels given."}, 400)
    merged = tuple(dict.fromkeys([*job.refs, *refs]))
    save_job(
        BackgroundJob(
            refs=merged,
            interval_minutes=job.interval_minutes,
            until=job.until,
            wake_to_run=job.wake_to_run,
            settings=job.settings,
            created_at=job.created_at,
        )
    )
    return jsonify({"refs": list(merged), "added": len(merged) - len(job.refs)})


# Diffusion ---------------------------------------------------------------------


def _diffusion_options() -> DiffusionOptions:
    def day(name: str):
        value = request.values.get(name)
        return datetime.date.fromisoformat(value) if value else None

    sources = [int(v) for v in request.values.getlist("source") if v.strip()]
    return DiffusionOptions(
        date_from=day("from"),
        date_to=day("to"),
        min_size=int(request.values.get("min_size", 2)),
        source_channel_ids=tuple(sources),
        include_self=_flag("include_self", False),
    )


@analysis_route.route("/diffusion")
def analysis_diffusion_page():
    return render_template(
        "diffusion.html", active_scrapers=scrape_handler.any_active_scraper()
    )


@analysis_route.route("/cascades")
def analysis_cascades():
    try:
        diffusion = build_cascades(sqlite_db, _diffusion_options())
    except (DiffusionError, ValueError) as e:
        return make_response({"message": f"Invalid options: {e}"}, 400)
    titles = chat_titles(sqlite_db)
    cascades = []
    for cascade in diffusion.cascades[:200]:
        row = cascade.summary()
        row["source_title"] = titles.get(cascade.source_channel_id)
        row["first_spreader_title"] = titles.get(row["first_spreader"])
        cascades.append(row)
    adopters = [
        {**row, "title": titles.get(row["channel_id"])}
        for row in adopter_stats(diffusion)[:100]
    ]
    return jsonify(
        {"summary": diffusion.summary(), "cascades": cascades, "adopters": adopters}
    )


@analysis_route.route("/cascade")
def analysis_cascade():
    try:
        diffusion = build_cascades(sqlite_db, _diffusion_options())
    except (DiffusionError, ValueError) as e:
        return make_response({"message": f"Invalid options: {e}"}, 400)
    detail = cascade_detail(diffusion, request.values.get("key", ""))
    if detail is None:
        return make_response({"message": "Cascade not found."}, 404)
    titles = chat_titles(sqlite_db)
    for copy in detail["copies"]:
        copy["title"] = titles.get(copy["channel_id"])
    detail["source_title"] = titles.get(detail["source_channel_id"])
    return jsonify(detail)


@analysis_route.route("/cascades/export", methods=["POST"])
def analysis_cascades_export():
    try:
        diffusion = build_cascades(sqlite_db, _diffusion_options())
    except (DiffusionError, ValueError) as e:
        return make_response({"message": f"Invalid options: {e}"}, 400)
    try:
        folder = export_diffusion(sqlite_db, diffusion, output_dir)
    except FileNotFoundError:
        return make_response({"message": "Output directory does not exist."}, 409)
    return make_response({"path": str(folder), "summary": diffusion.summary()}, 201)


# Exploration -------------------------------------------------------------------


def _explore_options() -> ExploreOptions:
    def day(name: str):
        value = request.values.get(name)
        return datetime.date.fromisoformat(value) if value else None

    chats = [int(v) for v in request.values.getlist("chat") if v.strip()]
    return ExploreOptions(
        channel_ids=tuple(chats),
        date_from=day("from"),
        date_to=day("to"),
        bucket=request.values.get("bucket", "day"),
        top=int(request.values.get("top", 20)),
        include_comments=_flag("include_comments", False),
    )


@analysis_route.route("/explore")
def analysis_explore_page():
    return render_template(
        "explore.html", active_scrapers=scrape_handler.any_active_scraper()
    )


@analysis_route.route("/explore/chats")
def analysis_explore_chats():
    return jsonify({"chats": chat_list(sqlite_db)})


@analysis_route.route("/explore/overview")
def analysis_explore_overview():
    try:
        options = _explore_options()
    except (ExploreError, ValueError) as e:
        return make_response({"message": f"Invalid options: {e}"}, 400)
    return jsonify(overview(sqlite_db, options))


@analysis_route.route("/explore/export", methods=["POST"])
def analysis_explore_export():
    try:
        options = _explore_options()
    except (ExploreError, ValueError) as e:
        return make_response({"message": f"Invalid options: {e}"}, 400)
    try:
        folder = export_overview(sqlite_db, options, output_dir)
    except FileNotFoundError:
        return make_response({"message": "Output directory does not exist."}, 409)
    return make_response({"path": str(folder)}, 201)
