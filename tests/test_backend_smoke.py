"""End-to-end smoke test of the Flask backend on top of the new storage.

Runs in a subprocess (the backend configures paths and opens databases at
import time) with a stubbed ``webview`` module. Skipped when the GUI stack
(Flask, TinyDB) is not installed, e.g. in the slim CI job.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.fakes import legacy_message_dict, make_message

pytest.importorskip("flask")
pytest.importorskip("tinydb")
pytest.importorskip("tinydb_encrypted_jsonstorage")

REPO_ROOT = Path(__file__).resolve().parent.parent

SCRIPT = textwrap.dedent("""
    import csv, json, os, sys, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    from frog.backend import configure_json_encoder
    configure_json_encoder()
    from frog.backend.core import app
    from frog.backend.core.db import legacy_import_report, sqlite_db

    client = app.test_client()
    result = {"import": [legacy_import_report.channels, legacy_import_report.messages]}
    client.get("/")  # sets the session cookie
    result["refs"] = client.get("/data/all-channels-refs").get_json()
    result["meta"] = client.get("/data/meta-by-id?channel_id=1001").get_json()
    msgs = client.get("/data/msgs-by-id?channel_id=1001").get_json()["msgs"]
    result["msg_dates"] = [m["date"] for m in msgs]
    export = client.get("/data/export-msgs?channel_id=1001&filetype=csv&overwrite=true")
    result["export_status"] = export.status_code
    with open(export.get_json()["path"] + "/1001.csv", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    result["csv_ids"] = [row["id"] for row in rows]
    result["csv_has_frog_fields"] = "frog_first_seen_at" in rows[0]
    result["raw_id_in_plain_export"] = any(
        "987654321" in value for row in rows for value in row.values())
    page = client.get("/data/").get_data(as_text=True)
    result["page_has_explanation"] = "What is NOT changed" in page and "export-pseudonymize" in page
    pseudo = client.get(
        "/data/export-msgs?channel_id=1001&filetype=csv&overwrite=true"
        "&pseudonymize=true&key_mode=project").get_json()
    result["pseudo_flags"] = [pseudo["pseudonymized"], pseudo["key_mode"]]
    with open(pseudo["path"] + "/1001_pseudonymized.csv", encoding="utf-8") as handle:
        content = handle.read()
    result["raw_id_in_pseudo_export"] = "987654321" in content
    result["notice_written"] = os.path.exists(pseudo["path"] + "/PSEUDONYMIZATION_NOTICE.md")
    meta_export = client.get(
        "/data/export-meta?channel_id=1001&overwrite=true&pseudonymize=true&key_mode=one_time")
    result["meta_export"] = [meta_export.status_code, meta_export.get_json()["key_mode"]]
    bad = client.get("/data/export-msgs?channel_id=1001&filetype=csv&pseudonymize=true&key_mode=x")
    result["bad_key_mode"] = bad.status_code
    multi = client.post("/data/export-multiple", json={
        "channel_ids": [1001], "filetype": "json", "include_meta": True,
        "pseudonymize": True, "key_mode": "one_time"})
    result["multi"] = [multi.status_code, multi.get_json()["pseudonymized"]]
    dataset = client.post("/data/export-dataset", json={"pseudonymize": True, "key_mode": "project"})
    dataset_body = dataset.get_json()
    result["dataset"] = [dataset.status_code, dataset_body["rows"]["messages"],
                         dataset_body["path"].endswith("_pseudonymized")]
    with open(os.path.join(dataset_body["path"], "messages.csv"), encoding="utf-8") as handle:
        result["raw_id_in_dataset"] = "987654321" in handle.read()
    deleted = client.delete("/data/delete-channel", json={"channel_id": 1001, "include_meta": True})
    result["delete"] = deleted.get_json()
    result["runs"] = sqlite_db.connection().execute(
        "SELECT run_type, status FROM scrape_runs").fetchall()
    result["runs"] = [list(r) for r in result["runs"]]
    print(json.dumps(result))
    """)


def test_backend_serves_migrated_data(tmp_path: Path) -> None:
    storage = tmp_path / "AppData" / "storage"
    storage.mkdir(parents=True)
    messages = {
        str(m.id): legacy_message_dict(m)
        for m in (
            make_message(1, text="eins", views=4),
            make_message(2, text="zwei", from_user=987654321),
        )
    }
    legacy = {
        "channels": {
            "1001": {
                "meta": {
                    "refs": ["@demo"],
                    "last_msg_id": 2,
                    "accessible": True,
                    "last_access": "2026-03-02 10:00:00 CET+0100",
                    "channel_users": [987654321],
                },
                "msgs": messages,
            }
        },
        "name_id_map": {"1": {"channel_id": 1001, "channel_ref": "@demo"}},
    }
    (storage / "f-r-o-g_data.db").write_text(json.dumps(legacy), encoding="utf-8")
    fake_executable = tmp_path / "python"
    completed = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(fake_executable)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["import"] == [1, 2]
    assert result["refs"] == [{"channel_ref": "@demo", "channel_id": 1001}]
    assert result["meta"]["refs"] == ["@demo"]
    assert result["msg_dates"] == [
        "2026-03-01T13:01:00+01:00",
        "2026-03-01T13:02:00+01:00",
    ]
    assert result["export_status"] == 200
    assert result["csv_ids"] == ["1", "2"]
    assert result["csv_has_frog_fields"] is True
    assert result["raw_id_in_plain_export"] is True, "default: original identifiers"
    assert result["page_has_explanation"] is True
    assert result["pseudo_flags"] == [True, "project"]
    assert result["raw_id_in_pseudo_export"] is False
    assert result["notice_written"] is True
    assert result["meta_export"] == [200, "one_time"]
    assert result["bad_key_mode"] == 400
    assert result["multi"] == [201, True]
    assert result["dataset"] == [201, 2, True]
    assert result["raw_id_in_dataset"] is False
    assert result["delete"] == {"msgs": True, "meta": True}
    assert result["runs"] == [["legacy_import", "completed"]]
    assert (storage / "pseudonymization.key").exists()
    assert (storage / "frog.sqlite3").exists()


WORKER_SCRIPT = textwrap.dedent("""
    import asyncio, json, sys, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    from frog.backend.core import app  # noqa: F401  (initialises the backend)
    from frog.backend.core.db import project_pseudonymizer, sqlite_db
    from frog.backend.core.interface_classes.ScrapeHandler import ScrapeHandler
    from frog.backend.core.scraper import util
    from frog.collection.collector import CollectionConfig
    from frog.storage.runs import start_run
    from tests.fakes import FakeChannel, FakeTelegramClient, make_message

    channel = FakeChannel(1001)
    for message_id in range(1, 6):
        channel.add(make_message(message_id, text=f"post {message_id}", views=message_id))
    fake_client = FakeTelegramClient(channel)

    async def start_client(credentials, handler):
        return fake_client

    async def disconnect_client(credentials, client, handler):
        return None

    async def map_ref_to_id(client, ref):
        return 1001

    util.start_client = start_client
    util.disconnect_client = disconnect_client
    util.map_ref_to_id = map_ref_to_id
    util.query_all_credentials = lambda: []

    class ClientHandlerStub:
        def all_numbers_unable_to_scrape(self, credentials):
            return False

    class CredentialStub:
        def as_dict(self):
            return {"phone": "+49 151 0000"}

    handler = ScrapeHandler(["+49 151 0000"])
    handler.create_scraper_queue(["@demo"])
    run_id = start_run(
        sqlite_db,
        run_type="scrape",
        config=CollectionConfig.from_legacy_cfg(handler.cfg()).to_json_dict(),
        seeds=["@demo"],
    )
    handler.set_run_id(run_id)
    asyncio.run(util.scrape_multiple_channels(handler, ClientHandlerStub(), CredentialStub()))
    conn = sqlite_db.connection()
    print(json.dumps({
        "run": list(conn.execute("SELECT status, finished_at IS NOT NULL FROM scrape_runs "
                                 "WHERE run_id = ?", (run_id,)).fetchone()),
        "channel": list(conn.execute("SELECT status, new_messages, account_key "
                                     "FROM scrape_run_channels").fetchone()),
        "expected_account": project_pseudonymizer.account("+491510000"),
        "handler_run_id": handler.run_id(),
        "active": handler.any_active_scraper(),
        "messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
    }))
    """)


def test_scraper_worker_records_provenance(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", WORKER_SCRIPT, str(tmp_path / "python")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["run"] == ["completed", 1]
    assert result["channel"][:2] == ["completed", 5]
    assert result["channel"][2] == result["expected_account"]
    assert result["handler_run_id"] is None
    assert result["active"] is False
    assert result["messages"] == 5


GUI_1B_SCRIPT = textwrap.dedent("""
    import json, sys, time, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    from frog.backend.core import app
    from frog.backend.core.db import sqlite_db
    from frog.backend.core.globals import client_handler, scrape_handler
    from frog.backend.core.scraper import util
    from tests.fakes import FakeChannel, FakeTelegramClient, make_message

    channel = FakeChannel(1001)
    channel.add(make_message(1, text="first"))
    fake_client = FakeTelegramClient(channel)

    async def start_client(credentials, handler):
        return fake_client

    async def disconnect_client(credentials, client, handler):
        return None

    async def map_ref_to_id(client, ref):
        return 1001

    class CredentialStub:
        def phone(self):
            return "+49 151 0000"
        def as_dict(self):
            return {"phone": "+49 151 0000"}

    util.start_client = start_client
    util.disconnect_client = disconnect_client
    util.map_ref_to_id = map_ref_to_id
    util.query_all_credentials = lambda: [CredentialStub()]
    client_handler.is_ready_for_scraping = lambda cred: True
    client_handler.all_numbers_unable_to_scrape = lambda creds: False
    scrape_handler.add_phone_number("+49 151 0000")  # registered account

    client = app.test_client()
    client.get("/")
    result = {}
    page = client.get("/scraper/").get_data(as_text=True)
    result["scraper_page"] = all(token in page for token in (
        "Measurement settings", "Start monitoring", "legal caution", "job-banner", "jobBanner.js"))
    result["cfg_default"] = client.get("/scraper/measurement-config").get_json()
    bad = client.put("/scraper/measurement-config", json={"recheck_hours": [-1]})
    result["cfg_bad"] = bad.status_code
    result["cfg_bad_comments"] = client.put("/scraper/measurement-config", json={
        "collect_comments": True, "comments_max_posts": 0}).status_code
    good = client.put("/scraper/measurement-config", json={
        "recheck_hours": [2, 1], "media_download": True, "media_categories": ["photo"],
        "collect_comments": True, "comments_max_posts": 30, "comments_max_per_thread": 5})
    result["cfg_saved"] = good.get_json()
    from frog.app_paths import measurement_settings_path
    from frog.backend.core.interface_classes.ScrapeHandler import ScrapeHandler
    restarted = ScrapeHandler([])
    restarted.load_measurement_settings(measurement_settings_path)
    restarted.reset_cfg()
    result["cfg_after_restart"] = [restarted.cfg()["collect_comments"],
                                   restarted.cfg()["comments_max_posts"],
                                   restarted.cfg()["recheck_hours"]]
    from frog.backend.core.interface_classes.ClientHandler import create_client
    tg = create_client({"phone": "+4900000", "api_id": 1, "api_hash": "x"})
    result["reconnect"] = [tg._auto_reconnect, tg._connection_retries]

    started = client.post("/scraper/monitor", json={"refs": ["@demo"],
                                                    "interval_minutes": 0.005})
    result["monitor_start"] = started.status_code
    deadline = time.time() + 10
    while time.time() < deadline:
        if client.get("/scraper/monitor").get_json()["cycles"] >= 3:
            break
        channel.add(make_message(len(channel.messages) + 1, text="new"))
        time.sleep(0.2)
    status = client.delete("/scraper/monitor", json={}).get_json()
    result["monitor_stopped"] = [status["active"], status["cycles"] >= 3]
    time.sleep(0.5)
    rows = sqlite_db.connection().execute(
        "SELECT status, config_json FROM scrape_runs").fetchall()
    result["runs"] = [[r[0], json.loads(r[1])["mode"]] for r in rows]
    result["messages"] = sqlite_db.connection().execute(
        "SELECT COUNT(*) FROM messages").fetchone()[0]
    dataset = client.post("/data/export-dataset", json={
        "include_reconstructions": True, "redact_deleted": True})
    result["conflict"] = dataset.status_code
    dataset = client.post("/data/export-dataset", json={"include_reconstructions": True})
    result["dataset_rows"] = sorted(dataset.get_json()["rows"])
    data_page = client.get("/data/").get_data(as_text=True)
    result["data_page"] = "digital zombies" in data_page
    result["browse_page"] = all(t in data_page for t in ("browse.js", "channelMsgs.js", "export-parquet"))
    found = client.get("/data/browse?q=first&channel_id=1001").get_json()
    result["browse"] = [found["total"], found["rows"][0]["message_id"]]
    result["browse_bad"] = client.get("/data/browse?sort=nope").status_code
    result["detail"] = client.get("/data/message?channel_id=1001&message_id=1").get_json()["message"]["text"]
    result["detail_missing"] = client.get("/data/message?channel_id=1001&message_id=999").status_code
    result["overview"] = [c["channel_id"] for c in client.get("/data/channels-overview").get_json()["channels"]]
    net_page = client.get("/analysis/networks").get_data(as_text=True)
    result["net_page"] = "networks.js" in net_page and "/analysis/networks" in net_page
    net = client.get("/analysis/network?types=forward,link,mention").get_json()
    result["net"] = [net["summary"]["nodes"] >= 0, "graph" in net]
    result["net_bad"] = client.get("/analysis/network?types=likes").status_code
    result["net_export"] = client.post("/analysis/network/export?types=forward", json={}).status_code
    sb = client.get("/analysis/snowball/propose?min_chats=1&types=forward,link").get_json()
    result["sb_propose"] = [sb["candidates"], "referred to" in sb["rule"]]
    result["sb_bad"] = client.get("/analysis/snowball/propose?min_chats=0").status_code
    result["sb_empty_wave"] = client.post("/analysis/snowball/waves", json={"min_chats": 1, "accepted": []}).status_code
    result["sb_waves"] = client.get("/analysis/snowball/waves").get_json()["waves"]
    result["sb_background"] = client.post("/analysis/snowball/add-to-background", json={"refs": ["@x"]}).status_code
    result["sb_page"] = "snowball.js" in client.get("/analysis/networks").get_data(as_text=True)
    result["df_page"] = "diffusion.js" in client.get("/analysis/diffusion").get_data(as_text=True)
    result["df"] = client.get("/analysis/cascades?min_size=1").get_json()["summary"]["cascades"] >= 0
    result["df_bad"] = client.get("/analysis/cascades?min_size=0").status_code
    result["df_missing"] = client.get("/analysis/cascade?key=1:1").status_code
    result["df_export"] = client.post("/analysis/cascades/export", json={}).status_code
    result["ex_page"] = "explore.js" in client.get("/analysis/explore").get_data(as_text=True)
    result["ex_chats"] = isinstance(client.get("/analysis/explore/chats").get_json()["chats"], list)
    ex = client.get("/analysis/explore/overview?bucket=week&top=5").get_json()
    result["ex_overview"] = (ex["bucket"], len(ex["hours_utc"]), len(ex["weekdays"]))
    result["ex_bad"] = client.get("/analysis/explore/overview?bucket=year").status_code
    result["ex_export"] = client.post("/analysis/explore/export", json={}).status_code
    dm_page = client.get("/data-management/").get_data(as_text=True)
    result["dm_page"] = "dataManagement.js" in dm_page and "Data management" in dm_page
    result["dm_overview"] = client.get("/data-management/overview").get_json()["facts"]["messages"]
    result["dm_report"] = "# Data management report" in client.get("/data-management/report").get_json()["markdown"]
    saved = client.post("/data-management/report", json={})
    result["dm_saved"] = saved.status_code
    action = {"action": "strip_raw_json", "older_than_days": 0}
    result["dm_preview"] = client.post("/data-management/retention", json=action).get_json()["applied"]
    result["dm_unconfirmed"] = client.post("/data-management/retention", json={**action, "apply": True}).status_code
    done = client.post("/data-management/retention", json={**action, "apply": True, "confirmation": "DELETE"}).get_json()
    result["dm_applied"] = [done["applied"], done["log_id"] is not None]
    result["dm_bad_user"] = client.post("/data-management/retention", json={"action": "erase_user", "user": "@nobody"}).status_code
    result["dm_log"] = len(client.get("/data-management/overview").get_json()["log"])
    print(json.dumps(result))
    """)


def test_gui_monitoring_and_measurement_settings(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", GUI_1B_SCRIPT, str(tmp_path / "python")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["scraper_page"] is True
    assert result["cfg_default"]["recheck_hours"] == [1, 6, 24, 168, 720]
    assert result["cfg_default"]["media_download"] is False
    assert result["cfg_bad"] == 400
    assert result["cfg_saved"]["recheck_hours"] == [1.0, 2.0]
    assert result["cfg_saved"]["media_categories"] == ["photo"]
    assert result["cfg_default"]["collect_comments"] is False
    assert result["cfg_default"]["collect_channel_stats"] is True
    assert result["cfg_bad_comments"] == 400
    assert result["browse_page"] is True
    assert result["browse"] == [1, 1]
    assert result["browse_bad"] == 400
    assert result["detail"] == "first"
    assert result["detail_missing"] == 404
    assert result["overview"] == [1001]
    assert result["net_page"] is True
    assert result["net"] == [True, True]
    assert result["net_bad"] == 400
    assert result["net_export"] == 201
    assert result["sb_propose"] == [[], True]
    assert result["sb_bad"] == 400
    assert result["sb_empty_wave"] == 400
    assert result["sb_waves"] == []
    assert result["sb_background"] == 404
    assert result["sb_page"] is True
    assert result["df_page"] is True and result["df"] is True
    assert (result["df_bad"], result["df_missing"], result["df_export"]) == (
        400,
        404,
        201,
    )
    assert result["ex_page"] is True and result["ex_chats"] is True
    assert result["ex_overview"] == ["week", 24, 7]
    assert (result["ex_bad"], result["ex_export"]) == (400, 201)
    assert result["dm_page"] is True
    assert result["dm_overview"] >= 1
    assert result["dm_report"] is True
    assert result["dm_saved"] == 201
    assert result["dm_preview"] is False
    assert result["dm_unconfirmed"] == 400
    assert result["dm_applied"] == [True, True]
    assert result["dm_bad_user"] == 400
    assert result["dm_log"] == 1
    assert (
        result["cfg_saved"]["collect_comments"],
        result["cfg_saved"]["comments_max_posts"],
        result["cfg_saved"]["comments_max_per_thread"],
    ) == (True, 30, 5)
    assert result["cfg_after_restart"] == [True, 30, [1.0, 2.0]]
    assert result["reconnect"] == [True, 5]
    assert result["monitor_start"] == 201
    assert result["monitor_stopped"] == [False, True]
    assert len(result["runs"]) >= 3
    assert all(mode == "monitor" for _status, mode in result["runs"])
    assert all(status == "completed" for status, _mode in result["runs"])
    assert result["messages"] >= 2, "messages posted between cycles are captured"
    assert result["conflict"] == 400
    assert "reconstructed_messages" in result["dataset_rows"]
    assert "quality_channels" in result["dataset_rows"]
    assert result["data_page"] is True


LOGIN_SCRIPT = textwrap.dedent("""
    import json, os, sys, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    import keyring
    from keyring.backend import KeyringBackend

    class MemoryKeyring(KeyringBackend):
        priority = 1
        data = {}
        def get_password(self, service, username):
            return self.data.get((service, username))
        def set_password(self, service, username, password):
            self.data[(service, username)] = password
        def delete_password(self, service, username):
            self.data.pop((service, username), None)

    store = MemoryKeyring()
    keyring.set_keyring(store)

    # A v1.0 account whose API hash is still in the credentials file.
    # (Importing the backend starts the app; the startup migration then finds
    # no account yet, so the migration is called once more below.)
    from frog.backend.core import paths
    for folder in (paths.app_data_dir, paths.db_dir, paths.auth_dir):
        os.makedirs(folder, exist_ok=True)
    from tinydb.table import Document
    from frog.backend.core.db import db_cred
    OLD = "+491700000001"
    db_cred.insert(Document({"username": "old", "phone": OLD, "api_id": "1",
                             "api_hash": "oldhash1234", "flood_wait": ""}, int(OLD)))

    from frog.backend.core import app
    from frog.backend.core.globals import client_handler, login_manager, scrape_handler
    from frog.backend.core.interface_classes import ClientHandler as handler_module
    from frog.backend.core.interface_classes.Credentials import query_credentials
    from tests.test_login import FakeLoginClient

    from frog.backend.core.interface_classes.Credentials import migrate_api_hashes_to_keyring
    from frog.backend.core.scraper_util import auth_util

    class OfflineClient:
        async def connect(self): pass
        async def is_user_authorized(self): return False
        def is_connected(self): return False
        async def disconnect(self): pass

    # No network in tests: session checks of the credentials list stay local.
    auth_util.create_client = lambda credentials: OfflineClient()
    result = {}
    result["moved"] = migrate_api_hashes_to_keyring()
    result["migrated"] = [db_cred.get(doc_id=int(OLD))["api_hash"],
                          query_credentials(OLD).as_dict()["api_hash"]]

    client = app.test_client()
    client.get("/")
    NEW = "+491701234567"
    created = client.post("/credentials/", json={"phone": NEW, "username": "flo",
                                                 "api_id": "123", "api_hash": "abcdef0123456789"})
    result["created"] = created.status_code
    doc = db_cred.get(doc_id=int(NEW))
    result["file_hash"] = [doc["api_hash"], doc["api_hash_store"]]
    result["keyring_hash"] = store.data.get(("F-R-O-G Telegram API hash", NEW))

    fake = FakeLoginClient(code="04712", password="secret", hint="dog")
    login_manager._factory = lambda phone: fake
    started = client.get("/authorize-client/?phone=" + NEW.replace("+", " "))
    result["start"] = [started.status_code, started.get_json()["state"]]
    result["unknown_phone"] = client.post("/authorize-client/code",
                                          json={"phone": "+4900", "code": "1"}).status_code
    wrong = client.post("/authorize-client/code", json={"phone": NEW, "code": "4712"}).get_json()
    result["wrong"] = [wrong["state"], wrong["error"]]
    pw = client.post("/authorize-client/code", json={"phone": NEW, "code": "04712"}).get_json()
    result["password_step"] = [pw["state"], pw["password_hint"], fake.codes_tried[-1]]
    done = client.post("/authorize-client/password", json={"phone": NEW, "password": "secret"}).get_json()
    result["done"] = [done["state"], done["account_name"], client_handler.authorized(NEW)]
    result["state"] = client.get("/authorize-client/state?phone=" + NEW).get_json()["state"]

    listed = client.get("/credentials/")
    result["listed_status"] = listed.status_code
    entry = [c for c in listed.get_json().get("credentials", []) if c["phone"] == NEW]
    result["listed"] = [entry[0]["api_hash"], entry[0]["api_hash_store"]] if entry else None
    result["store_message"] = listed.get_json().get("secret_store", {}).get("secure_store")

    # Deleting credentials ends the session and removes the file and secret.
    session_file = os.path.join(paths.auth_dir, NEW + ".session")
    open(session_file, "w").close()
    handler_module.create_client = lambda credentials: OfflineClient()
    deleted = client.delete("/credentials/", json={"phone": NEW})
    result["deleted"] = [deleted.status_code, os.path.exists(session_file),
                         ("F-R-O-G Telegram API hash", NEW) in store.data]
    page = client.get("/authorize-client/verify-session?phone=" + NEW).get_data(as_text=True)
    result["page"] = all(t in page for t in ("password-step", "code-resend", "verifySession.js"))
    login_manager.shutdown()
    print(json.dumps(result))
    sys.stdout.flush()
    os._exit(0)
    """)


def test_login_flow_with_two_step_verification_and_keyring(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", LOGIN_SCRIPT, str(tmp_path / "python")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["moved"] == 1
    assert result["migrated"] == ["", "oldhash1234"], "v1.0 hash moved to the keyring"
    assert result["created"] == 201
    assert result["file_hash"] == ["", "keyring"]
    assert result["keyring_hash"] == "abcdef0123456789"
    assert result["start"] == [401, "code_needed"]
    assert result["unknown_phone"] == 400
    assert result["wrong"] == ["code_needed", "wrong_code"]
    assert result["password_step"] == ["password_needed", "dog", "04712"]
    assert result["done"] == ["authorized", "Flo P", True]
    assert result["state"] == "authorized"
    assert result["listed_status"] == 200
    assert result["listed"] == ["••••••••6789", "keyring"]
    assert result["store_message"] is True
    assert result["deleted"] == [200, False, False]
    assert result["page"] is True


ABORT_SCRIPT = textwrap.dedent("""
    import asyncio, json, sys, threading, time, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    from frog.backend.core import app  # noqa: F401
    from frog.backend.core.db import sqlite_db
    from frog.backend.core.interface_classes.ScrapeHandler import ScrapeHandler
    from frog.backend.core.interface_classes.ErrorLog import query_error_log
    from frog.backend.core.scraper import util
    from frog.storage.runs import start_run
    from tests.fakes import FakeChannel, FakeTelegramClient

    PHONE = "+49 151 0000"
    resolved = []
    fake_client = FakeTelegramClient(FakeChannel(1001))

    async def start_client(credentials, handler):
        return fake_client

    async def disconnect_client(credentials, client, handler):
        return None

    async def map_ref_to_id(client, ref):
        # Slow name resolution that never finds a channel (as with flood waits).
        resolved.append(ref)
        await asyncio.sleep(0.02)
        return -1

    util.start_client = start_client
    util.disconnect_client = disconnect_client
    util.map_ref_to_id = map_ref_to_id
    util.query_all_credentials = lambda: []

    class ClientHandlerStub:
        def all_numbers_unable_to_scrape(self, credentials):
            return False

    class CredentialStub:
        def as_dict(self):
            return {"phone": PHONE}

    def new_job(refs):
        handler = ScrapeHandler([PHONE])
        handler.create_scraper_queue(refs)
        handler.set_run_id(start_run(sqlite_db, run_type="scrape", config={}, seeds=refs))
        handler.progress.start(handler.run_id(), len(refs), "manual")
        return handler

    def run_status(run_id):
        return sqlite_db.connection().execute(
            "SELECT status FROM scrape_runs WHERE run_id = ?", (run_id,)).fetchone()[0]

    result = {}
    # 1) Abort while channel names are being resolved.
    refs = [f"@c{i}" for i in range(500)]
    handler = new_job(refs)
    run_id = handler.run_id()
    def press_abort():
        time.sleep(0.3)
        handler.set_abort_scraper(PHONE)
    threading.Thread(target=press_abort).start()
    started = time.time()
    asyncio.run(util.scrape_multiple_channels(handler, ClientHandlerStub(), CredentialStub()))
    result["abort_seconds"] = time.time() - started
    result["resolved"] = len(resolved)
    result["active_after_abort"] = handler.any_active_scraper()
    result["queue_empty"] = handler.scraper_queue().empty()
    result["abort_flag_reset"] = handler.abort_scraper(PHONE)
    result["run_status"] = run_status(run_id)
    snap = handler.progress.snapshot()
    result["progress_abort"] = [snap["status"], snap["channels_not_found"] == len(resolved),
                                snap["total_channels"], snap["finished_at"] is not None]

    # 2) Telegram client cannot start: v1.0 hung forever on queue.join().
    async def no_client(credentials, handler):
        return None
    util.start_client = no_client
    handler = new_job(["@a", "@b"])
    run_id = handler.run_id()
    worker = threading.Thread(target=lambda: asyncio.run(
        util.scrape_multiple_channels(handler, ClientHandlerStub(), CredentialStub())))
    worker.start()
    worker.join(timeout=10)
    result["no_client_finished"] = not worker.is_alive()
    result["no_client_active"] = handler.any_active_scraper()
    result["no_client_run"] = run_status(run_id)
    result["progress_no_client"] = handler.progress.snapshot()["status"]

    # 3) Normal job: live counters during the run and totals afterwards.
    from tests.fakes import make_message
    channel = FakeChannel(1001)
    for message_id in range(1, 251):
        channel.add(make_message(message_id, text=f"post {message_id}"))
    working_client = FakeTelegramClient(channel)
    async def working(credentials, handler):
        return working_client
    async def found(client, ref):
        return 1001
    util.start_client = working
    util.map_ref_to_id = found
    handler = new_job(["@demo"])
    seen = []
    original_update = handler.progress.channel_update
    def spy(worker, stats):
        original_update(worker, stats)
        seen.append(handler.progress.snapshot()["totals"]["new"])
    handler.progress.channel_update = spy
    asyncio.run(util.scrape_multiple_channels(handler, ClientHandlerStub(), CredentialStub()))
    snap = handler.progress.snapshot()
    result["live_counts"] = seen
    result["final"] = [snap["status"], snap["channels_completed"], snap["totals"]["new"],
                       snap["channels_done"], snap["live"]]
    from frog.backend.core.globals import scrape_handler as global_handler
    global_handler.progress = handler.progress
    route = app.test_client().get("/scraper/progress").get_json()
    result["route"] = [route["active"], route["job"]["totals"]["new"], route["job"]["status"]]
    result["logged"] = any(e.get("error_type") == "ClientUnavailable"
                           or "ClientUnavailable" in json.dumps(e) for e in query_error_log())
    print(json.dumps(result))
    sys.stdout.flush()
    import os; os._exit(0)
    """)


def test_abort_stops_worker_and_missing_client_does_not_hang(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", ABORT_SCRIPT, str(tmp_path / "python")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["abort_seconds"] < 5
    assert 0 < result["resolved"] < 100, "abort is honoured between channels"
    assert result["active_after_abort"] is False
    assert result["queue_empty"] is True
    assert result["abort_flag_reset"] is False
    assert result["run_status"] == "aborted"
    assert result["no_client_finished"] is True
    assert result["no_client_active"] is False
    assert result["no_client_run"] == "completed_with_errors"
    assert result["logged"] is True
    assert result["progress_abort"] == ["aborted", True, 500, True]
    assert result["progress_no_client"] == "completed_with_errors"
    # Default batch size 100: the counter grows while the channel is running.
    assert result["live_counts"][:3] == [100, 200, 250]
    assert result["final"] == ["completed", 1, 250, 1, []]
    assert result["route"] == [False, 250, "completed"]


BACKGROUND_SCRIPT = textwrap.dedent("""
    import json, os, sys, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    from frog import app_paths
    from frog.backend.core import app
    from frog.backend.core.scraper import util, views
    from frog.backend.core.globals import client_handler, scrape_handler
    from frog.run_lock import RunLock
    from frog.scheduler.windows import TaskCommand, WindowsTaskScheduler
    from tests.test_background import FakeWindows

    windows = FakeWindows()
    views.scheduler_factory = lambda: WindowsTaskScheduler(
        runner=windows,
        command=lambda: TaskCommand("F-R-O-G.exe", "--background-run", "C:/FROG"),
        user=lambda: "PC/flo",
    )
    client = app.test_client()
    client.get("/")
    result = {}
    page = client.get("/scraper/").get_data(as_text=True)
    result["page"] = "backgroundMonitoring.js" in page and "Background monitoring" in page
    result["initial"] = client.get("/scraper/background").get_json()["job"]
    bad = [
        client.post("/scraper/background", json={"refs": ["@a"], "interval_minutes": 5}).status_code,
        client.post("/scraper/background", json={"refs": [], "interval_minutes": 60}).status_code,
        client.post("/scraper/background", json={"refs": ["@a"], "interval_minutes": 60,
                                                 "until": "2000-01-01"}).status_code,
    ]
    result["bad"] = bad
    scrape_handler.set_cfg("collect_comments", True)
    made = client.post("/scraper/background", json={"refs": ["@a", "@b", "@a"],
                                                    "interval_minutes": 90, "wake_to_run": True})
    body = made.get_json()
    result["made"] = [made.status_code, body["job"]["refs"], body["task"]["state"]]
    saved = json.load(open(app_paths.background_job_path, encoding="utf-8"))
    result["saved_settings"] = saved["settings"]["collect_comments"]
    result["xml"] = "PT90M" in windows.xml and "<WakeToRun>true" in windows.xml
    result["run_now"] = client.post("/scraper/background/run-now", json={}).status_code

    # A background run holds the lock: the window does not start a job.
    other = RunLock(app_paths.run_lock_path)
    other.acquire("background run")
    status, message = util.start_scrape_job(scrape_handler, client_handler, ["@a"], "manual")
    result["blocked"] = [status, "background run" in message["message"]]
    other.release()

    gone = client.delete("/scraper/background", json={})
    result["deleted"] = [gone.status_code, gone.get_json()["job"], windows.exists,
                         os.path.exists(app_paths.background_job_path)]
    views.scheduler_factory = lambda: None
    unsupported = client.post("/scraper/background", json={"refs": ["@a"], "interval_minutes": 60})
    result["unsupported"] = [unsupported.status_code, unsupported.get_json()["supported"]]

    # The program's entry point for the Task Scheduler (no window, no server).
    os.remove(app_paths.background_job_path)
    from frog.backend import start_build
    sys.argv = ["F-R-O-G.exe", "--background-run"]
    try:
        start_build.main()
        code = None
    except SystemExit as exit:
        code = exit.code
    log = open(app_paths.background_log_path, encoding="utf-8").read()
    result["entry"] = [code, "[stopped] no background job saved" in log]
    print(json.dumps(result))
    sys.stdout.flush()
    os._exit(0)
    """)


def test_background_monitoring_routes_and_entry_point(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", BACKGROUND_SCRIPT, str(tmp_path / "python")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["page"] is True
    assert result["initial"] is None
    assert result["bad"] == [400, 400, 400]
    assert result["made"] == [201, ["@a", "@b"], "Ready"]
    assert result["saved_settings"] is True
    assert result["xml"] is True
    assert result["run_now"] == 200
    assert result["blocked"] == [409, True]
    assert result["deleted"] == [200, None, False, False]
    assert result["unsupported"] == [201, False]
    assert result["entry"] == [0, True]


EMPTY_SCRIPT = textwrap.dedent("""
    import json, os, sys, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    from frog.backend import configure_json_encoder
    configure_json_encoder()
    from frog.backend.core import app

    app.config["PROPAGATE_EXCEPTIONS"] = False
    client = app.test_client()
    client.set_cookie("webview-token", "test-token")
    failures = []
    pages = sorted(
        rule.rule for rule in app.url_map.iter_rules()
        if "GET" in rule.methods and "<" not in rule.rule
        and not rule.rule.startswith("/static")
    )
    for url in pages:
        status = client.get(url).status_code
        if status >= 500:
            failures.append(["GET", url, status])
    # Read-only or output-writing actions a user can click on a fresh install
    for url, body in [
        ("/data-management/report", {}),
        ("/data-management/retention/preview", {"action": "erase_deleted_content", "days": 30}),
        ("/analysis/network/export", {}),
        ("/analysis/cascades/export", {}),
        ("/analysis/explore/export", {}),
        ("/analysis/snowball/propose", {}),
        ("/data/export-dataset", {}),
    ]:
        status = client.post(url, json=body).status_code
        if status >= 500:
            failures.append(["POST", url, status])
    print(json.dumps({"pages": len(pages), "failures": failures}))
    sys.stdout.flush()
    os._exit(0)
    """)


def test_every_page_works_with_an_empty_database(tmp_path: Path) -> None:
    """A fresh install has no channels, runs or credentials: no page may fail."""
    completed = subprocess.run(
        [sys.executable, "-c", EMPTY_SCRIPT, str(tmp_path / "python")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["pages"] >= 30
    assert result["failures"] == []
