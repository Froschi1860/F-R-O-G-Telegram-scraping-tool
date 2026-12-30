"""Telegram login: phone code, two-step verification password, resend, cancel.

The steps are handled by ``frog.auth.login.LoginManager`` (one session per
phone number). Every step answers with the current state as JSON::

    {"phone": "+49…", "state": "code_needed" | "password_needed" |
     "authorized" | "failed", "code_via": "...", "password_hint": "...",
     "error": "wrong_code" | ..., "message": "...", "wait_seconds": 120}
"""

from flask import jsonify, make_response, render_template, request

from frog.auth.login import AUTHORIZED, CODE_NEEDED, FAILED, LoginStatus
from frog.backend.core.globals import client_handler, login_manager
from frog.backend.core.interface_classes.Credentials import (
    query_all_phone_numbers,
    query_credentials,
    update_credentials_flood_wait,
)

from . import authorize_client_route


def _phone(value) -> str | None:
    """Phone numbers arrive URL-decoded ('+' may have become ' ')."""
    if value is None:
        return None
    phone = str(value).replace(" ", "+").strip()
    return phone if phone in query_all_phone_numbers() else None


def _record_flood_wait(status: LoginStatus) -> None:
    # Failed logins are recorded by the login manager; waits during the code
    # step are recorded here so the scraper also pauses this account.
    if status.wait_seconds and status.state != FAILED:
        cred = query_credentials(status.phone)
        if cred is not None:
            cred.add_flood_wait(status.wait_seconds)
            update_credentials_flood_wait(cred)


def _answer(status: LoginStatus, http_status: int = 200):
    _record_flood_wait(status)
    return make_response(jsonify(status.as_dict()), http_status)


@authorize_client_route.route("/", methods=["GET"])
def authorize_client_route_root():
    """Start the login of one account (used by the Credentials page).

    200: authorized; 401: a code was sent (open the verification page);
    500: the login could not start (message explains why).
    """
    phone = _phone(request.args.get("phone"))
    if phone is None:
        return make_response({"message": "Unknown or missing phone number."}, 400)
    if client_handler.authorized(phone):
        return make_response({"message": "User is authorized", "state": AUTHORIZED}, 200)
    status = login_manager.start(phone)
    if status.state == AUTHORIZED:
        return _answer(status, 200)
    if status.state == CODE_NEEDED:
        return _answer(status, 401)
    body = status.as_dict()
    body["invalid_phone"] = status.error == "invalid_phone"
    body["invalid_api_id"] = status.error == "invalid_api"
    return make_response(jsonify(body), 500)


@authorize_client_route.route("/state")
def authorize_client_route_state():
    phone = _phone(request.args.get("phone"))
    if phone is None:
        return make_response({"message": "Unknown or missing phone number."}, 400)
    if client_handler.authorized(phone):
        return jsonify({"phone": phone, "state": AUTHORIZED})
    status = login_manager.status(phone)
    if status is None:
        return jsonify({"phone": phone, "state": "idle"})
    return _answer(status)


@authorize_client_route.route("/code", methods=["POST"])
def authorize_client_route_code():
    body = request.json or {}
    phone = _phone(body.get("phone"))
    if phone is None:
        return make_response({"message": "Unknown or missing phone number."}, 400)
    # Keep the code as text: Telegram codes may start with 0 ("04712").
    return _answer(login_manager.submit_code(phone, str(body.get("code", ""))))


@authorize_client_route.route("/password", methods=["POST"])
def authorize_client_route_password():
    body = request.json or {}
    phone = _phone(body.get("phone"))
    if phone is None:
        return make_response({"message": "Unknown or missing phone number."}, 400)
    return _answer(login_manager.submit_password(phone, str(body.get("password", ""))))


@authorize_client_route.route("/resend", methods=["POST"])
def authorize_client_route_resend():
    phone = _phone((request.json or {}).get("phone"))
    if phone is None:
        return make_response({"message": "Unknown or missing phone number."}, 400)
    return _answer(login_manager.resend(phone))


@authorize_client_route.route("/cancel", methods=["POST"])
def authorize_client_route_cancel():
    phone = _phone((request.json or {}).get("phone"))
    if phone is None:
        return make_response({"message": "Unknown or missing phone number."}, 400)
    login_manager.cancel(phone)
    return jsonify({"phone": phone, "state": "cancelled"})


@authorize_client_route.route("/verify-session")
def authorize_client_route_verify_session():
    phone = request.args.get("phone", "").replace(" ", "+")
    return render_template("verify-session.html", phone=phone)
