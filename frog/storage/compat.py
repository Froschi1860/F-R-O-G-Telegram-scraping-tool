"""Legacy FROG v1.0 storage API on top of SQLite.

The Flask views, the exporter and the name-ID mapper keep their existing
behaviour; only the backend changed. Differences to v1.0:

* ``ChannelMeta.last_access()`` is an ISO-8601 UTC string.
* Exported messages carry additional ``frog_*`` provenance fields.
* Exports can optionally be pseudonymised (:class:`ExportPrivacy`); the
  database itself always keeps the original identifiers.
* The ``date`` field is converted from UTC to :data:`EXPORT_TIMEZONE` only
  here, at export time (default ``Europe/Berlin``, as in v1.0).
"""

from __future__ import annotations

import json
import time as _time
from typing import Any

from frog.collection.normalize import RAW_FORMAT_TELETHON
from frog.collection.timeutil import (
    parse_iso,
    parse_legacy_last_access,
    struct_time_to_utc,
    to_timezone_iso,
    to_utc_iso,
    utc_now,
)
from frog.storage import channels as channel_store
from frog.storage.database import Database
from frog.storage.privacy import ExportPrivacy

EXPORT_TIMEZONE = "Europe/Berlin"


class ChannelMeta:
    """Same interface as FROG v1.0's ``ChannelMeta``."""

    def __init__(
        self,
        refs: list[str] | None = None,
        last_msg_id: int = 0,
        accessible: bool = True,
        last_access: str = "",
        channel_users: list[Any] | None = None,
        queried_meta: dict[str, Any] | None = None,
    ) -> None:
        if queried_meta is not None:
            self._refs = list(queried_meta["refs"])
            self._last_msg_id = int(queried_meta["last_msg_id"])
            self._accessible = bool(queried_meta["accessible"])
            self._last_access = str(queried_meta["last_access"])
            self._channel_users = list(queried_meta["channel_users"])
            return
        self._refs = list(refs or [])
        self._last_msg_id = last_msg_id
        self._accessible = accessible
        self._last_access = last_access
        self._channel_users = list(channel_users or [])

    def refs(self) -> list[str]:
        return self._refs.copy()

    def add_ref(self, new_ref: str) -> None:
        if new_ref not in self._refs:
            self._refs.append(new_ref)

    def last_msg_id(self) -> int:
        return self._last_msg_id

    def set_last_msg_id(self, last_msg_id: int) -> None:
        self._last_msg_id = last_msg_id

    def accessible(self) -> bool:
        return self._accessible

    def set_accessible(self) -> None:
        self._accessible = True

    def reset_accessible(self) -> None:
        self._accessible = False

    def last_access(self) -> str:
        return self._last_access

    def set_last_access(self, date: _time.struct_time) -> None:
        self._last_access = to_utc_iso(struct_time_to_utc(date))

    def update_channel_users(self, new_users: list[Any]) -> None:
        self._channel_users = sorted(set(self._channel_users) | set(new_users), key=str)

    def as_dict(self) -> dict[str, Any]:
        return {
            "refs": self._refs.copy(),
            "last_msg_id": self._last_msg_id,
            "accessible": self._accessible,
            "last_access": self._last_access,
            "channel_users": self._channel_users.copy(),
        }


def channel_is_known(db: Database, channel_id: int) -> bool:
    return channel_store.channel_exists(db, channel_id)


def query_meta_data(
    db: Database, channel_id: int, privacy: ExportPrivacy | None = None
) -> ChannelMeta | None:
    record = channel_store.get_channel(db, channel_id)
    if record is None:
        return None
    privacy = privacy or ExportPrivacy.disabled()
    users = [
        privacy.user(row[0])
        for row in db.connection().execute(
            "SELECT DISTINCT sender_peer_id FROM messages WHERE channel_id = ? "
            "AND sender_type = 'user' AND sender_peer_id IS NOT NULL "
            "ORDER BY sender_peer_id",
            (channel_id,),
        )
    ]
    return ChannelMeta(
        refs=list(record.refs),
        last_msg_id=record.last_msg_id,
        accessible=record.accessible,
        last_access=record.last_access_at or record.legacy_last_access or "",
        channel_users=users,
    )


def _parse_access(value: str) -> str | None:
    if not value:
        return None
    try:
        return to_utc_iso(parse_iso(value))
    except ValueError:
        legacy = parse_legacy_last_access(value)
        return to_utc_iso(legacy) if legacy is not None else None


