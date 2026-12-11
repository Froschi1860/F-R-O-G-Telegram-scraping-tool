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
    import csv, json, sys, types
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
    result["user_id_leaked"] = any("987654321" in value for row in rows for value in row.values())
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
    assert result["user_id_leaked"] is False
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
    from frog.backend.core.db import pseudonymizer, sqlite_db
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
        pseudonymization_fingerprint=pseudonymizer.fingerprint,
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
        "expected_account": pseudonymizer.account("+491510000"),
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
