"""Profiles of users, groups and channels that appear in collected messages.

Telethon attaches the entities Telegram delivers with every message batch
(sender, forward origin, bot, linked discussion group, users in service
messages, the channel itself). FROG turns them into :class:`PeerProfile`
records without any additional API request, so collecting profiles causes
no extra load and no extra flood-wait risk.

Measurement notes (see ``docs/baustein-1.md``):

* ``profile_hash`` covers the descriptive profile (names, usernames, flags,
  restrictions, profile photo). Volatile values (online status, member
  counts, bot user counts, boost level) are stored as current values but do
  not create new versions.
* Telegram sometimes sends *min* profiles with incomplete fields. A min
  profile never overwrites a full one (``is_min``).
* Users mentioned only via a text mention, without appearing as sender or
  forward origin, are not attached by Telegram and therefore get no profile.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from frog.collection.normalize import canonical_json, tl_kind, to_jsonable
from frog.collection.timeutil import coerce_utc_iso

_DROP_KEYS = frozenset({"access_hash", "file_reference", "stripped_thumb"})
_STATUS_KINDS = {
    "UserStatusOnline": "online",
    "UserStatusOffline": "offline",
    "UserStatusRecently": "recently",
    "UserStatusLastWeek": "last_week",
    "UserStatusLastMonth": "last_month",
    "UserStatusEmpty": "long_ago",
}
# Values that change without any change of the profile itself.
VOLATILE_FIELDS = frozenset(
    {
        "is_min",
        "status_kind",
        "last_online_utc",
        "participants_count",
        "bot_active_users",
        "boost_level",
        "profile_hash",
        "raw_json",
    }
)


@dataclass(frozen=True)
class PeerProfile:
    peer_type: str  # 'user' | 'chat' | 'channel'
    peer_id: int
    is_min: bool
    username: str | None = None
    usernames_json: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    title: str | None = None
    phone: str | None = None
    is_bot: bool | None = None
    is_verified: bool | None = None
    is_premium: bool | None = None
    is_scam: bool | None = None
    is_fake: bool | None = None
    is_deleted: bool | None = None
    is_restricted: bool | None = None
    is_support: bool | None = None
    is_forbidden: bool | None = None
    restriction_json: str | None = None
    has_photo: bool | None = None
    photo_id: int | None = None
    lang_code: str | None = None
    is_broadcast: bool | None = None
    is_megagroup: bool | None = None
    is_gigagroup: bool | None = None
    is_forum: bool | None = None
    has_signatures: bool | None = None
    has_linked_chat: bool | None = None
    has_geo: bool | None = None
    noforwards: bool | None = None
    join_to_send: bool | None = None
    join_request: bool | None = None
    is_deactivated: bool | None = None
    date_utc: str | None = None
    participants_count: int | None = None
    bot_active_users: int | None = None
    boost_level: int | None = None
    status_kind: str | None = None
    last_online_utc: str | None = None
    profile_hash: str = ""
    raw_json: str = ""

    def descriptive(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if k not in VOLATILE_FIELDS}


DESCRIPTIVE_COLUMNS: tuple[str, ...] = tuple(
    name
    for name in PeerProfile.__dataclass_fields__
    if name not in VOLATILE_FIELDS and name not in ("peer_type", "peer_id")
)
VOLATILE_COLUMNS: tuple[str, ...] = (
    "is_min",
    "participants_count",
    "bot_active_users",
    "boost_level",
    "status_kind",
    "last_online_utc",
)


def _strip(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _strip(v) for k, v in value.items() if k not in _DROP_KEYS}
    if isinstance(value, list):
        return [_strip(item) for item in value]
    return value


def _flag(data: Mapping[str, Any], key: str) -> bool | None:
    value = data.get(key)
    return None if value is None else bool(value)


def _text(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value else None


def _int(data: Mapping[str, Any], key: str) -> int | None:
    value = data.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _photo(data: Mapping[str, Any]) -> tuple[bool | None, int | None]:
    photo = data.get("photo")
    if not isinstance(photo, Mapping):
        return (None, None) if "photo" not in data else (False, None)
    photo_id = photo.get("photo_id")
    if isinstance(photo_id, int):
        return True, photo_id
    return False, None


def _usernames(data: Mapping[str, Any]) -> str | None:
    names = sorted(
        str(entry.get("username"))
        for entry in data.get("usernames") or []
        if isinstance(entry, Mapping)
        and entry.get("username")
        and entry.get("active", True)
    )
    return canonical_json(names) if names else None


def _restrictions(data: Mapping[str, Any]) -> str | None:
    reasons = [
        {
            "platform": r.get("platform"),
            "reason": r.get("reason"),
            "text": r.get("text"),
        }
        for r in data.get("restriction_reason") or []
        if isinstance(r, Mapping)
    ]
    reasons.sort(key=canonical_json)
    return canonical_json(reasons) if reasons else None


def _status(data: Mapping[str, Any]) -> tuple[str | None, str | None]:
    status = data.get("status")
    if not isinstance(status, Mapping):
        return None, None
    kind = _STATUS_KINDS.get(tl_kind(status) or "")
    if kind == "offline":
        return kind, coerce_utc_iso(status.get("was_online"))
    return kind, None


def _finish(profile: dict[str, Any], data: Mapping[str, Any]) -> PeerProfile:
    draft = PeerProfile(**profile)
    digest = hashlib.sha256(canonical_json(draft.descriptive()).encode()).hexdigest()
    return PeerProfile(
        **{**profile, "profile_hash": digest, "raw_json": canonical_json(data)}
    )


def profile_from_entity(entity: Any) -> PeerProfile | None:
    """Build a profile from a Telethon ``User``/``Channel``/``Chat`` (object or dict)."""
    raw = entity.to_dict() if hasattr(entity, "to_dict") else entity
    if not isinstance(raw, Mapping):
        return None
    data = _strip(to_jsonable(raw))
    kind = tl_kind(data)
    peer_id = _int(data, "id")
    if peer_id is None:
        return None
    has_photo, photo_id = _photo(data)
    common: dict[str, Any] = {
        "peer_id": peer_id,
        "is_min": bool(data.get("min")),
        "has_photo": has_photo,
        "photo_id": photo_id,
        "restriction_json": _restrictions(data),
    }
    if kind == "User":
        status_kind, last_online = _status(data)
        profile = {
            **common,
            "peer_type": "user",
            "username": _text(data, "username"),
            "usernames_json": _usernames(data),
            "first_name": _text(data, "first_name"),
            "last_name": _text(data, "last_name"),
            "phone": _text(data, "phone"),
            "is_bot": _flag(data, "bot"),
            "is_verified": _flag(data, "verified"),
            "is_premium": _flag(data, "premium"),
            "is_scam": _flag(data, "scam"),
            "is_fake": _flag(data, "fake"),
            "is_deleted": _flag(data, "deleted"),
            "is_restricted": _flag(data, "restricted"),
            "is_support": _flag(data, "support"),
            "lang_code": _text(data, "lang_code"),
            "bot_active_users": _int(data, "bot_active_users"),
            "status_kind": status_kind,
            "last_online_utc": last_online,
        }
        return _finish(profile, data)
    if kind in ("Channel", "ChannelForbidden"):
        profile = {
            **common,
            "peer_type": "channel",
            "title": _text(data, "title"),
            "username": _text(data, "username"),
            "usernames_json": _usernames(data),
            "is_forbidden": kind == "ChannelForbidden",
            "is_verified": _flag(data, "verified"),
            "is_scam": _flag(data, "scam"),
            "is_fake": _flag(data, "fake"),
            "is_restricted": _flag(data, "restricted"),
            "is_broadcast": _flag(data, "broadcast"),
            "is_megagroup": _flag(data, "megagroup"),
            "is_gigagroup": _flag(data, "gigagroup"),
            "is_forum": _flag(data, "forum"),
            "has_signatures": _flag(data, "signatures"),
            "has_linked_chat": _flag(data, "has_link"),
            "has_geo": _flag(data, "has_geo"),
            "noforwards": _flag(data, "noforwards"),
            "join_to_send": _flag(data, "join_to_send"),
            "join_request": _flag(data, "join_request"),
            "date_utc": coerce_utc_iso(data.get("date")),
            "participants_count": _int(data, "participants_count"),
            "boost_level": _int(data, "level"),
        }
        return _finish(profile, data)
    if kind in ("Chat", "ChatForbidden"):
        profile = {
            **common,
            "peer_type": "chat",
            "title": _text(data, "title"),
            "is_forbidden": kind == "ChatForbidden",
            "is_deactivated": _flag(data, "deactivated"),
            "noforwards": _flag(data, "noforwards"),
            "date_utc": coerce_utc_iso(data.get("date")),
            "participants_count": _int(data, "participants_count"),
        }
        return _finish(profile, data)
    return None


def _attached_entities(message: Any) -> Iterable[Any]:
    """Entities Telethon attached to a message (no network access)."""
    for attribute in ("sender", "chat", "via_bot", "reply_to_chat", "reply_to_sender"):
        try:
            yield getattr(message, attribute, None)
        except AttributeError:
            continue
    forward = getattr(message, "forward", None)
    if forward is not None:
        yield getattr(forward, "sender", None)
        yield getattr(forward, "chat", None)
    yield from getattr(message, "action_entities", None) or []
    yield getattr(message, "_linked_chat", None)


def profiles_from_messages(messages: Iterable[Any]) -> list[PeerProfile]:
    """Unique profiles attached to a batch; full profiles win over min ones."""
    found: dict[tuple[str, int], PeerProfile] = {}
    for message in messages:
        if message is None:
            continue
        for entity in _attached_entities(message):
            if entity is None:
                continue
            profile = profile_from_entity(entity)
            if profile is None:
                continue
            key = (profile.peer_type, profile.peer_id)
            current = found.get(key)
            if current is None or (current.is_min and not profile.is_min):
                found[key] = profile
    return list(found.values())
