from flask import jsonify, make_response, render_template, request

from frog.backend.core.interface_classes.Channel import (
    query_meta_data,
    query_msgs_as_list,
    delete_msgs,
    delete_channel,
)
from frog.backend.core.interface_classes.ErrorLog import write_error_log
from frog.backend.core.interface_classes.NameIdMap import (
    query_name_id_mapping,
    delete_mappings_by_id,
)
from frog.backend.core.interface_classes.NameIdMap import (
    query_all_mappings_sorted_by_ref,
)
from frog.backend.core.io_util.export import (
    write_msgs_to_csv,
    write_msgs_to_json,
    write_meta_to_json,
    write_name_id_maps_csv,
)
from frog.backend.core.paths import output_dir
from frog.backend.core.globals import scrape_handler
from frog.backend.core.db import PSEUDONYMIZATION_KEY_PATH, sqlite_db
from frog.storage import parquet_export
from frog.storage.browse import (
    BrowseQueryError,
    BrowseRequest,
    browse_messages,
    channel_overview,
    message_detail,
)
from frog.storage.dataset_export import ExportOptionsError, export_dataset
from datetime import date
from frog.storage.privacy import (
    DELETION_EXPLANATION,
    EXPLANATION,
    ExportPrivacy,
    ExportPrivacyError,
)
from . import data_view_route
from .util import evaluate_string_as_bool
import traceback


def export_privacy_from(pseudonymize, key_mode) -> ExportPrivacy:
    """Build the pseudonymisation settings of one export action."""
    if pseudonymize not in (None, True, False):
        raise ExportPrivacyError("pseudonymize must be a boolean")
    return ExportPrivacy.from_options(
        pseudonymize=bool(pseudonymize),
        key_mode=key_mode,
        project_key_path=PSEUDONYMIZATION_KEY_PATH,
    )


def privacy_info(privacy: ExportPrivacy) -> dict:
    return {"pseudonymized": privacy.enabled, "key_mode": privacy.key_mode}


@data_view_route.route("/")
def data_view_route_root(scrape_handler=scrape_handler):
    return render_template(
        "data-view.html",
        active_scrapers=scrape_handler.any_active_scraper(),
        privacy_sections=EXPLANATION,
        deletion_sections=DELETION_EXPLANATION,
        parquet_available=parquet_export.available(),
    )


def _date_arg(name: str):
    value = request.args.get(name)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise BrowseQueryError(f"{name} must be a date (YYYY-MM-DD)")


@data_view_route.route("/browse")
def data_view_route_browse():
    """One page of messages: channel, full-text search, dates, state, sort."""
    try:
        channel_ids = [
            int(value)
            for value in request.args.getlist("channel_id")
            if value.strip() != ""
        ]
        page = browse_messages(
            sqlite_db,
            BrowseRequest(
                channel_ids=channel_ids,
                search=(request.args.get("q") or "").strip() or None,
                date_from=_date_arg("from"),
                date_to=_date_arg("to"),
                state=request.args.get("state", "all"),
                sort=request.args.get("sort", "date_desc"),
                page=request.args.get("page", 1, type=int),
                page_size=request.args.get("page_size", 50, type=int),
            ),
        )
    except (BrowseQueryError, ValueError) as e:
        return make_response({"message": f"Invalid query: {e}"}, 400)
    return jsonify(page.as_dict())


@data_view_route.route("/message")
def data_view_route_message():
    channel_id = request.args.get("channel_id", type=int)
    message_id = request.args.get("message_id", type=int)
    if channel_id is None or message_id is None:
        return make_response({"message": "channel_id and message_id needed."}, 400)
    detail = message_detail(sqlite_db, channel_id, message_id)
    if detail is None:
        return make_response({"message": "Message not found."}, 404)
    return jsonify(detail)


@data_view_route.route("/channels-overview")
def data_view_route_channels_overview():
    return jsonify({"channels": channel_overview(sqlite_db)})


@data_view_route.route("/all-channels-refs")
def data_view_route_all_channel_refs():
    mappings = query_all_mappings_sorted_by_ref()
    return jsonify(mappings)


@data_view_route.route("/meta-by-id")
def data_view_route_meta_by_id():
    channel_id = request.args.get("channel_id", type=int)
    if channel_id == None or channel_id < 1:
        return make_response({"message": "ID must be a positive integer."}, 400)
    meta = query_meta_data(channel_id)
    if meta == None:
        return make_response({"message": "Channel not found."}, 404)
    meta_dict = meta.as_dict()
    meta_dict["channel_id"] = channel_id
    return jsonify(meta_dict)


