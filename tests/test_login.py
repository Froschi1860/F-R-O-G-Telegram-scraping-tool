"""Login state machine (code, two-step verification, errors) and API secrets."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from telethon import errors
from telethon.tl import functions, types

from frog.auth.login import (
    AUTHORIZED,
    CODE_NEEDED,
    FAILED,
    PASSWORD_NEEDED,
    LoginManager,
)
from frog.auth.secrets import SERVICE, SecretStore, mask

PHONE = "+491510000000"


class FakeLoginClient:
    """Mimics Telethon's login API with real TL objects and error classes."""

    def __init__(
        self,
        *,
        code: str = "04712",
        password: str | None = None,
        hint: str | None = "dog",
        authorized: bool = False,
        start_error: BaseException | None = None,
        code_error: BaseException | None = None,
        password_error: BaseException | None = None,
    ) -> None:
        self.code = code
        self.password = password
        self.hint = hint
        self.authorized = authorized
        self.start_error = start_error
        self.code_error = code_error
        self.password_error = password_error
        self.sent = 0
        self.connected = False
        self.disconnects = 0
        self.codes_tried: list[str] = []
        self.awaiting_password = False

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False
        self.disconnects += 1

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def send_code_request(self, phone: str) -> types.auth.SentCode:
        if self.start_error is not None:
            raise self.start_error
        self.sent += 1
        first = self.sent == 1
        return types.auth.SentCode(
            type=(
                types.auth.SentCodeTypeApp(length=5)
                if first
                else types.auth.SentCodeTypeSms(length=5)
            ),
            phone_code_hash=f"hash{self.sent}",
            next_type=types.auth.CodeTypeSms() if first else types.auth.CodeTypeCall(),
            timeout=60,
        )

    async def sign_in(
        self,
        phone: str | None = None,
        code: str | None = None,
        *,
        password: str | None = None,
    ) -> Any:
        if code is not None:
            self.codes_tried.append(code)
            if self.code_error is not None:
                error, self.code_error = self.code_error, None
                raise error
            if code != self.code:
                raise errors.PhoneCodeInvalidError(request=None)
            if self.password is not None:
                self.awaiting_password = True
                raise errors.SessionPasswordNeededError(request=None)
        else:
            if self.password_error is not None:
                error, self.password_error = self.password_error, None
                raise error
            if not self.awaiting_password or password != self.password:
                raise errors.PasswordHashInvalidError(request=None)
        self.authorized = True
        return await self.get_me()

    async def get_me(self) -> Any:
        return (
            types.User(id=1, first_name="Flo", last_name="P")
            if self.authorized
            else None
        )

    async def __call__(self, request: Any) -> Any:
        assert isinstance(request, functions.account.GetPasswordRequest)
        return types.account.Password(
            new_algo=types.PasswordKdfAlgoUnknown(),
            new_secure_algo=types.SecurePasswordKdfAlgoUnknown(),
            secure_random=b"x",
            has_password=True,
            hint=self.hint,
        )


class Harness:
    def __init__(self, client: FakeLoginClient, **kwargs: Any) -> None:
        self.client = client
        self.authorized: list[str] = []
        self.errors: list[Any] = []
        self.manager = LoginManager(
            lambda phone: client,
            on_authorized=self.authorized.append,
            on_error=self.errors.append,
            **kwargs,
        )

    def close(self) -> None:
        self.manager.shutdown()


@pytest.fixture
def harness_factory() -> Any:
    created: list[Harness] = []

    def make(client: FakeLoginClient, **kwargs: Any) -> Harness:
        harness = Harness(client, **kwargs)
        created.append(harness)
        return harness

    yield make
    for harness in created:
        harness.close()


def test_code_login_keeps_leading_zero_and_reports_channel(
    harness_factory: Any,
) -> None:
    h = harness_factory(FakeLoginClient(code="04712"))
    status = h.manager.start(PHONE)
    assert status.state == CODE_NEEDED
    assert status.code_via is not None and "Telegram app" in status.code_via
    assert status.next_via == "by SMS" and status.code_timeout == 60

    wrong = h.manager.submit_code(PHONE, "4712")
    assert (wrong.state, wrong.error) == (CODE_NEEDED, "wrong_code")
    assert wrong.code_via == status.code_via, "channel info is kept"
    assert h.manager.submit_code(PHONE, "12a").error == "wrong_code"

    done = h.manager.submit_code(PHONE, " 047 12 ")
    assert (done.state, done.account_name) == (AUTHORIZED, "Flo P")
    assert h.client.codes_tried[-1] == "04712"
    assert h.authorized == [PHONE] and not h.client.connected
    assert h.manager.status(PHONE) is None, "session ends after login"