def save_meta_data(db: Database, channel_id: int, meta: ChannelMeta) -> None:
    now = utc_now()
    with db.transaction() as conn:
        channel_store.ensure_channel(db, channel_id, now)
        channel_store.set_accessible(
            db, channel_id, meta.accessible(), now, reason="name_id_lookup"
        )
        conn.execute(
            "UPDATE channels SET last_msg_id = ?, "
            "last_access_at = COALESCE(?, last_access_at) WHERE channel_id = ?",
            (meta.last_msg_id(), _parse_access(meta.last_access()), channel_id),
        )
        for ref in meta.refs():
            channel_store.add_ref(db, channel_id, ref, now)


def include_type_in_msg_headers(msg: dict[str, Any]) -> dict[str, Any]:
    """FROG v1.0 export convention: nested ``_`` keys become ``type``."""
    out: dict[str, Any] = {}
    for key, value in msg.items():
        if isinstance(value, dict):
            out[key] = include_type_in_msg_headers(value)
            continue
        out["type" if key == "_" else key] = value
    return out


def _legacy_message(row: Any, privacy: ExportPrivacy) -> dict[str, Any]:
    raw: dict[str, Any] = privacy.raw(json.loads(row["raw_json"]))
    if raw.get("_frog_erased"):
        # Raw JSON removed by a retention action: structured fields only.
        raw = {
            "_": "Message",
            "id": int(row["message_id"]),
            "message": row["text"],
            "frog_raw_json_erased": True,
        }
    if row["raw_format"] == RAW_FORMAT_TELETHON:
        raw = include_type_in_msg_headers(raw)
    raw["date"] = to_timezone_iso(row["date_utc"], EXPORT_TIMEZONE)
    raw["frog_first_seen_at"] = row["first_seen_at"]
    raw["frog_last_seen_at"] = row["last_seen_at"]
    raw["frog_deleted_detected_at"] = row["deleted_detected_at"]
    raw["frog_version"] = int(row["current_version"])
    return raw


def _message_rows(db: Database, channel_id: int) -> list[Any]:
    return (
        db.connection()
        .execute(
            "SELECT m.message_id, m.date_utc, m.first_seen_at, m.last_seen_at, "
            "m.deleted_detected_at, m.current_version, m.text, v.raw_json, "
            "v.raw_format "
            "FROM messages AS m JOIN message_versions AS v "
            "ON v.channel_id = m.channel_id AND v.message_id = m.message_id "
            "AND v.version = m.current_version "
            "WHERE m.channel_id = ? ORDER BY m.message_id",
            (channel_id,),
        )
        .fetchall()
    )


def query_msgs(
    db: Database, channel_id: int, privacy: ExportPrivacy | None = None
) -> dict[str, dict[str, Any]] | None:
    if not channel_store.channel_exists(db, channel_id):
        return None
    privacy = privacy or ExportPrivacy.disabled()
    return {
        str(row["message_id"]): _legacy_message(row, privacy)
        for row in _message_rows(db, channel_id)
    }


def query_msgs_as_list(
    db: Database, channel_id: int, privacy: ExportPrivacy | None = None
) -> list[dict[str, Any]] | None:
    if not channel_store.channel_exists(db, channel_id):
        return None
    privacy = privacy or ExportPrivacy.disabled()
    return [_legacy_message(row, privacy) for row in _message_rows(db, channel_id)]


def delete_msgs(db: Database, channel_id: int) -> bool:
    return channel_store.delete_messages(db, channel_id)


def delete_channel(db: Database, channel_id: int) -> bool:
    return channel_store.delete_channel(db, channel_id)


# Name-ID map -----------------------------------------------------------------


class NameIdMap:
    """Same interface as FROG v1.0's ``NameIdMap``."""

    def __init__(self, channel_ref: str, channel_id: int | None = None) -> None:
        self._channel_ref = channel_ref
        self._channel_id = channel_id

    def channel_ref(self) -> str:
        return self._channel_ref

    def channel_id(self) -> int | None:
        return self._channel_id


def query_name_id_mapping(db: Database, channel_ref: str) -> NameIdMap | None:
    channel_id = channel_store.get_mapping(db, channel_ref)
    return None if channel_id is None else NameIdMap(channel_ref, channel_id)


def save_name_id_mapping(db: Database, mapping: NameIdMap) -> None:
    channel_id = mapping.channel_id()
    if channel_id is None:
        raise ValueError("a name-ID mapping needs a channel ID")
    channel_store.save_mapping(db, mapping.channel_ref(), channel_id, utc_now())


def delete_mappings_by_id(db: Database, channel_id: int) -> bool:
    return channel_store.delete_mappings(db, channel_id) > 0


def query_all_mappings_sorted_by_ref(db: Database) -> list[dict[str, Any]]:
    return [
        {"channel_ref": ref, "channel_id": channel_id}
        for ref, channel_id in channel_store.all_mappings(db)
    ]