@data_view_route.route("/meta-by-ref")
def data_view_route_meta_by_ref():
    channel_ref = request.args.get("channel_ref")
    if channel_ref == None:
        return make_response({"message": "No channel reference provided."}, 400)
    name_id_map = query_name_id_mapping(channel_ref)
    if name_id_map == None:
        return make_response({"message": "Channel not found."}, 404)
    meta = query_meta_data(name_id_map.channel_id())
    if meta == None:
        return make_response({"message": "Channel not found."}, 404)
    meta_dict = meta.as_dict()
    meta_dict["channel_id"] = name_id_map.channel_id()
    return jsonify(meta_dict)


@data_view_route.route("/msgs-by-id")
def data_view_route_msgs_by_id():
    channel_id = request.args.get("channel_id", type=int)
    if channel_id == None or channel_id < 1:
        return make_response({"message": "ID must be a positive integer."}, 400)
    msgs = query_msgs_as_list(channel_id)
    if msgs == None:
        return make_response({"message": "Channel not found."}, 404)
    return jsonify({"msgs": msgs})


@data_view_route.route("/export-msgs")
def data_view_route_export_msgs():
    channel_id = request.args.get("channel_id", type=int)
    if channel_id == None or channel_id < 1:
        return make_response({"message": "ID must be a positive integer."}, 400)
    filetype = request.args.get("filetype")
    if filetype == None or not (filetype == "csv" or filetype == "json"):
        return make_response({"message": "Filetype must be csv or json."}, 400)
    overwrite = request.args.get(
        "overwrite", default=False, type=evaluate_string_as_bool
    )
    try:
        privacy = export_privacy_from(
            request.args.get(
                "pseudonymize", default=False, type=evaluate_string_as_bool
            ),
            request.args.get("key_mode"),
        )
    except ExportPrivacyError as e:
        return make_response({"message": str(e)}, 400)
    try:
        path = output_dir
        if filetype == "csv":
            path = write_msgs_to_csv(output_dir, channel_id, overwrite, privacy)
        if filetype == "json":
            path = write_msgs_to_json(output_dir, channel_id, overwrite, privacy)
        if path == None:
            res = jsonify({"path": path})
            res.status_code = 300
            return res
        return jsonify({"path": path, **privacy_info(privacy)})
    except FileNotFoundError:
        write_error_log("DirectoryNotFound", "Output directory does not exist.")
        return make_response({"message": "Output directory does not exist."}, 409)
    except ValueError:
        write_error_log(
            "ChannelNotFound",
            f"No metadata and messages found for channel ID {channel_id}",
        )
        return make_response({"message": "Channel not found."}, 404)
    except Exception:
        write_error_log("Unkown", traceback.format_exc())
        return make_response({"message": "Internal server error."}, 500)


@data_view_route.route("/export-multiple", methods=["POST"])
def data_view_route_export_multiple():
    body = request.json
    channel_ids = body.get("channel_ids")
    filetype = body.get("filetype")
    include_meta = body.get("include_meta")
    if channel_ids == None or type(channel_ids) != list:
        return make_response({"message": "No list of channel IDs provided."}, 400)
    if filetype != "csv" and filetype != "json":
        return make_response({"message": "Invalid filetype."}, 400)
    try:
        # One export action = one key (relevant for one-time keys).
        privacy = export_privacy_from(body.get("pseudonymize"), body.get("key_mode"))
    except ExportPrivacyError as e:
        return make_response({"message": str(e)}, 400)
    written = []
    path = ""
    not_found = 0
    for channel_id in channel_ids:
        try:
            if filetype == "csv":
                path = write_msgs_to_csv(output_dir, channel_id, True, privacy)
            if filetype == "json":
                path = write_msgs_to_json(output_dir, channel_id, True, privacy)
            if include_meta:
                path = write_meta_to_json(output_dir, channel_id, True, privacy)
            written.append(channel_id)
        except FileNotFoundError:
            write_error_log("DirectoryNotFound", "Output directory does not exist.")
            return make_response({"message": "Output directory does not exist."}, 409)
        except ValueError:
            write_error_log(
                "ChannelNotFound",
                f"No metadata and messages found for channel ID {channel_id}",
            )
            not_found += 1
            continue
        except Exception:
            write_error_log("Unkown", traceback.format_exc())
            body = jsonify({"written": written, "path": path, "not_found": not_found})
            return make_response(body, 500)
    if len(written) == 0:
        return make_response({"messsage": "No channels exported."}, 200)
    body = jsonify(
        {
            "written": written,
            "path": path,
            "not_found": not_found,
            **privacy_info(privacy),
        }
    )
    return make_response(body, 201)


