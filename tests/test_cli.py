from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from frog import cli
from frog.storage.database import Database
from tests.fakes import (
    FakeChannel,
    FakeTelegramClient,
    legacy_message_dict,
    make_message,
)


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> FakeTelegramClient:
    channel = FakeChannel(1001, username="demochannel")
    for message_id in (1, 2, 3):
        channel.add(make_message(message_id, text=f"post {message_id}"))
    client = FakeTelegramClient(channel)
    created: dict[str, Any] = {}

    def factory(session: str, api_id: int, api_hash: str) -> FakeTelegramClient:
        created.update(session=session, api_id=api_id, api_hash=api_hash)
        return client

    monkeypatch.setattr(cli, "CLIENT_FACTORY", factory)
    client.created = created  # type: ignore[attr-defined]
    return client


def test_monitor_one_cycle(
    tmp_path: Path, fake_client: FakeTelegramClient, capsys: pytest.CaptureFixture[str]
) -> None:
    refs = tmp_path / "channels.txt"
    refs.write_text("@demochannel\n@unknownchannel\n", encoding="utf-8")
    db_path = tmp_path / "frog.sqlite3"
    code = cli.main(
        [
            "monitor",
            "--db",
            str(db_path),
            "--session",
            str(tmp_path / "s"),
            "--api-id",
            "123",
            "--api-hash",
            "abc",
            "--channels",
            str(refs),
            "--cycles",
            "1",
            "--recheck-hours",
            "2,12",
            "--key",
            str(tmp_path / "k.key"),
            "--comments",
            "--comments-max-posts",
            "25",
        ]
    )
    out = capsys.readouterr()
    assert code == 0
    assert "3 new messages" in out.out
    assert "cannot resolve '@unknownchannel'" in out.err
    assert fake_client.started and fake_client.disconnected
    assert fake_client.created["api_id"] == 123  # type: ignore[attr-defined]
    db = Database(db_path)
    try:
        run = (
            db.connection()
            .execute("SELECT config_json, accounts_json FROM scrape_runs")
            .fetchone()
        )
        config = json.loads(run[0])
        assert (config["mode"], config["recheck_hours"]) == ("monitor", [2.0, 12.0])
        assert (config["collect_comments"], config["comments_max_posts"]) == (True, 25)
        assert config["collect_channel_stats"] is True
        assert (
            db.connection()
            .execute("SELECT COUNT(*) FROM channel_snapshots")
            .fetchone()[0]
            == 1
        )
        assert json.loads(run[1])[0].startswith("a_")
        assert (
            db.connection()
            .execute(
                "SELECT channel_id FROM name_id_map WHERE channel_ref = '@demochannel'"
            )
            .fetchone()[0]
            == 1001
        )
    finally:
        db.close()


def test_monitor_requires_api_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FROG_API_ID", raising=False)
    monkeypatch.delenv("FROG_API_HASH", raising=False)
    code = cli.main(
        [
            "monitor",
            "--db",
            str(tmp_path / "x.sqlite3"),
            "--session",
            "s",
            "--channels",
            "@x",
        ]
    )
    assert code == 2
    assert "FROG_API_ID" in capsys.readouterr().err


def test_export_quality_methods_and_import(
    tmp_path: Path, fake_client: FakeTelegramClient, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "frog.sqlite3"
    cli.main(
        [
            "monitor",
            "--db",
            str(db_path),
            "--session",
            "s",
            "--api-id",
            "1",
            "--api-hash",
            "h",
            "--channels",
            "@demochannel",
            "--cycles",
            "1",
            "--key",
            str(tmp_path / "k.key"),
        ]
    )
    capsys.readouterr()

    assert (
        cli.main(
            [
                "export",
                "--db",
                str(db_path),
                "--out",
                str(tmp_path / "out"),
                "--pseudonymize",
                "--key-mode",
                "one_time",
            ]
        )
        == 0
    )
    assert "Exported" in capsys.readouterr().out
    folders = list((tmp_path / "out").iterdir())
    assert len(folders) == 1 and folders[0].name.endswith("_pseudonymized")

    quality_csv = tmp_path / "quality.csv"
    assert cli.main(["quality", "--db", str(db_path), "--csv", str(quality_csv)]) == 0
    assert "id_coverage" in quality_csv.read_text(encoding="utf-8")

    db = Database(db_path)
    run_id = db.connection().execute("SELECT run_id FROM scrape_runs").fetchone()[0]
    db.close()
    assert cli.main(["methods", "--db", str(db_path), "--run", run_id]) == 0
    assert "Data were collected with F-R-O-G" in capsys.readouterr().out

    legacy = tmp_path / "f-r-o-g_data.db"
    legacy.write_text(
        json.dumps(
            {
                "channels": {
                    "7": {
                        "meta": {
                            "refs": ["@seven"],
                            "last_msg_id": 1,
                            "accessible": True,
                            "last_access": "2026-03-02 10:00:00 CET+0100",
                        },
                        "msgs": {
                            "1": legacy_message_dict(make_message(1, channel_id=7))
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["import-legacy", str(legacy), "--db", str(db_path)]) == 0
    assert "Imported 1 messages from 1 channels." in capsys.readouterr().out
