"""Data management page: storage overview, DMP report, retention, erasure."""

import traceback
from pathlib import Path

from flask import jsonify, make_response, render_template, request

from frog.backend.core.db import (
    PSEUDONYMIZATION_KEY_PATH,
    SQLITE_PATH,
    project_pseudonymizer,
    sqlite_db,
)
from frog.backend.core.globals import scrape_handler
from frog.backend.core.interface_classes.ErrorLog import write_error_log
from frog.backend.core.paths import media_dir, output_dir
from frog.storage.dmp import (
    StoragePaths,
    data_management_report,
    report_facts,
    write_report,
)
from frog.storage.retention import (
    ACTIONS,
    RetentionAction,
    RetentionError,
    management_log,
    resolve_user,
    run_retention,
)

from . import data_management_route

# The user must type this word to apply an action (previews need nothing).
CONFIRMATION_WORD = "DELETE"


def storage_paths() -> StoragePaths:
    return StoragePaths(
        database=Path(SQLITE_PATH),
        media_dir=Path(media_dir),
        pseudonymization_key=Path(PSEUDONYMIZATION_KEY_PATH),
    )


@data_management_route.route("/")
def data_management_root():
    return render_template(
        "data-management.html",
        active_scrapers=scrape_handler.any_active_scraper(),
        confirmation_word=CONFIRMATION_WORD,
    )


@data_management_route.route("/overview")
def data_management_overview():
    facts = report_facts(sqlite_db, storage_paths())
    facts.pop("latest_config", None)
    return jsonify({"facts": facts, "log": management_log(sqlite_db)})


@data_management_route.route("/report", methods=["GET", "POST"])
def data_management_report_route():
    """GET: report as text (preview). POST: write it to the output folder."""
    if request.method == "GET":
        return jsonify({"markdown": data_management_report(sqlite_db, storage_paths())})
    try:
        path = write_report(sqlite_db, storage_paths(), output_dir)
    except FileNotFoundError:
        return make_response({"message": "Output directory does not exist."}, 409)
    return make_response({"path": str(path)}, 201)


def _action_from(body: dict) -> RetentionAction:
    kind = body.get("action")
    days = body.get("older_than_days", 0)
    if isinstance(days, bool) or not isinstance(days, int):
        raise RetentionError("older_than_days must be a whole number")
    user_id = None
    if kind == "erase_user":
        reference = str(body.get("user") or "").strip()
        if not reference:
            raise RetentionError("enter a user ID or @username")
        user_id = resolve_user(sqlite_db, reference)
        if user_id is None:
            raise RetentionError(f"no stored user matches {reference!r}")
    note = body.get("note")
    return RetentionAction(
        kind=str(kind),
        older_than_days=days,
        user_id=user_id,
        note=str(note)[:500] if note else None,
    )


@data_management_route.route("/retention", methods=["POST"])
def data_management_retention():
    """Preview (default) or apply one retention action."""
    body = request.json or {}
    apply = body.get("apply") is True
    try:
        action = _action_from(body)
    except RetentionError as e:
        return make_response({"message": str(e)}, 400)
    if apply:
        if body.get("confirmation") != CONFIRMATION_WORD:
            return make_response(
                {"message": f"Type {CONFIRMATION_WORD} to confirm."}, 400
            )
        if scrape_handler.any_active_scraper():
            return make_response(
                {"message": "Not possible while a scraper is running."}, 409
            )
    try:
        result = run_retention(
            sqlite_db,
            action,
            apply=apply,
            media_dir=media_dir,
            pseudonymizer=project_pseudonymizer,
        )
    except Exception:
        write_error_log("RetentionError", traceback.format_exc())
        return make_response({"message": "Internal server error."}, 500)
    return jsonify(result.as_dict())


@data_management_route.route("/actions")
def data_management_actions():
    return jsonify({"actions": list(ACTIONS)})
