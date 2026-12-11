"""Background monitoring: job file, background run, run lock, Task Scheduler."""

from __future__ import annotations

import json
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from frog.background import (
    BackgroundJob,
    BackgroundJobError,
    load_job,
    read_log,
    run_background_cycle,
    save_job,
)
from frog.auth.secrets import SERVICE, SecretStore
from frog.run_lock import RunLock
from frog.scheduler.windows import (
    NAMESPACE,
    TASK_NAME,
    SchedulerError,
    TaskCommand,
    WindowsTaskScheduler,
    _start_boundary,
    background_command,
    task_xml,
)
from frog.storage.database import Database
from tests.fakes import T0, FakeChannel, FakeTelegramClient, make_message

NS = {"t": NAMESPACE}


def test_job_validation_and_round_trip(tmp_path: Path) -> None:
    job = BackgroundJob(
        refs=("@a", "https://t.me/b"),
        interval_minutes=60,
        until=date(2027, 1, 31),
        wake_to_run=True,
        settings={"collect_comments": True, "recheck_hours": [1, 24]},
        created_at="2026-12-11T10:00:00+00:00",
    )
    path = tmp_path / "job.json"
    save_job(job, str(path))
    assert load_job(str(path)) == job
    assert job.config("media").collect_comments is True
    assert job.config("media").recheck_hours == (1.0, 24.0)
    assert load_job(str(tmp_path / "missing.json")) is None
    for bad in ({"refs": ()}, {"interval_minutes": 5}, {"interval_minutes": 50000}):
        with pytest.raises(BackgroundJobError):
            BackgroundJob(**{"refs": ("@a",), "interval_minutes": 60, **bad})


