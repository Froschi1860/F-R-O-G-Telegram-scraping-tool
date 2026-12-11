"""Telegram login as an explicit, per-account state machine.

FROG v1.0 used ``client.start()`` with a code callback running in a thread
and global events shared by all accounts. That design had three problems:
accounts with two-step verification hung (Telethon asked for the password
on a console that the GUI does not have), a stale attempt could report
"wrong code" while another attempt had already succeeded, and the reason for
a failure (expired code, flood wait, invalid API ID) was not shown.

Here every phone number has its own :class:`LoginSession`:

    start()            -> authorized | code_needed | failed
    submit_code(code)  -> authorized | password_needed | code_needed (+error) | failed
    submit_password()  -> authorized | password_needed (+error) | failed
    resend()           -> code_needed (new code, possibly another channel)
    cancel()

All Telethon calls of all sessions run on one background event loop
(:class:`LoginManager`), so the synchronous web routes can wait for results.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass, replace
from typing import Any, Protocol, TypeVar

from telethon import errors
from telethon.tl import functions, types

# States
AUTHORIZED = "authorized"
CODE_NEEDED = "code_needed"
PASSWORD_NEEDED = "password_needed"
FAILED = "failed"
CANCELLED = "cancelled"

SESSION_IDLE_SECONDS = 15 * 60
CALL_TIMEOUT_SECONDS = 90

# Where Telegram sent the code (SentCodeType*), in words for the GUI.
CODE_CHANNELS = {
    "SentCodeTypeApp": "in the Telegram app on another device (chat 'Telegram')",
    "SentCodeTypeSms": "by SMS",
    "SentCodeTypeSmsWord": "by SMS (a word)",
    "SentCodeTypeSmsPhrase": "by SMS (a phrase)",
    "SentCodeTypeFirebaseSms": "by SMS",
    "SentCodeTypeFragmentSms": "via Fragment (anonymous number)",
    "SentCodeTypeCall": "by phone call",
    "SentCodeTypeFlashCall": "as a missed call (the number is the code)",
    "SentCodeTypeMissedCall": "as a missed call (last digits of the calling number)",
    "SentCodeTypeEmailCode": "by e-mail",
    "SentCodeTypeSetUpEmailRequired": "after setting up a login e-mail in the Telegram app",
}

ERROR_MESSAGES = {
    "wrong_code": "The code is not correct. Please check it and try again.",
    "code_expired": "The code has expired. Request a new code.",
    "wrong_password": "The two-step verification password is not correct.",
    "invalid_phone": "Telegram does not accept this phone number. Use the "
    "international format, e.g. +49151… (no leading 0, no 0049).",
    "no_account": "There is no Telegram account for this phone number.",
    "banned": "Telegram has banned this phone number.",
    "invalid_api": "API ID or API hash is invalid. Check them on my.telegram.org.",
    "flood_wait": "Telegram asks to wait before the next login attempt.",
    "timeout": "Telegram did not answer in time. Check the internet connection.",
    "no_session": "No login in progress for this phone number. Start again.",
    "unknown": "Login failed. Details are in the error log.",
}


@dataclass(frozen=True)
class LoginStatus:
    phone: str
    state: str
    code_via: str | None = None
    next_via: str | None = None
    code_timeout: int | None = None
    password_hint: str | None = None
    error: str | None = None
    message: str | None = None
    wait_seconds: int | None = None
    account_name: str | None = None
    detail: str | None = None  # exception text for the error log, not for the GUI

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("detail")
        return data


class LoginClient(Protocol):
    """The subset of ``telethon.TelegramClient`` used for logging in."""

    async def connect(self) -> None: ...

    async def disconnect(self) -> Any: ...

    async def is_user_authorized(self) -> bool: ...

    async def send_code_request(self, phone: str) -> Any: ...

    async def sign_in(self, *args: Any, **kwargs: Any) -> Any: ...

    async def get_me(self) -> Any: ...

    async def __call__(self, request: Any) -> Any: ...


def _kind(value: Any) -> str | None:
    return None if value is None else type(value).__name__


def _name(user: Any) -> str | None:
    if user is None:
        return None
    parts = [getattr(user, "first_name", None), getattr(user, "last_name", None)]
    name = " ".join(part for part in parts if part)
    username = getattr(user, "username", None)
    return name or (f"@{username}" if username else None)


class LoginSession:
    def __init__(self, phone: str, client: LoginClient) -> None:
        self.phone = phone
        self.client = client
        self.status = LoginStatus(phone, CODE_NEEDED)
        self.touched = time.monotonic()
        self._connected = False

    def _set(self, state: str, **changes: Any) -> LoginStatus:
        error = changes.get("error")
        if error and "message" not in changes:
            changes["message"] = ERROR_MESSAGES.get(error, ERROR_MESSAGES["unknown"])
        keep = {
            key: getattr(self.status, key)
            for key in ("code_via", "next_via", "code_timeout", "password_hint")
        }
        defaults = {
            "error": None,
            "message": None,
            "wait_seconds": None,
            "detail": None,
        }
        self.status = replace(
            LoginStatus(self.phone, state), **{**keep, **defaults, **changes}
        )
        self.touched = time.monotonic()
        return self.status

    async def _connect(self) -> None:
        if not self._connected:
            await self.client.connect()
            self._connected = True

    async def _authorized(self) -> LoginStatus:
        me = await self.client.get_me()
        await self.close()
        return self._set(AUTHORIZED, account_name=_name(me))

    def _failure(
        self, exc: BaseException, *, keep_state: str | None = None
    ) -> LoginStatus:
        """Map Telethon errors to states. ``keep_state``: stay in that state."""
        if isinstance(exc, errors.FloodWaitError):
            return self._set(
                keep_state or FAILED,
                error="flood_wait",
                wait_seconds=int(exc.seconds),
                message=f"{ERROR_MESSAGES['flood_wait']} ({_duration(int(exc.seconds))})",
            )
        mapping: list[tuple[tuple[str, ...], str]] = [
            (("PhoneNumberInvalidError", "PhoneNumberFloodError"), "invalid_phone"),
            (("PhoneNumberBannedError",), "banned"),
            (("PhoneNumberUnoccupiedError",), "no_account"),
            (("ApiIdInvalidError", "ApiIdPublishedFloodError"), "invalid_api"),
        ]
        name = type(exc).__name__
        for names, code in mapping:
            if name in names:
                return self._set(FAILED, error=code, detail=f"{name}: {exc}")
        return self._set(FAILED, error="unknown", detail=f"{name}: {exc}")

    async def start(self) -> LoginStatus:
        try:
            await self._connect()
            if await self.client.is_user_authorized():
                return await self._authorized()
            sent = await self.client.send_code_request(self.phone)
        except RuntimeError as exc:  # Telethon: "logged in right after sending"
            if await self._still_authorized():
                return await self._authorized()
            return self._set(FAILED, error="unknown", detail=str(exc))
        except errors.RPCError as exc:
            await self.close()
            return self._failure(exc)
        return self._code_sent(sent)

    async def _still_authorized(self) -> bool:
        try:
            return bool(await self.client.is_user_authorized())
        except Exception:
            return False

    def _code_sent(self, sent: Any) -> LoginStatus:
        via = _kind(getattr(sent, "type", None))
        nxt = _kind(getattr(sent, "next_type", None))
        return self._set(
            CODE_NEEDED,
            code_via=CODE_CHANNELS.get(via or "", via),
            next_via=(
                None
                if nxt is None
                else CODE_CHANNELS.get(nxt.replace("CodeType", "SentCodeType"), nxt)
            ),
            code_timeout=getattr(sent, "timeout", None),
            password_hint=None,
        )

    async def resend(self) -> LoginStatus:
        if self.status.state != CODE_NEEDED:
            return self.status
        try:
            sent = await self.client.send_code_request(self.phone)
        except errors.RPCError as exc:
            return self._failure(exc, keep_state=CODE_NEEDED)
        return self._code_sent(sent)

    async def submit_code(self, code: str) -> LoginStatus:
        code = "".join(code.split())
        if self.status.state != CODE_NEEDED:
            return self.status
        if not code.isdigit():
            return self._set(
                CODE_NEEDED,
                error="wrong_code",
                message="The code consists of digits only.",
            )
        try:
            result = await self.client.sign_in(phone=self.phone, code=code)
        except errors.SessionPasswordNeededError:
            return self._set(PASSWORD_NEEDED, password_hint=await self._hint())
        except (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError):
            return self._set(CODE_NEEDED, error="wrong_code")
        except errors.PhoneCodeExpiredError:
            return self._set(CODE_NEEDED, error="code_expired")
        except errors.FloodWaitError as exc:
            return self._failure(exc, keep_state=CODE_NEEDED)
        except errors.RPCError as exc:
            await self.close()
            return self._failure(exc)
        if isinstance(result, types.User) or getattr(result, "id", None) is not None:
            return await self._authorized()
        return self._set(FAILED, error="no_account")

    async def _hint(self) -> str | None:
        try:
            password = await self.client(functions.account.GetPasswordRequest())
        except errors.RPCError:
            return None
        hint = getattr(password, "hint", None)
        return str(hint) if hint else None

    async def submit_password(self, password: str) -> LoginStatus:
        if self.status.state != PASSWORD_NEEDED:
            return self.status
        if not password:
            return self._set(
                PASSWORD_NEEDED,
                error="wrong_password",
                message="Please enter your two-step verification password.",
            )
        try:
            await self.client.sign_in(password=password)
        except errors.PasswordHashInvalidError:
            return self._set(PASSWORD_NEEDED, error="wrong_password")
        except errors.FloodWaitError as exc:
            return self._failure(exc, keep_state=PASSWORD_NEEDED)
        except errors.RPCError as exc:
            await self.close()
            return self._failure(exc)
        return await self._authorized()

    async def close(self) -> None:
        if self._connected:
            self._connected = False
            try:
                await self.client.disconnect()
            except Exception:
                pass  # already disconnected


def _duration(seconds: int) -> str:
    if seconds >= 3600:
        return f"about {round(seconds / 3600)} h"
    if seconds >= 60:
        return f"about {round(seconds / 60)} min"
    return f"{seconds} s"


T = TypeVar("T")


class LoginManager:
    """Runs all login sessions on one background event loop.

    ``client_factory(phone)`` creates the Telethon client for an account;
    ``on_authorized(phone)`` is called after the session file was written and
    the login client disconnected (so the scraper can use the session).
    """

    def __init__(
        self,
        client_factory: Callable[[str], LoginClient],
        on_authorized: Callable[[str], None] = lambda phone: None,
        on_error: Callable[[LoginStatus], None] = lambda status: None,
        *,
        timeout: float = CALL_TIMEOUT_SECONDS,
        idle_seconds: float = SESSION_IDLE_SECONDS,
    ) -> None:
        self._factory = client_factory
        self._on_authorized = on_authorized
        self._on_error = on_error
        self._timeout = timeout
        self._idle = idle_seconds
        self._sessions: dict[str, LoginSession] = {}
        self._lock = threading.Lock()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="frog-login", daemon=True
        )
        self._thread.start()

    def _run(self, coro: Coroutine[Any, Any, T]) -> T:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(self._timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise

    def _finish(self, status: LoginStatus) -> LoginStatus:
        if status.state == AUTHORIZED:
            with self._lock:
                self._sessions.pop(status.phone, None)
            self._on_authorized(status.phone)
        elif status.state == FAILED:
            with self._lock:
                self._sessions.pop(status.phone, None)
            self._on_error(status)
        return status

    def _expire_idle(self) -> None:
        # ">=": on Windows the monotonic clock advances in ~16 ms steps, so two
        # calls can see the same time; idle_seconds=0 must still expire.
        now = time.monotonic()
        with self._lock:
            stale = [s for s in self._sessions.values() if now - s.touched >= self._idle]
            for session in stale:
                self._sessions.pop(session.phone, None)
        for session in stale:
            self._run(session.close())

    def _call(
        self,
        phone: str,
        action: Callable[[LoginSession], Coroutine[Any, Any, LoginStatus]],
    ) -> LoginStatus:
        self._expire_idle()
        with self._lock:
            session = self._sessions.get(phone)
        if session is None:
            return LoginStatus(
                phone, FAILED, error="no_session", message=ERROR_MESSAGES["no_session"]
            )
        try:
            status = self._run(action(session))
        except concurrent.futures.TimeoutError:
            status = LoginStatus(
                phone,
                session.status.state,
                error="timeout",
                message=ERROR_MESSAGES["timeout"],
            )
        return self._finish(status)

    def start(self, phone: str) -> LoginStatus:
        """Begin (or restart) the login of one account; replaces old attempts."""
        self._expire_idle()
        with self._lock:
            old = self._sessions.pop(phone, None)
        if old is not None:
            self._run(old.close())
        session = LoginSession(phone, self._factory(phone))
        with self._lock:
            self._sessions[phone] = session
        try:
            status = self._run(session.start())
        except concurrent.futures.TimeoutError:
            self._run(session.close())
            with self._lock:
                self._sessions.pop(phone, None)
            status = LoginStatus(
                phone, FAILED, error="timeout", message=ERROR_MESSAGES["timeout"]
            )
        return self._finish(status)

    def submit_code(self, phone: str, code: str) -> LoginStatus:
        return self._call(phone, lambda s: s.submit_code(code))

    def submit_password(self, phone: str, password: str) -> LoginStatus:
        return self._call(phone, lambda s: s.submit_password(password))

    def resend(self, phone: str) -> LoginStatus:
        return self._call(phone, lambda s: s.resend())

    def status(self, phone: str) -> LoginStatus | None:
        with self._lock:
            session = self._sessions.get(phone)
        return None if session is None else session.status

    def cancel(self, phone: str) -> None:
        with self._lock:
            session = self._sessions.pop(phone, None)
        if session is not None:
            self._run(session.close())

    def shutdown(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            self._run(session.close())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)
        if not self._thread.is_alive():
            self._loop.close()
