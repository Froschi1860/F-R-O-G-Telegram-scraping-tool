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


CODE_SCRIPT = textwrap.dedent("""
    import json, sys, types
    sys.executable = sys.argv[1]
    webview = types.ModuleType("webview")
    webview.token = "test-token"
    webview.create_window = lambda *args, **kwargs: object()
    sys.modules["webview"] = webview

    from frog.backend.core import app
    from frog.backend.core.globals import client_handler

    client = app.test_client()
    client.get("/")
    client_handler.verification_code_neccesary().set()  # let the request return
    ok = client.post("/authorize-client/", json={"verification_code": "04712",
                                                 "phone": "+491701234567"})
    stored = client_handler.verification_code()
    bad = client.post("/authorize-client/", json={"verification_code": "12a45",
                                                  "phone": "+491701234567"})
    print(json.dumps({"stored": stored, "ok": ok.status_code, "bad": bad.status_code}))
    """)


def test_login_code_keeps_leading_zero(tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-c", CODE_SCRIPT, str(tmp_path / "python")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["stored"] == "04712", "leading zero of the Telegram code must survive"
    assert result["bad"] == 400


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
