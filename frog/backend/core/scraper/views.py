import datetime
from . import scraper_route

from dataclasses import asdict

from frog.background import (
    MIN_INTERVAL_MINUTES,
    BackgroundJob,
    BackgroundJobError,
    append_log,
    delete_job,
    load_job,
    read_log,
    save_job,
)
from frog.scheduler import default_scheduler
from frog.scheduler.windows import SchedulerError
from flask import make_response, render_template, request, jsonify
from frog.backend.core.globals import client_handler, scrape_handler
from frog.backend.core.interface_classes.Credentials import (
    query_all_credentials,
    query_all_phone_numbers,
)
from frog.backend.core.interface_classes.ClientHandler import (
    start_client,
    disconnect_client,
)
from frog.backend.core.interface_classes.Channel import query_meta_data
from frog.backend.core.db import sqlite_db
from frog.storage.runs import add_seeds
from frog.backend.core.scraper_util.mapper_util import map_ref_to_id
from .util import start_scrape_job
from .monitor import MonitorScheduler
from frog.collection.collector import CollectionConfig
from frog.collection.media import MEDIA_CATEGORIES
from frog.storage.privacy import MEDIA_EXPLANATION

monitor_scheduler = MonitorScheduler(
    lambda refs: start_scrape_job(scrape_handler, client_handler, refs, "monitor"),
    scrape_handler,
)


@scraper_route.route("/")
def start_scraper(scrape_handler=scrape_handler):
    return render_template(
        "scraper.html",
        active_scrapers=scrape_handler.any_active_scraper(),
        media_sections=MEDIA_EXPLANATION,
        media_categories=sorted(MEDIA_CATEGORIES),
    )


MEASUREMENT_KEYS = (
    "recheck_hours",
    "full_recheck",
    "collect_profiles",
    "media_download",
    "media_categories",
    "media_max_mb",
    "collect_channel_stats",
    "collect_comments",
    "comments_max_posts",
    "comments_max_per_thread",
    "recheck_comments",
)


def measurement_settings(cfg: dict) -> dict:
    return {key: cfg[key] for key in MEASUREMENT_KEYS}


@scraper_route.route("/measurement-config", methods=["GET", "PUT"])
def scraper_route_measurement_config():
    """Re-check schedule, profiles and media options (Baustein 1b)."""
    if request.method == "GET":
        return jsonify(measurement_settings(scrape_handler.cfg()))
    if scrape_handler.any_active_scraper():
        return make_response(
            {"message": "Scraper is active. Only possible when no scraper is running."},
            409,
        )
    body = request.json or {}
    current = measurement_settings(scrape_handler.cfg())
    updated = {key: body.get(key, current[key]) for key in MEASUREMENT_KEYS}
    try:
        updated["recheck_hours"] = sorted({float(h) for h in updated["recheck_hours"]})
        updated["full_recheck"] = bool(updated["full_recheck"])
        updated["collect_profiles"] = bool(updated["collect_profiles"])
        updated["media_download"] = bool(updated["media_download"])
        updated["media_categories"] = sorted(
            {str(c) for c in updated["media_categories"]}
        )
        updated["media_max_mb"] = float(updated["media_max_mb"])
        for key in ("collect_channel_stats", "collect_comments", "recheck_comments"):
            updated[key] = bool(updated[key])
        for key in ("comments_max_posts", "comments_max_per_thread"):
            if float(updated[key]) != int(float(updated[key])):
                raise ValueError(f"{key} must be a whole number")
            updated[key] = int(float(updated[key]))
        CollectionConfig(  # validates all values
            comments_max_posts=updated["comments_max_posts"],
            comments_max_per_thread=updated["comments_max_per_thread"],
            recheck_hours=tuple(updated["recheck_hours"]),
            media_download=updated["media_download"],
            media_categories=tuple(updated["media_categories"]),
            media_max_mb=updated["media_max_mb"],
            media_dir="validation-only",
        )
    except (TypeError, ValueError) as e:
        return make_response({"message": f"Invalid settings: {e}"}, 400)
    for key, value in updated.items():
        scrape_handler.set_cfg(key, value)
    return jsonify(measurement_settings(scrape_handler.cfg()))


