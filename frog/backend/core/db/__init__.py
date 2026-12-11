import os
import threading
import traceback
from datetime import datetime

from tinydb import TinyDB
from tinydb_encrypted_jsonstorage import EncryptedJSONStorage

from frog.backend.core.paths import db_dir
from frog.auth.accounts import CREDENTIALS_FILE_KEY
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage.database import Database
from frog.storage.legacy_tinydb import import_legacy_tinydb

# Research data: SQLite (schema in frog/storage/schema.py) ---------------------
SQLITE_PATH = os.path.join(db_dir, "frog.sqlite3")
# Secret project key for optional export pseudonymisation and account labels.
# Never share it together with exported data.
PSEUDONYMIZATION_KEY_PATH = os.path.join(db_dir, "pseudonymization.key")
# FROG v1.0 data file. It is imported once and left untouched afterwards.
LEGACY_DATA_PATH = os.path.join(db_dir, "f-r-o-g_data.db")

# Application data that stays in TinyDB for now (changed in Baustein 2) --------
error_db = TinyDB(path=(os.path.join(db_dir, "f-r-o-g_error.json")))
error_db_lock = threading.Lock()

cred_db = TinyDB(
    path=(os.path.join(db_dir, "f-r-o-g_cred.db")),
    storage=EncryptedJSONStorage,
    encryption_key=CREDENTIALS_FILE_KEY,
)
cred_db_lock = threading.Lock()

db_cred = cred_db.table("credentials")
db_error_log = error_db.table("error_log")

sqlite_db = Database(SQLITE_PATH)
# Used for a_ labels of the collecting accounts (never store phone numbers in
# the research database) and for exports with the project key.
project_pseudonymizer = Pseudonymizer.load_or_create(PSEUDONYMIZATION_KEY_PATH)

legacy_import_report = None
if os.path.exists(LEGACY_DATA_PATH):
    try:
        legacy_import_report = import_legacy_tinydb(sqlite_db, LEGACY_DATA_PATH)
        if not legacy_import_report.already_imported:
            with error_db_lock:
                for warning in legacy_import_report.warnings:
                    db_error_log.insert(
                        {
                            "timestamp": datetime.now().isoformat(),
                            "type": "LegacyImportWarning",
                            "message": warning,
                        }
                    )
    except Exception:
        # The legacy file is untouched; the import is retried on the next start.
        with error_db_lock:
            db_error_log.insert(
                {
                    "timestamp": datetime.now().isoformat(),
                    "type": "LegacyImportFailed",
                    "message": traceback.format_exc(),
                }
            )
