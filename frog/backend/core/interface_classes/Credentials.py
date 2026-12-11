from datetime import datetime, timedelta
import traceback
from frog.backend.core.db import db_cred, cred_db_lock
from tinydb.table import Document

from frog.backend.core.interface_classes.ErrorLog import write_error_log
from frog.auth.secrets import SecretStore

# API hashes live in the system credential store where available (Baustein 2).
secret_store = SecretStore()
STORE_KEYRING = "keyring"
STORE_FILE = "file"


def _to_doc(credentials: "Credentials") -> dict:
    """Document for the credentials file; the API hash goes to the keyring."""
    doc = credentials.as_dict()
    doc.pop("authorized", None)
    if secret_store.put(credentials.phone(), doc["api_hash"]):
        doc["api_hash"] = ""
        doc["api_hash_store"] = STORE_KEYRING
    else:
        doc["api_hash_store"] = STORE_FILE
    return doc


def _api_hash(doc: dict) -> str:
    if doc.get("api_hash_store") == STORE_KEYRING:
        return secret_store.get(doc["phone"]) or ""
    return doc.get("api_hash", "")


def api_hash_location(phone: str) -> str:
    with cred_db_lock:
        doc = db_cred.get(doc_id=int(phone))
    return (doc or {}).get("api_hash_store", STORE_FILE)


def migrate_api_hashes_to_keyring() -> int:
    """Move API hashes of v1.0 / file-stored credentials into the keyring."""
    if not secret_store.available():
        return 0
    moved = 0
    with cred_db_lock:
        for doc in db_cred.all():
            if doc.get("api_hash_store") == STORE_KEYRING or not doc.get("api_hash"):
                continue
            if secret_store.put(doc["phone"], doc["api_hash"]):
                db_cred.update(
                    {"api_hash": "", "api_hash_store": STORE_KEYRING},
                    doc_ids=[doc.doc_id],
                )
                moved += 1
    return moved


class Credentials:
    def __init__(self) -> None:
        self._username = ""
        self._phone = ""
        self._api_id = ""
        self._api_hash = ""
        self._flood_wait = ""
        self._authorized = False

    def set_credentials(
        self,
        username: str = None,
        phone: str = None,
        api_id: str = None,
        api_hash: str = None,
        flood_wait: str = None,
    ):
        if username != None:
            self._username = username

        if phone != None:
            self._phone = phone

        if api_id != None:
            self._api_id = api_id

        if api_hash != None:
            self._api_hash = api_hash

        if flood_wait != None:
            self._flood_wait = flood_wait

    def phone(self) -> str:
        return self._phone

    def authorized(self) -> bool:
        return self._authorized

    def set_authorized(self):
        self._authorized = True

    def reset_authorized(self):
        self._authorized = False

    def flood_wait_active(self) -> bool:
        self.assert_flood_wait()
        return self._flood_wait != ""

    def assert_flood_wait(self) -> None:
        if self._flood_wait == "":
            return
        if datetime.now() > datetime.fromisoformat(self._flood_wait):
            self._flood_wait = ""
            return

    def add_flood_wait(self, seconds: int):
        if seconds == 0:
            return
        flood_wait_end = datetime.now() + timedelta(seconds=seconds)
        self._flood_wait = flood_wait_end.isoformat()

    def as_dict(self):
        return {
            "username": self._username,
            "phone": self._phone,
            "api_id": self._api_id,
            "api_hash": self._api_hash,
            "flood_wait": self._flood_wait,
            "authorized": self._authorized,
        }

    def complete(self):
        return (
            self._username != ""
            and self._phone != ""
            and self._api_id != ""
            and self._api_hash != ""
        )


def query_credentials(phone: str) -> Credentials:
    try:
        key = int(phone)
        with cred_db_lock:
            cred_from_db = db_cred.get(doc_id=key)
            credentials = Credentials()
            credentials.set_credentials(
                username=cred_from_db["username"],
                phone=cred_from_db["phone"],
                api_id=cred_from_db["api_id"],
                api_hash=_api_hash(cred_from_db),
                flood_wait=cred_from_db["flood_wait"],
            )
        return credentials
    except Exception:
        write_error_log("Unknown", traceback.format_exc())
        return None


def query_all_credentials() -> list:
    out = list()
    all_cred = list()
    with cred_db_lock:
        all_cred = db_cred.all()
    for doc in all_cred:
        cred = Credentials()
        cred.set_credentials(
            username=doc["username"],
            phone=doc["phone"],
            api_id=doc["api_id"],
            api_hash=_api_hash(doc),
            flood_wait=doc["flood_wait"],
        )
        out.append(cred)
    return out


def query_all_phone_numbers() -> list:
    phone_numbers = list()
    cred_from_db = list()
    with cred_db_lock:
        cred_from_db = db_cred.all()
    for cred in cred_from_db:
        phone_numbers.append(cred.get("phone"))
    return phone_numbers


def save_credentials(credentials: Credentials) -> bool:
    try:
        with cred_db_lock:
            if db_cred.contains(doc_id=int(credentials.phone())):
                return False
            doc_id = db_cred.insert(
                Document(_to_doc(credentials), int(credentials.phone()))
            )
        return doc_id == int(credentials.phone())
    except ValueError:
        return False


def update_credentials_flood_wait(credentials: Credentials) -> bool:
    phone = credentials.phone()
    try:
        with cred_db_lock:
            # Only the flood wait changes; the API hash is not touched.
            updated = db_cred.update(
                {"flood_wait": credentials.as_dict()["flood_wait"]},
                doc_ids=[int(phone)],
            )
            return updated[0] == int(phone)
    except (ValueError, KeyError):
        return False


def update_credentials(phone: str, username: str, api_id: str, api_hash: str) -> bool:
    credentials = Credentials()
    credentials.set_credentials(username, phone, api_id, api_hash)
    try:
        with cred_db_lock:
            doc = _to_doc(credentials)
            doc.pop("flood_wait", None)  # keep a running flood wait
            updated = db_cred.update(doc, doc_ids=[int(phone)])
            return updated[0] == int(phone)
    except (ValueError, KeyError):
        return False


def delete_credentials(phone: str) -> bool:
    try:
        with cred_db_lock:
            deleted = db_cred.remove(doc_ids=[int(phone)])
        secret_store.delete(phone)
        return deleted[0] == int(phone)
    except ValueError:
        return False