@scraper_route.route("/monitor", methods=["GET", "POST", "DELETE"])
def scraper_route_monitor():
    """Repeat the scraper job for a list of channels every N minutes."""
    if request.method == "GET":
        return jsonify(monitor_scheduler.status())
    if request.method == "DELETE":
        return jsonify(monitor_scheduler.stop())
    body = request.json or {}
    refs = body.get("refs")
    interval = body.get("interval_minutes")
    if not isinstance(refs, list) or not isinstance(interval, (int, float)):
        return make_response(
            {"message": "A list of references and an interval are necessary."}, 400
        )
    status, result = monitor_scheduler.start([str(r) for r in refs], float(interval))
    return make_response(jsonify(result), status)


# Background monitoring (Windows Task Scheduler) -----------------------------

# Replaced in tests by a scheduler with a fake command runner.
scheduler_factory = default_scheduler

BACKGROUND_UNSUPPORTED = (
    "Background monitoring with the Task Scheduler is available on Windows. "
    "On macOS or Linux, run 'python -m frog background-run' from cron or "
    "launchd after saving a background job here, or use 'python -m frog monitor'."
)


def _background_runs(limit: int = 10) -> list:
    rows = sqlite_db.connection().execute(
        "SELECT r.run_id, r.started_at, r.finished_at, r.status, "
        "COALESCE(SUM(c.new_messages), 0) AS new_messages, "
        "COALESCE(SUM(c.comments_new), 0) AS new_comments, "
        "COUNT(c.id) AS channels "
        "FROM scrape_runs AS r LEFT JOIN scrape_run_channels AS c USING (run_id) "
        "WHERE json_extract(r.config_json, '$.mode') = 'background' "
        "GROUP BY r.run_id ORDER BY r.started_at DESC LIMIT ?",
        (limit,),
    )
    return [dict(row) for row in rows]


def _background_status() -> dict:
    scheduler = scheduler_factory()
    job = load_job()
    task = asdict(scheduler.info()) if scheduler is not None else None
    return {
        "supported": scheduler is not None,
        "message": None if scheduler is not None else BACKGROUND_UNSUPPORTED,
        "job": (
            None
            if job is None
            else {
                "refs": list(job.refs),
                "interval_minutes": job.interval_minutes,
                "until": job.until.isoformat() if job.until else None,
                "wake_to_run": job.wake_to_run,
                "created_at": job.created_at,
            }
        ),
        "task": task,
        "runs": _background_runs(),
        "log": read_log(lines=20),
        "min_interval_minutes": MIN_INTERVAL_MINUTES,
    }


@scraper_route.route("/background", methods=["GET", "POST", "DELETE"])
def scraper_route_background():
    """Monitoring while FROG is closed: save the job and register the task."""
    if request.method == "GET":
        return jsonify(_background_status())
    scheduler = scheduler_factory()
    if request.method == "DELETE":
        try:
            if scheduler is not None:
                scheduler.delete()
        except SchedulerError as e:
            return make_response({"message": f"Windows: {e}"}, 500)
        delete_job()
        append_log("[stopped] background monitoring switched off in FROG")
        return jsonify(_background_status())
    body = request.json or {}
    refs = body.get("refs")
    if not isinstance(refs, list) or not refs:
        return make_response({"message": "Add at least one channel."}, 400)
    try:
        until = body.get("until")
        job = BackgroundJob(
            refs=tuple(dict.fromkeys(str(r).strip() for r in refs if str(r).strip())),
            interval_minutes=int(body.get("interval_minutes", 60)),
            until=datetime.date.fromisoformat(until) if until else None,
            wake_to_run=bool(body.get("wake_to_run", False)),
            settings=measurement_settings(scrape_handler.cfg()),
            created_at=datetime.datetime.now(datetime.timezone.utc).isoformat(
                timespec="seconds"
            ),
        )
        if job.until is not None and job.until < datetime.date.today():
            raise BackgroundJobError("the end date is in the past")
    except (BackgroundJobError, TypeError, ValueError) as e:
        return make_response({"message": f"Invalid settings: {e}"}, 400)
    save_job(job)
    if scheduler is None:
        return make_response(
            {**_background_status(), "message": BACKGROUND_UNSUPPORTED}, 201
        )
    try:
        scheduler.create(
            interval_minutes=job.interval_minutes,
            until=job.until,
            wake_to_run=job.wake_to_run,
            description=f"F-R-O-G: collect {len(job.refs)} channel(s) every "
            f"{job.interval_minutes} minutes while FROG is closed.",
        )
    except SchedulerError as e:
        delete_job()
        return make_response({"message": f"Windows did not create the task: {e}"}, 500)
    append_log(
        f"[scheduled] {len(job.refs)} channel(s) every {job.interval_minutes} min"
        + (f" until {job.until}" if job.until else "")
    )
    return make_response(jsonify(_background_status()), 201)