def test_two_step_verification(harness_factory: Any) -> None:
    h = harness_factory(FakeLoginClient(code="11111", password="secret"))
    h.manager.start(PHONE)
    needs = h.manager.submit_code(PHONE, "11111")
    assert (needs.state, needs.password_hint) == (PASSWORD_NEEDED, "dog")
    # A code submitted now is ignored, the state stays.
    assert h.manager.submit_code(PHONE, "11111").state == PASSWORD_NEEDED
    wrong = h.manager.submit_password(PHONE, "nope")
    assert (wrong.state, wrong.error) == (PASSWORD_NEEDED, "wrong_password")
    assert wrong.password_hint == "dog"
    assert h.manager.submit_password(PHONE, "").error == "wrong_password"
    done = h.manager.submit_password(PHONE, "secret")
    assert done.state == AUTHORIZED and h.authorized == [PHONE]


def test_resend_expired_code_and_flood_wait(harness_factory: Any) -> None:
    client = FakeLoginClient(
        code="22222", code_error=errors.PhoneCodeExpiredError(request=None)
    )
    h = harness_factory(client)
    h.manager.start(PHONE)
    expired = h.manager.submit_code(PHONE, "22222")
    assert (expired.state, expired.error) == (CODE_NEEDED, "code_expired")
    again = h.manager.resend(PHONE)
    assert again.code_via == "by SMS" and again.next_via == "by phone call"
    assert client.sent == 2
    client.code_error = errors.FloodWaitError(request=None, capture=420)
    flood = h.manager.submit_code(PHONE, "22222")
    assert (flood.state, flood.error, flood.wait_seconds) == (
        CODE_NEEDED,
        "flood_wait",
        420,
    )
    assert "about 7 min" in (flood.message or "")
    assert h.manager.submit_code(PHONE, "22222").state == AUTHORIZED


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (errors.PhoneNumberInvalidError(request=None), "invalid_phone"),
        (errors.ApiIdInvalidError(request=None), "invalid_api"),
        (errors.PhoneNumberBannedError(request=None), "banned"),
        (errors.FloodWaitError(request=None, capture=7200), "flood_wait"),
    ],
)
def test_start_errors_are_explained(
    harness_factory: Any, error: BaseException, code: str
) -> None:
    h = harness_factory(FakeLoginClient(start_error=error))
    status = h.manager.start(PHONE)
    assert (status.state, status.error) == (FAILED, code)
    assert status.message
    assert h.errors and h.errors[0].error == code
    assert not h.client.connected and h.manager.status(PHONE) is None
    later = h.manager.submit_code(PHONE, "1")
    assert later.error == "no_session"


def test_already_authorized_restart_and_idle_expiry(harness_factory: Any) -> None:
    h = harness_factory(FakeLoginClient(authorized=True))
    assert h.manager.start(PHONE).state == AUTHORIZED and h.authorized == [PHONE]

    client = FakeLoginClient()
    h2 = harness_factory(client, idle_seconds=0.0)
    h2.manager.start(PHONE)
    # Restarting replaces the old attempt (no stale attempts in parallel).
    h2.manager.start(PHONE)
    assert client.disconnects >= 1
    # With idle time 0 the session is gone at the next call.
    assert h2.manager.submit_code(PHONE, client.code).error == "no_session"


def test_timeout_is_reported(harness_factory: Any) -> None:
    class Slow(FakeLoginClient):
        async def send_code_request(self, phone: str) -> Any:
            await asyncio.sleep(5)
            return await super().send_code_request(phone)

    h = harness_factory(Slow(), timeout=0.2)
    status = h.manager.start(PHONE)
    assert (status.state, status.error) == (FAILED, "timeout")


class MemoryBackend:
    def __init__(self, broken: bool = False) -> None:
        self.data: dict[tuple[str, str], str] = {}
        self.broken = broken

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.broken:
            raise RuntimeError("no keyring backend")
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


def test_secret_store_and_mask() -> None:
    backend = MemoryBackend()
    store = SecretStore(backend)
    assert store.available()
    assert store.put("+49151", "0123456789abcdef")
    assert store.get("+49151") == "0123456789abcdef"
    # The availability probe leaves nothing behind.
    assert list(backend.data) == [(SERVICE, "+49151")]
    store.delete("+49151")
    assert store.get("+49151") is None

    broken = SecretStore(MemoryBackend(broken=True))
    assert not broken.available() and not broken.put("+49151", "x")
    assert broken.get("+49151") is None
    assert not SecretStore(None).available()

    assert mask("0123456789abcdef") == "••••••••cdef"
    assert mask("") == ""
