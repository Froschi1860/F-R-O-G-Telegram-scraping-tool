from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from frog.collection.pseudonymize import (
    PseudonymizationKeyError,
    Pseudonymizer,
    is_pseudonym,
)
from frog.storage.database import Database
from frog.storage.settings import ensure_pseudonymization


def test_pseudonyms_are_deterministic_and_key_dependent() -> None:
    first = Pseudonymizer(b"a" * 32)
    second = Pseudonymizer(b"b" * 32)
    assert first.user(42) == first.user(42)
    assert first.user(42) != first.user(43)
    assert first.user(42) != second.user(42)
    assert is_pseudonym(first.user(42))
    assert first.user(42).startswith("u_") and len(first.user(42)) == 22


def test_short_keys_are_rejected() -> None:
    with pytest.raises(PseudonymizationKeyError):
        Pseudonymizer(b"short")


def test_key_file_is_created_once_and_reloaded(tmp_path: Path) -> None:
    key_path = tmp_path / "sub" / "pseudonymization.key"
    created = Pseudonymizer.load_or_create(key_path)
    reloaded = Pseudonymizer.load_or_create(key_path)
    assert created.fingerprint == reloaded.fingerprint
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600


def test_invalid_key_file(tmp_path: Path) -> None:
    key_path = tmp_path / "bad.key"
    key_path.write_text("not-hex", encoding="ascii")
    with pytest.raises(PseudonymizationKeyError):
        Pseudonymizer.load_or_create(key_path)


def test_scrub_replaces_user_identifiers_everywhere() -> None:
    p = Pseudonymizer(b"k" * 32)
    raw = {
        "_": "Message",
        "from_id": {"_": "PeerUser", "user_id": 7},
        "peer_id": {"_": "PeerChannel", "channel_id": 99},
        "entities": [
            {"_": "MessageEntityMentionName", "offset": 0, "length": 3, "user_id": 8}
        ],
        "action": {"_": "MessageActionChatAddUser", "users": [1, 2]},
        "media": {
            "_": "MessageMediaContact",
            "phone_number": "+49123",
            "first_name": "Max",
            "last_name": "Muster",
            "vcard": "BEGIN:VCARD",
            "user_id": 9,
        },
        "fwd_from": {"_": "MessageFwdHeader", "from_id": None, "from_name": "Jane Doe"},
        "views": 10,
        "via_bot_id": 555,
    }
    out = p.scrub(raw)
    assert out["from_id"]["user_id"] == p.user(7)
    assert out["peer_id"]["channel_id"] == 99
    assert out["entities"][0]["user_id"] == p.user(8)
    assert out["action"]["users"] == [p.user(1), p.user(2)]
    assert out["media"]["phone_number"] is None
    assert out["media"]["first_name"] is None and out["media"]["vcard"] is None
    assert out["media"]["user_id"] == p.user(9)
    assert out["fwd_from"]["from_name"] == p.name("jane   DOE")
    assert out["views"] == 10 and out["via_bot_id"] == 555
    assert raw["from_id"]["user_id"] == 7, "input must not be mutated"
    assert p.scrub(out) == out, "scrub must be idempotent"


def test_public_forward_names_are_kept() -> None:
    p = Pseudonymizer(b"k" * 32)
    header = {
        "_": "MessageFwdHeader",
        "from_id": {"_": "PeerChannel", "channel_id": 5},
        "from_name": "Public Channel",
    }
    assert p.scrub(header)["from_name"] == "Public Channel"


def test_legacy_type_keys_are_recognised() -> None:
    p = Pseudonymizer(b"k" * 32)
    legacy = {"type": "MessageFwdHeader", "from_id": None, "from_name": "Hidden Person"}
    assert p.scrub(legacy)["from_name"] == p.name("Hidden Person")


def test_database_is_bound_to_one_key(tmp_path: Path) -> None:
    db = Database(tmp_path / "frog.sqlite3")
    try:
        ensure_pseudonymization(db, Pseudonymizer(b"a" * 32))
        ensure_pseudonymization(db, Pseudonymizer(b"a" * 32))
        with pytest.raises(PseudonymizationKeyError):
            ensure_pseudonymization(db, Pseudonymizer(b"b" * 32))
    finally:
        db.close()
