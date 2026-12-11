from frog.app_paths import measurement_settings_path
from frog.auth.login import LoginManager, LoginStatus

from .interface_classes.ClientHandler import ClientHandler, create_client
from .interface_classes.Credentials import (
    migrate_api_hashes_to_keyring,
    query_all_phone_numbers,
    query_credentials,
    update_credentials_flood_wait,
)
from .interface_classes.ErrorLog import write_error_log
from .interface_classes.ScrapeHandler import ScrapeHandler


class AppContext:
    def __init__(self) -> None:
        self._instance_is_running = False

    def instance_is_running(self) -> bool:
        return self._instance_is_running

    def set_instance_is_running(self):
        self._instance_is_running = True


# Globals
context = AppContext()
phone_numbers = query_all_phone_numbers()
client_handler = ClientHandler(phone_numbers)
scrape_handler = ScrapeHandler(phone_numbers)
# Measurement settings saved in an earlier session (comments, media, ...).
scrape_handler.load_measurement_settings(measurement_settings_path)

# API hashes of earlier versions move from the credentials file into the
# system credential store (Windows Credential Manager, macOS Keychain, ...).
migrate_api_hashes_to_keyring()


def _login_failed(status: LoginStatus) -> None:
    write_error_log(
        f"Login: {status.error}",
        f"{status.phone}: {status.message or ''} {status.detail or ''}".strip(),
    )
    if status.wait_seconds:
        cred = query_credentials(status.phone)
        if cred is not None:
            cred.add_flood_wait(status.wait_seconds)
            update_credentials_flood_wait(cred)


login_manager = LoginManager(
    client_factory=lambda phone: create_client(query_credentials(phone).as_dict()),
    on_authorized=client_handler.set_authorized,
    on_error=_login_failed,
)
