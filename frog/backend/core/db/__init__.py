import os
import threading
import traceback
from datetime import datetime

from tinydb import TinyDB
from tinydb_encrypted_jsonstorage import EncryptedJSONStorage

from frog.backend.core.paths import db_dir
from frog.collection.pseudonymize import Pseudonymizer
from frog.storage.database import Database
from frog.storage.legacy_tinydb import import_legacy_tinydb
from frog.storage.settings import ensure_pseudonymization

# Research data: SQLite (schema in frog/storage/schema.py) ---------------------
SQLITE_PATH = os.path.join(db_dir, "frog.sqlite3")
# Secret pseudonymisation key. Never share it together with the database.
PSEUDONYMIZATION_KEY_PATH = os.path.join(db_dir, "pseudonymization.key")
# FROG v1.0 data file. It is imported once and left untouched afterwards.
LEGACY_DATA_PATH = os.path.join(db_dir, "f-r-o-g_data.db")

# Application data that stays in TinyDB for now (changed in Baustein 2) --------
error_db = TinyDB(path=(os.path.join(db_dir, "f-r-o-g_error.json")))
error_db_lock = threading.Lock()

cred_db = TinyDB(
    path=(os.path.join(db_dir, "f-r-o-g_cred.db")),
    storage=EncryptedJSONStorage,
    encryption_key="sDFDf18f1ef16s1df1gh1zj819156r1844daf151SF41dfsFD",
)
cred_db_lock = threading.Lock()

db_cred = cred_db.table("credentials")
db_error_log = error_db.table("error_log")

sqlite_db = Database(SQLITE_PATH)
pseudonymizer = Pseudonymizer.load_or_create(PSEUDONYMIZATION_KEY_PATH)
ensure_pseudonymization(sqlite_db, pseudonymizer)

legacy_import_report = None
if os.path.exists(LEGACY_DATA_PATH):
    try:
        legacy_import_report = import_legacy_tinydb(
            sqlite_db, pseudonymizer, LEGACY_DATA_PATH
        )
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