@data_view_route.route("/export-meta")
def data_view_route_export_meta():
    channel_id = request.args.get("channel_id", type=int)
    if channel_id == None or channel_id < 1:
        return make_response({"message": "ID must be a positive integer."}, 400)
    overwrite = request.args.get(
        "overwrite", default=False, type=evaluate_string_as_bool
    )
    try:
        privacy = export_privacy_from(
            request.args.get(
                "pseudonymize", default=False, type=evaluate_string_as_bool
            ),
            request.args.get("key_mode"),
        )
    except ExportPrivacyError as e:
        return make_response({"message": str(e)}, 400)
    try:
        path = write_meta_to_json(output_dir, channel_id, overwrite, privacy)
        if path == None:
            res = jsonify({"path": path})
            res.status_code = 300
            return res
        return jsonify({"path": path, **privacy_info(privacy)})
    except FileNotFoundError:
        write_error_log("DirectoryNotFound", "Output directory does not exist.")
        return make_response({"message": "Output directory does not exist."}, 409)
    except ValueError:
        write_error_log(
            "ChannelNotFound",
            f"No metadata and messages found for channel ID {channel_id}",
        )
        return make_response({"message": "Channel not found."}, 404)
    except Exception:
        write_error_log("Unkown", traceback.format_exc())
        return make_response({"message": "Internal server error."}, 500)


@data_view_route.route("/delete-channel", methods=["DELETE"])
def data_view_route_delete_channel():
    channel_id = request.json.get("channel_id", None)
    if channel_id == None or channel_id < 0:
        return make_response({"message": "Channel ID must be a positive integer."}, 400)
    include_meta = request.json.get("include_meta", None)
    if include_meta == None or type(include_meta) != bool:
        return make_response({"message": "Include meta must be a boolean."}, 400)
    res = {"msgs": False, "meta": False}
    if not delete_msgs(channel_id):
        return make_response({"message": "Channel not found."}, 404)
    res["msgs"] = True
    if include_meta:
        res["meta"] = delete_channel(channel_id)
    body = jsonify(res)
    return make_response(body, 200)


@data_view_route.route("/export-mappings", methods=["POST"])
def data_view_route_export_mappings():
    try:
        path = write_name_id_maps_csv(output_dir)
        if path == None:
            return make_response({"message": "No name-ID-maps found."}, 404)
        return make_response({"output_path": path}, 201)
    except FileNotFoundError:
        write_error_log("DirectoryNotFound", "Output directory does not exist.")
        return make_response({"message": "Output directory does not exist."}, 409)
    except Exception:
        write_error_log("Unkown", traceback.format_exc())
        return make_response({"message": "Internal server error."}, 500)


@data_view_route.route("/delete-name-id-maps", methods=["DELETE"])
def data_view_route_delete_name_id_maps():
    channel_id = request.json.get("channel_id", None)
    if channel_id == None or type(channel_id) != int or channel_id < 0:
        return make_response({"message": "Channel ID must be a positive integer."}, 400)
    if delete_mappings_by_id(channel_id):
        return make_response(
            {"message": f"Successfully deleted mappings for ID {channel_id}"}, 200
        )
    return make_response({"message": f"No mappings found for ID {channel_id}"}, 404)


@data_view_route.route("/export-dataset", methods=["POST"])
def data_view_route_export_dataset():
    """Export all research tables (CSV + manifest + README) into a new folder."""
    body = request.json or {}
    try:
        privacy = export_privacy_from(body.get("pseudonymize"), body.get("key_mode"))
    except ExportPrivacyError as e:
        return make_response({"message": str(e)}, 400)
    include_reconstructions = body.get("include_reconstructions", False)
    redact_deleted = body.get("redact_deleted", False)
    parquet = body.get("parquet", False)
    if not all(
        isinstance(value, bool)
        for value in (include_reconstructions, redact_deleted, parquet)
    ):
        return make_response({"message": "Export options must be booleans."}, 400)
    try:
        report = export_dataset(
            sqlite_db,
            output_dir,
            privacy,
            include_reconstructions=include_reconstructions,
            redact_deleted=redact_deleted,
            parquet=parquet,
        )
    except ExportOptionsError as e:
        return make_response({"message": str(e)}, 400)
    except FileNotFoundError:
        write_error_log("DirectoryNotFound", "Output directory does not exist.")
        return make_response({"message": "Output directory does not exist."}, 409)
    except Exception:
        write_error_log("Unkown", traceback.format_exc())
        return make_response({"message": "Internal server error."}, 500)
    return make_response(
        {
            "path": str(report.path),
            "rows": report.row_counts,
            **privacy_info(privacy),
        },
        201,
    )
