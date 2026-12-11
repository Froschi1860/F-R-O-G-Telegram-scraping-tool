import os
import traceback
import telethon

from frog.backend.core.paths import auth_dir
from frog.backend.core.interface_classes.ErrorLog import write_error_log
from frog.backend.core.interface_classes.Credentials import (
    Credentials,
    update_credentials_flood_wait,
    query_credentials,
)


class ClientHandler:
    def __init__(self, phone_numbers: list) -> None:
        self._active_client = {}
        self._authorized = {}
        for phone in phone_numbers:
            self._active_client[phone] = False
            self._authorized[phone] = False

    def add_phone_number(self, phone_number: str):
        self._active_client[phone_number] = False
        self._authorized[phone_number] = False

    def remove_phone_number(self, phone_number: str):
        self._active_client.pop(phone_number)
        self._authorized.pop(phone_number)

    def is_ready_for_scraping(self, cred: Credentials) -> bool:
        return (
            not self._active_client[cred.phone()]
            and self._authorized[cred.phone()]
            and not cred.flood_wait_active()
        )

    def all_numbers_unable_to_scrape(self, all_credentials: list()) -> bool:
        for cred in all_credentials:
            if self._authorized[cred.phone()] and not cred.flood_wait_active():
                return False
        return True

    def active_client(self, phone: str):
        return self._active_client[phone]

    def set_active_client(self, phone: str):
        self._active_client[phone] = True

    def reset_active_client(self, phone: str):
        self._active_client[phone] = False

    def authorized(self, phone: str | None = None) -> bool | dict:
        if phone == None:
            return self._authorized.copy()
        return self._authorized[phone]

    def set_authorized(self, phone: str) -> None:
        self._authorized[phone] = True

    def reset_authorized(self, phone: str) -> None:
        self._authorized[phone] = False


def create_client(credentials: dict):
    phone = credentials["phone"]
    api_id = credentials["api_id"]
    api_hash = credentials["api_hash"]
    session = os.path.join(auth_dir, phone + ".session")
    # Reconnect after short network interruptions. v1.0 used
    # auto_reconnect=False and a single attempt: one dropped connection during
    # a long collection (e.g. media downloads) failed the whole channel with
    # "Cannot send requests while disconnected".
    return telethon.TelegramClient(
        session,
        api_id,
        api_hash,
        connection_retries=5,
        retry_delay=2,
        auto_reconnect=True,
        request_retries=5,
    )


async def log_out_and_remove_session(credentials: dict) -> None:
    """Sign the session out at Telegram and delete the local session file.

    A ``.session`` file gives full access to the Telegram account. When
    credentials are deleted in FROG, the session is ended at Telegram (it
    disappears from "Active sessions" in the app) and the file is removed.
    """
    session_file = os.path.join(auth_dir, credentials["phone"] + ".session")
    if not os.path.exists(session_file):
        return
    client = None
    try:
        client = create_client(credentials)
        await client.connect()
        if await client.is_user_authorized():
            await client.log_out()  # also deletes the session file
    except Exception:
        write_error_log("LogoutError", traceback.format_exc())
    finally:
        if client is not None and client.is_connected():
            await client.disconnect()
    for suffix in ("", "-journal"):
        path = session_file + suffix
        if os.path.exists(path):
            os.remove(path)


async def start_client(credentials: dict, client_handler: ClientHandler):
    phone = credentials["phone"]
    cred = query_credentials(phone)
    if not client_handler.is_ready_for_scraping(cred):
        return None
    try:
        client = await create_client(credentials).start(phone, max_attempts=1)
        client_handler.set_active_client(phone)
        return client
    except telethon.errors.FloodWaitError as e:
        cred.add_flood_wait(e.seconds)
        update_credentials_flood_wait(cred)
        write_error_log(
            "FloodWaitError",
            f"Flood wait error for {phone}. Aborting client.",
        )
    except Exception:
        write_error_log("Unknown", traceback.format_exc())
    return None


async def disconnect_client(
    credentials: dict, client: telethon.TelegramClient, client_handler: ClientHandler
):
    if client_handler.active_client(credentials["phone"]):
        await client.disconnect()
        client_handler.reset_active_client(credentials["phone"])