@scraper_route.route("/background/run-now", methods=["POST"])
def scraper_route_background_run_now():
    """Start the background task once now (to test it)."""
    scheduler = scheduler_factory()
    if scheduler is None or load_job() is None:
        return make_response({"message": "No background monitoring set up."}, 404)
    try:
        scheduler.run_now()
    except SchedulerError as e:
        return make_response({"message": f"Windows: {e}"}, 500)
    return jsonify(
        {"message": "Started. The result appears in the list below in a minute."}
    )


@scraper_route.route("/progress")
def scraper_route_progress(scrape_handler=scrape_handler):
    """Live counters of the current or most recent scraper job."""
    return jsonify(
        {
            "active": scrape_handler.any_active_scraper(),
            "job": scrape_handler.progress.snapshot(),
            "errors": scrape_handler.errors_on_scrape(),
        }
    )


@scraper_route.route("/active-scrapers")
def scraper_route_active_scrapers(scrape_handler=scrape_handler):
    phone_numbers = query_all_phone_numbers()
    active = list()
    for phone in phone_numbers:
        if scrape_handler.active_scraper(phone):
            active.append(
                {
                    "phone": phone,
                    "cur_id": scrape_handler.cur_id(phone),
                    "last_scraped": scrape_handler.last_scraped(phone),
                }
            )
    if len(active) == 0:
        return make_response(
            {
                "message": "No active scrapers.",
                "errors": scrape_handler.errors_on_scrape(),
            },
            404,
        )
    return jsonify(
        {"active_scrapers": active, "errors": scrape_handler.errors_on_scrape()}
    )


@scraper_route.route("/single-channel-setup")
async def one_channel_setup_with_ref():
    channel_ref = request.args.get("channel_ref")
    if channel_ref == None:
        return make_response({"message": "No channel reference given."}, 400)
    credential = None
    all_credentials = query_all_credentials()
    for cred in all_credentials:
        if not client_handler.active_client(cred.phone()) and client_handler.authorized(
            cred.phone()
        ):
            credential = cred
    if credential == None:
        return make_response({"message": "No client available."}, 409)
    client = await start_client(credential.as_dict(), client_handler)
    if client == None:
        return make_response({"message": "Client is busy"}, 409)
    channel_id = await map_ref_to_id(client, channel_ref)
    await disconnect_client(credential.as_dict(), client, client_handler)
    if channel_id == -1:
        return make_response({"message": "Channel does not exist"}, 404)
    meta = query_meta_data(channel_id).as_dict()
    meta["channel_id"] = channel_id
    return jsonify(meta)


