from __future__ import annotations

import csv
import json
from datetime import timedelta
from pathlib import Path

import pytest
from telethon.tl import types

from frog.collection.normalize import RAW_FORMAT_TELETHON, normalize_message
from frog.storage import channels, compat
from frog.storage.database import Database, MigrationError
from frog.storage.dataset_export import TABLES, export_dataset
from frog.storage.messages import record_observations
from frog.storage.privacy import (
    EXPLANATION,
    NOT_PSEUDONYMIZED,
    ExportPrivacy,
    ExportPrivacyError,
    explanation_markdown,
)
from tests.fakes import T0, Clock, make_message

CHANNEL = 1001
SENDER = 987654321
MENTIONED = 424242
FORWARD_USER = 555666777
PHONE = "+491701234567"


@pytest.fixture
def populated(db: Database, run_id: str) -> Database:
    text = "Hello @publicchan and Max"
    messages = [
        make_message(
            1,
            text=text,
            from_user=SENDER,
            views=10,
            entities=[
                types.MessageEntityMention(offset=6, length=11),
                types.MessageEntityMentionName(offset=22, length=3, user_id=MENTIONED),
            ],
        ),
        make_message(
            2,
            text="hidden forward",
            fwd_from=types.MessageFwdHeader(date=T0, from_name="Jane Doe"),
        ),
        make_message(
            3,
            text="user forward",
            fwd_from=types.MessageFwdHeader(
                date=T0, from_id=types.PeerUser(FORWARD_USER)
            ),
        ),
        make_message(
            4,
            text="contact",
            media=types.MessageMediaContact(
                phone_number=PHONE,
                first_name="Erika",
                last_name="Muster",
                vcard="BEGIN:VCARD",
                user_id=SENDER,
            ),
        ),
        make_message(
            5,
            text="channel forward",
            post_author="Editor Name",
            fwd_from=types.MessageFwdHeader(
                date=T0, from_id=types.PeerChannel(2002), channel_post=9
            ),
        ),
    ]
    channels.ensure_channel(db, CHANNEL, T0)
    channels.add_ref(db, CHANNEL, "@testchannel", T0)
    record_observations(
        db,
        CHANNEL,
        [
            normalize_message(m.to_dict(), raw_format=RAW_FORMAT_TELETHON)
            for m in messages
        ],
        run_id=run_id,
        observed_at=T0 + timedelta(hours=1),
    )
    return db


def _privacy(
    tmp_path: Path, pseudonymize: bool, key_mode: str | None = "project"
) -> ExportPrivacy:
    return ExportPrivacy.from_options(
        pseudonymize=pseudonymize,
        key_mode=key_mode,
        project_key_path=tmp_path / "pseudonymization.key",
    )


