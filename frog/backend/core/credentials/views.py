import webview

from . import credentials_route
from flask import jsonify, make_response, render_template, request
from frog.backend.core.globals import client_handler, scrape_handler
from frog.backend.core.interface_classes.Credentials import (
    save_credentials,
    query_all_credentials,
    delete_credentials,
    update_credentials,
    query_credentials,
    Credentials,
)
from frog.backend.core.scraper_util.auth_util import check_auth_for_credentials
from frog.backend.core.interface_classes.Credentials import (
    api_hash_location,
    secret_store,
)
from frog.backend.core.interface_classes.ClientHandler import (
    log_out_and_remove_session,
)
from frog.backend.core.globals import login_manager
from frog.auth.secrets import describe, mask


@credentials_route.route("/view")
def credentials_route_all_credentials(scrape_hander=scrape_handler):
    return render_template(
        "credentials.html", active_scrapers=scrape_handler.any_active_scraper()
    )


@credentials_route.route("/", methods=["GET", "DELETE", "POST"])
async def credentials_route_root(
    client_handler=client_handler, scrape_handler=scrape_handler
):
    if request.method == "GET":
        all_credentials = query_all_credentials()
        await check_auth_for_credentials(all_credentials, client_handler)
        if len(all_credentials) == 0:
            return make_response({"message": "No credentials found."}, 404)
        out = []
        for cred in all_credentials:
            data = cred.as_dict()
            # The list never shows the full API hash (edit page only).
            data["api_hash"] = mask(data["api_hash"])
            data["api_hash_store"] = api_hash_location(cred.phone())
            out.append(data)
        return jsonify({"credentials": out, "secret_store": describe(secret_store)})
    phone = request.json.get("phone")
    if phone == None:
        return make_response({"message": "No phone number given"}, 400)
    if request.method == "DELETE":
        existing = query_credentials(phone)
        if existing is not None:
            login_manager.cancel(phone)
            await log_out_and_remove_session(existing.as_dict())
        if not delete_credentials(phone):
            return ({"message": "Phone number not found"}, 404)
        client_handler.remove_phone_number(phone)
        scrape_handler.remove_phone_number(phone)
        return jsonify({"message": "Deleted credentials", "phone": phone})
    username = request.json.get("username")
    api_id = request.json.get("api_id")
    api_hash = request.json.get("api_hash")
    if username == None or api_id == None or api_hash == None:
        return make_response(
            {"message": "Request is lacking neccesssary information."}, 400
        )
    credentials = Credentials()
    credentials.set_credentials(
        username=username,
        phone=phone,
        api_id=api_id,
        api_hash=api_hash,
    )
    if not save_credentials(credentials):
        return make_response({"message": "Credentials with phone number exist."}, 409)
    client_handler.add_phone_number(phone)
    scrape_handler.add_phone_number(phone)
    body = jsonify(credentials.as_dict())
    return make_response(body, 201)


@credentials_route.route("/edit", methods=["GET", "PUT"])
def credentials_route_edit(scrape_handler=scrape_handler):
    if request.method == "GET":
        phone = request.args.get("phone")
        if not phone:
            return make_response({"message": "No phone number given."}, 400)
        credentials = query_credentials(phone)
        if credentials is None:
            return make_response(
                {"message": "No credentials for this phone number."}, 404
            )
        return render_template(
            "edit-credentials.html",
            credentials=credentials.as_dict(),
            active_scrapers=scrape_handler.any_active_scraper(),
        )
    phone = request.json.get("phone")
    username = request.json.get("username")
    api_id = request.json.get("api_id")
    api_hash = request.json.get("api_hash")
    if phone == None or username == None or api_id == None or api_hash == None:
        return make_response({"message": "Request lacks neccesssary information."}, 400)
    if not update_credentials(phone, username, api_id, api_hash):
        return make_response(
            {"message": "Phone number not found or invalid number format."}, 404
        )
    return jsonify(
        {"phone": phone, "username": username, "api_id": api_id, "api_hash": api_hash}
    )