@scraper_route.route("/scrape-channels", methods=["GET", "PUT", "POST", "DELETE"])
async def scrape_channels():
    if request.method == "GET":
        if scrape_handler.scraper_queue().empty():
            return make_response({"message": "No scraping jobs scheduled."}, 404)
        return make_response({"jobs": scrape_handler.scraper_queue().qsize()}, 200)
    if request.method == "DELETE":
        scrape_handler.reset_queue()
        return make_response({"message": "Scheduled jobs reset."}, 200)
    refs = request.json.get("refs")
    if refs == None or type(refs) != list:
        return make_response({"message": "List of references is neccessary."}, 400)
    if request.method == "PUT":
        if (
            scrape_handler.user_queue_reset()
            or scrape_handler.scraper_queue().qsize == 0
            or scrape_handler.any_inactive_scraper()
        ):
            return make_response({"message": "Too few jobs remaining."}, 404)
        scrape_handler.add_to_queue(refs)
        scrape_handler.progress.add_channels(len(refs))
        run_id = scrape_handler.run_id()
        if run_id is not None:
            add_seeds(sqlite_db, run_id, [str(ref) for ref in refs])
        return make_response({"jobs": scrape_handler.scraper_queue().qsize()}, 201)
    if request.method == "POST":
        status, body = start_scrape_job(scrape_handler, client_handler, refs, "manual")
        return make_response(jsonify(body), status)


@scraper_route.route("/abort-scraper", methods=["DELETE"])
async def abort_scraper():
    phone = request.json.get("phone")
    phone_numbers = query_all_phone_numbers()
    if phone == None or phone not in phone_numbers:
        return make_response({"message": "No or invalid phone number."}, 400)
    if not scrape_handler.active_scraper(phone):
        return make_response({"message": "No active scraper for phone number."}, 404)
    scrape_handler.set_abort_scraper(phone)
    return make_response({"message": "Aborted scraper"})


@scraper_route.route("/config", methods=["GET", "PUT", "DELETE"])
def scraper_route_config(scrape_handler=scrape_handler):
    if request.method == "GET":
        cfg = scrape_handler.cfg()
        return jsonify(
            {
                "start_date": cfg["start_date"],
                "end_date": cfg["offset_date"],
                "max_msgs": cfg["total_count_limit"],
                "force_full": cfg["force_full"],
            }
        )
    if scrape_handler.any_active_scraper():
        return make_response(
            {"message": "Scraper is active. Only possible when no scraper is running."},
            409,
        )
    if request.method == "DELETE":
        scrape_handler.reset_cfg()
        cfg = scrape_handler.cfg()
        return jsonify(
            {
                "start_date": cfg["start_date"],
                "end_date": cfg["offset_date"],
                "max_msgs": cfg["total_count_limit"],
                "force_full": cfg["force_full"],
            }
        )
    start_date = request.json.get("start_date")
    if len(start_date) != 0:
        try:
            start_date = datetime.date.fromisoformat(start_date)
            if start_date > datetime.date.today():
                return make_response(
                    {"message": "Start date cannot be in the future."}, 400
                )
        except ValueError:
            return make_response(
                {"message": "Start date given in invalid format."}, 400
            )
    else:
        start_date = None
    end_date = request.json.get("end_date")
    if len(end_date) != 0:
        try:
            end_date = datetime.date.fromisoformat(end_date)
            if end_date > datetime.date.today():
                return make_response(
                    {"message": "End date cannot be in the future."}, 400
                )
        except ValueError:
            return make_response({"message": "End date given in invalid format."}, 400)
    else:
        end_date = None
    if start_date != None and end_date != None:
        if start_date >= end_date:
            return make_response({"message": "End date must be after start date."}, 400)
    max_msgs = request.json.get("max_msgs")
    if type(max_msgs) != int or max_msgs < 0 or max_msgs % 100 != 0:
        return make_response(
            {"message": "Max messages must be a positive integer divisible by 100."},
            400,
        )
    force_full = request.json.get("force_full")
    if type(force_full) != bool:
        return make_response(
            {"message": "Force full must be a boolean."},
            400,
        )
    if force_full:
        start_date = None
        end_date = None
        max_msgs = 0
    scrape_handler.set_cfg("start_date", start_date)
    scrape_handler.set_cfg("total_count_limit", max_msgs)
    scrape_handler.set_cfg("offset_date", end_date)
    scrape_handler.set_cfg("force_full", force_full)
    cfg = scrape_handler.cfg()
    return jsonify(
        {
            "start_date": cfg["start_date"],
            "end_date": cfg["offset_date"],
            "max_msgs": cfg["total_count_limit"],
            "force_full": cfg["force_full"],
        }
    )