def _read(folder: Path, table: str) -> list[dict[str, str]]:
    with (folder / f"{table}.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _all_text(folder: Path) -> str:
    return "\n".join(
        path.read_text(encoding="utf-8") for path in folder.rglob("*") if path.is_file()
    )


def test_options(tmp_path: Path) -> None:
    disabled = _privacy(tmp_path, False)
    assert not disabled.enabled and disabled.file_suffix == ""
    assert disabled.manifest() == {
        "pseudonymized": False,
        "note": "Original Telegram identifiers (no pseudonymisation).",
    }
    assert disabled.user(5) == 5
    project_a = _privacy(tmp_path, True)
    project_b = _privacy(tmp_path, True)
    assert project_a.user(5) == project_b.user(5)
    assert (
        project_a.manifest()["key_fingerprint"]
        == project_b.manifest()["key_fingerprint"]
    )
    one_a = _privacy(tmp_path, True, "one_time")
    one_b = _privacy(tmp_path, True, "one_time")
    assert one_a.user(5) != one_b.user(5) != project_a.user(5)
    assert one_a.manifest()["key_fingerprint"] is None
    assert _privacy(tmp_path, True, None).key_mode == "project"
    with pytest.raises(ExportPrivacyError):
        _privacy(tmp_path, True, "weak")


def test_dataset_export_without_pseudonymisation(
    populated: Database, tmp_path: Path
) -> None:
    report = export_dataset(
        populated,
        tmp_path,
        _privacy(tmp_path, False),
        clock=Clock(T0 + timedelta(days=1)),
    )
    assert report.path.name == "frog_dataset_20260302T120000Z"
    assert {p.name for p in report.path.iterdir()} == (
        {f"{spec.name}.csv" for spec in TABLES if not spec.only_with_reconstructions}
        | {
            "quality_channels.csv",
            "manifest.json",
            "README.md",
            "load_frog.R",
            "load_frog.py",
            "recipes",
        }
    )
    messages = _read(report.path, "messages")
    assert messages[0]["sender_peer_id"] == str(SENDER)
    assert report.row_counts["messages"] == 5
    manifest = json.loads((report.path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["privacy"]["pseudonymized"] is False
    assert "Not pseudonymised" in (report.path / "README.md").read_text(
        encoding="utf-8"
    )


def test_pseudonymised_dataset_export(populated: Database, tmp_path: Path) -> None:
    privacy = _privacy(tmp_path, True)
    report = export_dataset(populated, tmp_path, privacy, clock=Clock(T0))
    folder = report.path
    assert folder.name.endswith("_pseudonymized")
    everything = _all_text(folder)
    for secret in (
        str(SENDER),
        str(MENTIONED),
        str(FORWARD_USER),
        PHONE,
        "Jane Doe",
        "Erika",
        "BEGIN:VCARD",
    ):
        assert secret not in everything, secret

    messages = {row["message_id"]: row for row in _read(folder, "messages")}
    assert messages["1"]["sender_peer_id"] == privacy.user(SENDER)
    assert messages["1"]["text"] == "Hello @publicchan and Max", "texts are not changed"
    assert messages["5"]["post_author"] == "Editor Name"
    assert messages["1"]["channel_id"] == str(CHANNEL)

    mentions = _read(folder, "message_mentions")
    assert [(m["username"], m["user_id"]) for m in mentions] == [
        ("publicchan", ""),
        ("", privacy.user(MENTIONED)),
    ]

    forwards = {row["message_id"]: row for row in _read(folder, "message_forwards")}
    assert forwards["2"]["from_name"] == privacy.hidden_name("Jane Doe")
    assert forwards["3"]["from_peer_id"] == privacy.user(FORWARD_USER)
    assert forwards["5"]["from_peer_id"] == "2002", "channel IDs are kept"

    raw = json.loads(_read(folder, "message_versions")[3]["raw_json"])
    assert raw["media"]["phone_number"] is None
    assert raw["media"]["user_id"] == privacy.user(SENDER)

    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["privacy"]["key_mode"] == "project"
    assert manifest["privacy"]["not_pseudonymized"] == list(NOT_PSEUDONYMIZED)
    readme = (folder / "README.md").read_text(encoding="utf-8")
    assert "## What is NOT changed" in readme and "project key" in readme


def test_database_keeps_original_identifiers_after_export(
    populated: Database, tmp_path: Path
) -> None:
    export_dataset(populated, tmp_path, _privacy(tmp_path, True), clock=Clock(T0))
    assert (
        populated.connection()
        .execute("SELECT sender_peer_id FROM messages WHERE message_id = 1")
        .fetchone()[0]
        == SENDER
    )


def test_project_key_exports_are_linkable_one_time_exports_are_not(
    populated: Database, tmp_path: Path
) -> None:
    def sender(privacy: ExportPrivacy) -> str:
        folder = export_dataset(populated, tmp_path, privacy, clock=Clock(T0)).path
        return _read(folder, "messages")[0]["sender_peer_id"]

    assert sender(_privacy(tmp_path, True)) == sender(_privacy(tmp_path, True))
    assert sender(_privacy(tmp_path, True, "one_time")) != sender(
        _privacy(tmp_path, True, "one_time")
    )
    folders = sorted(
        p.name for p in tmp_path.iterdir() if p.name.startswith("frog_dataset")
    )
    assert len(folders) == 4 and len(set(folders)) == 4


def test_compat_exports_follow_the_option(populated: Database, tmp_path: Path) -> None:
    privacy = _privacy(tmp_path, True)
    plain = compat.query_msgs(populated, CHANNEL)
    pseudo = compat.query_msgs(populated, CHANNEL, privacy)
    assert plain is not None and pseudo is not None
    assert plain["1"]["from_id"]["user_id"] == SENDER
    assert pseudo["1"]["from_id"]["user_id"] == privacy.user(SENDER)
    assert pseudo["1"]["from_id"]["type"] == "PeerUser"
    meta_plain = compat.query_meta_data(populated, CHANNEL)
    meta_pseudo = compat.query_meta_data(populated, CHANNEL, privacy)
    assert meta_plain is not None and meta_pseudo is not None
    assert meta_plain.as_dict()["channel_users"] == [SENDER]
    assert meta_pseudo.as_dict()["channel_users"] == [privacy.user(SENDER)]


def test_missing_output_directory(populated: Database, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        export_dataset(populated, tmp_path / "missing", _privacy(tmp_path, False))


def test_explanation_is_complete() -> None:
    text = explanation_markdown()
    for item in NOT_PSEUDONYMIZED:
        assert item[1:] in text
    titles = [section.title for section in EXPLANATION]
    assert "What is NOT changed" in titles and "Key option: one-time key" in titles


def test_prerelease_database_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    db = Database(path)
    db.connection().execute("ALTER TABLE messages ADD COLUMN sender_user_key TEXT")
    db.close()
    with pytest.raises(MigrationError, match="pre-release"):
        Database(path)