def test_run_lock_is_exclusive(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    path = str(tmp_path / "app" / "scraper.lock")
    first, second = RunLock(path), RunLock(path)
    request.addfinalizer(first.release)
    request.addfinalizer(second.release)
    assert first.acquire("FROG window")
    assert not first.acquire("again"), "not re-entrant"
    assert not second.acquire("background run")
    assert "FROG window" in (second.describe_other() or "")
    first.release()
    assert second.describe_other() is None
    assert second.acquire("background run") and second.held()
    second.release()


def test_task_xml_and_start_boundary() -> None:
    command = TaskCommand(
        r"C:\Tools & More\F-R-O-G.exe", "--background-run", r"C:\Tools & More"
    )
    xml = task_xml(
        command,
        interval_minutes=45,
        user_id=r"PC\flopr",
        start=datetime(2026, 12, 11, 14, 15),
        until=date(2027, 1, 31),
        wake_to_run=True,
        description="F-R-O-G <test>",
    )
    root = ET.fromstring(xml.split("?>", 1)[1])
    assert root.find("t:Triggers/t:TimeTrigger/t:Repetition/t:Interval", NS).text == "PT45M"  # type: ignore[union-attr]
    assert root.find("t:Triggers/t:TimeTrigger/t:StartBoundary", NS).text == "2026-12-11T14:15:00"  # type: ignore[union-attr]
    assert root.find("t:Triggers/t:TimeTrigger/t:EndBoundary", NS).text == "2027-01-31T23:59:59"  # type: ignore[union-attr]
    assert root.find("t:Principals/t:Principal/t:LogonType", NS).text == "InteractiveToken"  # type: ignore[union-attr]
    assert root.find("t:Principals/t:Principal/t:UserId", NS).text == r"PC\flopr"  # type: ignore[union-attr]
    settings = root.find("t:Settings", NS)
    assert settings is not None
    assert settings.find("t:MultipleInstancesPolicy", NS).text == "IgnoreNew"  # type: ignore[union-attr]
    assert settings.find("t:StartWhenAvailable", NS).text == "true"  # type: ignore[union-attr]
    assert settings.find("t:WakeToRun", NS).text == "true"  # type: ignore[union-attr]
    assert settings.find("t:DisallowStartIfOnBatteries", NS).text == "false"  # type: ignore[union-attr]
    assert root.find("t:Actions/t:Exec/t:Command", NS).text == command.program  # type: ignore[union-attr]
    assert root.find("t:RegistrationInfo/t:Description", NS).text == "F-R-O-G <test>"  # type: ignore[union-attr]
    no_end = task_xml(
        command, interval_minutes=60, user_id="u", start=datetime(2026, 1, 1)
    )
    assert "EndBoundary" not in no_end and "<WakeToRun>false" in no_end

    assert _start_boundary(datetime(2026, 12, 11, 14, 3, 30)) == datetime(
        2026, 12, 11, 14, 15
    )
    # At least one minute ahead: 14:14:30 -> 14:30, not 14:15.
    assert _start_boundary(datetime(2026, 12, 11, 14, 14, 30)) == datetime(
        2026, 12, 11, 14, 30
    )
    assert _start_boundary(datetime(2026, 12, 11, 14, 14)) == datetime(
        2026, 12, 11, 14, 15
    )
    assert _start_boundary(datetime(2026, 12, 11, 14, 59, 30)) == datetime(
        2026, 12, 11, 15, 15
    )

    dev = background_command()
    assert dev.arguments == "-m frog background-run"
    assert (Path(dev.working_directory) / "frog" / "background.py").exists()


class FakeWindows:
    """Records schtasks/PowerShell calls; the task exists after /Create."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.xml: str | None = None
        self.exists = False
        self.fail: str | None = None

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        command = list(command)
        self.calls.append(command)
        if self.fail and command[0] == "schtasks":
            return subprocess.CompletedProcess(command, 1, "", self.fail)
        if command[:2] == ["schtasks", "/Create"]:
            path = command[command.index("/XML") + 1]
            self.xml = Path(path).read_text(encoding="utf-16")
            self.exists = True
        elif command[:2] == ["schtasks", "/Delete"]:
            self.exists = False
        elif command[0] == "powershell":
            if not self.exists:
                return subprocess.CompletedProcess(command, 0, "", "")
            info = {
                "state": "Ready",
                "last_run": "2026-12-11T14:15:00",
                "next_run": "2026-12-11T15:15:00",
                "last_result": 0,
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(info), "")
        return subprocess.CompletedProcess(command, 0, "", "")


def test_windows_scheduler_commands() -> None:
    windows = FakeWindows()
    scheduler = WindowsTaskScheduler(
        runner=windows,
        command=lambda: TaskCommand("F-R-O-G.exe", "--background-run", "C:\\FROG"),
        user=lambda: "PC\\flopr",
        clock=lambda: datetime(2026, 12, 11, 14, 3),
    )
    assert scheduler.info().exists is False
    scheduler.delete()  # nothing to delete: no schtasks call
    assert not [c for c in windows.calls if c[0] == "schtasks"]

    scheduler.create(interval_minutes=60, until=date(2027, 1, 31))
    create = [c for c in windows.calls if c[:2] == ["schtasks", "/Create"]][0]
    assert create[create.index("/TN") + 1] == TASK_NAME and create[-1] == "/F"
    assert windows.xml is not None and "PT60M" in windows.xml
    assert not Path(create[create.index("/XML") + 1]).exists(), "temporary XML removed"
    info = scheduler.info()
    assert (info.exists, info.state, info.next_run, info.last_result) == (
        True,
        "Ready",
        "2026-12-11T15:15:00",
        0,
    )
    scheduler.run_now()
    assert ["schtasks", "/Run", "/TN", TASK_NAME] in windows.calls
    scheduler.delete()
    assert windows.exists is False

    windows.fail = "ERROR: Access is denied."
    with pytest.raises(SchedulerError, match="Access is denied"):
        scheduler.create(interval_minutes=60)


class MemoryBackend:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.data.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.data[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.data.pop((service, username), None)


class Install:
    """A FROG installation in a temporary folder with two saved accounts."""

    def __init__(self, root: Path, *, flood_first: bool = False) -> None:
        pytest.importorskip("tinydb_encrypted_jsonstorage")
        from tinydb import TinyDB
        from tinydb.table import Document
        from tinydb_encrypted_jsonstorage import EncryptedJSONStorage

        from frog.auth.accounts import CREDENTIALS_FILE_KEY

        self.root = root
        self.auth = root / "auth"
        self.auth.mkdir(parents=True)
        self.backend = MemoryBackend()
        self.secrets = SecretStore(self.backend)
        credentials = TinyDB(
            path=str(root / "cred.db"),
            storage=EncryptedJSONStorage,
            encryption_key=CREDENTIALS_FILE_KEY,
        )
        accounts = [("+491511111111", "hash-one"), ("+491522222222", "hash-two")]
        for index, (phone, api_hash) in enumerate(accounts):
            flood = (
                (datetime.now() + timedelta(hours=2)).isoformat()
                if flood_first and index == 0
                else ""
            )
            self.backend.set_password(SERVICE, phone, api_hash)
            credentials.table("credentials").insert(
                Document(
                    {
                        "username": "u",
                        "phone": phone,
                        "api_id": "123",
                        "api_hash": "",
                        "api_hash_store": "keyring",
                        "flood_wait": flood,
                    },
                    int(phone),
                )
            )
            (self.auth / f"{phone}.session").write_bytes(b"")
        credentials.close()
        channel = FakeChannel(1001, username="demo")
        for message_id in (1, 2, 3):
            channel.add(make_message(message_id, text=f"post {message_id}"))
        self.channel = channel
        self.clients: list[tuple[str, FakeTelegramClient]] = []
        self.removed = 0
        save_job(
            BackgroundJob(refs=("@demo",), interval_minutes=60, settings={}),
            str(root / "job.json"),
        )

    def factory(self, account: Any, auth_dir: str) -> FakeTelegramClient:
        client = FakeTelegramClient(self.channel)
        self.clients.append((account.phone, client))
        return client

    def run(self, **overrides: Any) -> Any:
        def remove() -> None:
            self.removed += 1

        arguments: dict[str, Any] = {
            "job_path": str(self.root / "job.json"),
            "sqlite_path": str(self.root / "frog.sqlite3"),
            "credentials_path": str(self.root / "cred.db"),
            "auth_dir": str(self.auth),
            "media_dir": str(self.root / "media"),
            "lock_path": str(self.root / "scraper.lock"),
            "state_path": str(self.root / "state.json"),
            "log_path": str(self.root / "background.log"),
            "key_path": str(self.root / "missing.key"),
            "secrets": self.secrets,
            "client_factory": self.factory,
            "remove_task": remove,
            "clock": lambda: T0 + timedelta(hours=1),
        }
        arguments.update(overrides)
        return run_background_cycle(**arguments)

    def db(self) -> Database:
        return Database(self.root / "frog.sqlite3")


def test_background_cycle_collects_with_first_usable_account(tmp_path: Path) -> None:
    install = Install(tmp_path, flood_first=True)
    first = install.run()
    assert first.status == "completed" and first.new_messages == 3
    # Account one is in a flood wait (from the GUI): account two is used.
    assert [phone for phone, _ in install.clients] == ["+491522222222"]
    client = install.clients[0][1]
    assert client.name_lookups == ["@demo"] and not client.is_connected()
    db = install.db()
    try:
        run = (
            db.connection()
            .execute("SELECT config_json, status FROM scrape_runs")
            .fetchone()
        )
        assert json.loads(run["config_json"])["mode"] == "background"
        assert run["status"] == "completed"
        assert (
            db.connection().execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
        )
    finally:
        db.close()

    # Next run: the stored name-ID mapping is used, no username lookup.
    install.channel.add(make_message(4, text="new"))
    second = install.run(clock=lambda: T0 + timedelta(hours=2))
    assert second.new_messages == 1
    assert install.clients[-1][1].name_lookups == []
    log = read_log(str(tmp_path / "background.log"))
    assert len(log) == 2 and "[completed] 1 channel(s), 3 new messages" in log[0]


def test_background_cycle_skips_and_stops(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    install = Install(tmp_path)
    # The GUI is collecting: skipped, nothing happens.
    gui = RunLock(str(tmp_path / "scraper.lock"))
    request.addfinalizer(gui.release)
    assert gui.acquire("FROG window")
    busy = install.run()
    assert busy.status == "skipped" and "FROG window" in busy.message
    assert install.clients == []
    gui.release()

    # Nobody logged in (no session files).
    for session in install.auth.glob("*.session"):
        session.unlink()
    nobody = install.run()
    assert nobody.status == "skipped" and "not logged in" in nobody.message

    # End date passed: the task removes itself and the job file is deleted.
    save_job(
        BackgroundJob(refs=("@demo",), interval_minutes=60, until=date(2026, 3, 1)),
        str(tmp_path / "job.json"),
    )
    ended = install.run(clock=lambda: datetime(2026, 3, 2, 8, 0))
    assert ended.status == "stopped" and install.removed == 1
    assert not (tmp_path / "job.json").exists()
    # No job at all: also removes the task.
    assert install.run().status == "stopped" and install.removed == 2
    assert any(
        "[skipped]" in line for line in read_log(str(tmp_path / "background.log"))
    )
