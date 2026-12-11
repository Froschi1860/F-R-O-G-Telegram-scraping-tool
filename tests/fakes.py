"""Test doubles: a fake Telethon client serving real Telethon TL objects."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from types import SimpleNamespace

from telethon import utils
from telethon._updates import EntityCache
from telethon.errors import ChannelInvalidError, ChannelPrivateError, FloodWaitError
from telethon.tl import types

UTC = timezone.utc
T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def make_message(
    message_id: int,
    *,
    channel_id: int = 1001,
    date: datetime | None = None,
    text: str = "",
    views: int | None = None,
    forwards: int | None = None,
    replies: int | None = None,
    reactions: Sequence[tuple[str, int]] = (),
    entities: Sequence[Any] | None = None,
    fwd_from: types.MessageFwdHeader | None = None,
    reply_to: types.MessageReplyHeader | None = None,
    media: Any = None,
    reply_markup: Any = None,
    from_user: int | None = None,
    edit_date: datetime | None = None,
    restriction: Sequence[tuple[str, str, str]] = (),
    ttl_period: int | None = None,
    replies_channel_id: int | None = None,
    post_author: str | None = None,
) -> types.Message:
    """Build a real ``telethon.tl.types.Message``."""
    return types.Message(
        id=message_id,
        peer_id=types.PeerChannel(channel_id),
        date=date or T0 + timedelta(minutes=message_id),
        message=text,
        post=True,
        from_id=types.PeerUser(from_user) if from_user is not None else None,
        fwd_from=fwd_from,
        reply_to=reply_to,
        media=media,
        reply_markup=reply_markup,
        entities=list(entities or []),
        views=views,
        forwards=forwards,
        replies=(
            types.MessageReplies(
                replies=replies,
                replies_pts=1,
                comments=True,
                channel_id=replies_channel_id,
            )
            if replies is not None
            else None
        ),
        edit_date=edit_date,
        post_author=post_author,
        ttl_period=ttl_period,
        reactions=(
            types.MessageReactions(
                results=[
                    types.ReactionCount(
                        reaction=types.ReactionEmoji(emoji), count=count
                    )
                    for emoji, count in reactions
                ]
            )
            if reactions
            else None
        ),
        restriction_reason=[
            types.RestrictionReason(platform=p, reason=r, text=t)
            for p, r, t in restriction
        ],
    )


@dataclass
class FakeChannel:
    channel_id: int
    username: str | None = "testchannel"
    title: str = "Test Channel"
    messages: dict[int, Any] = field(default_factory=dict)
    private: bool = False
    missing: bool = False  # channel deleted / not found
    flood_wait: int | None = None
    # Bytes returned by download_media per message ID (None -> unavailable)
    files: dict[int, bytes] = field(default_factory=dict)
    failing_downloads: set[int] = field(default_factory=set)
    # Users/channels Telegram delivers alongside the messages (response "users"/"chats").
    entities: list[Any] = field(default_factory=list)

    def add(self, message: Any) -> None:
        self.messages[message.id] = message

    def entity(self) -> types.Channel:
        return types.Channel(
            id=self.channel_id,
            title=self.title,
            photo=types.ChatPhotoEmpty(),
            date=T0,
            broadcast=True,
            username=self.username,
        )


class FakeTelegramClient:
    """Implements ``get_entity``/``get_messages`` with Telethon's semantics."""

    def __init__(self, *channels: FakeChannel, phone: str | None = "491510000") -> None:
        self.channels = {channel.channel_id: channel for channel in channels}
        self.calls: list[dict[str, Any]] = []
        self.downloads: list[int] = []
        self.phone = phone
        self.started = False
        self.disconnected = False

    async def start(self) -> None:
        self.started = True

    async def disconnect(self) -> None:
        self.disconnected = True

    async def get_me(self) -> Any:
        return SimpleNamespace(phone=self.phone)

    def _channel(self, entity: Any) -> FakeChannel:
        if isinstance(entity, str):
            name = entity.lstrip("@").split("/")[-1].lower()
            matches = [c for c in self.channels.values() if (c.username or "") == name]
            if not matches:
                raise ValueError(f'No user has "{entity}" as username')
            channel = matches[0]
        else:
            channel_id = entity if isinstance(entity, int) else entity.id
            channel = self.channels[channel_id]
        if channel.missing:
            raise ChannelInvalidError(request=None)
        if channel.private:
            raise ChannelPrivateError(request=None)
        if channel.flood_wait is not None:
            raise FloodWaitError(request=None, capture=channel.flood_wait)
        return channel

    async def get_entity(self, entity: Any) -> types.Channel:
        return self._channel(entity).entity()

    async def download_media(self, message: Any, file: Any = None) -> bytes | None:
        channel_id = message.peer_id.channel_id
        channel = self.channels[channel_id]
        self.downloads.append(message.id)
        if message.id in channel.failing_downloads:
            raise ConnectionError("download interrupted")
        return channel.files.get(message.id)

    async def get_messages(
        self,
        entity: Any,
        limit: int | None = None,
        *,
        offset_date: datetime | None = None,
        offset_id: int = 0,
        max_id: int = 0,
        min_id: int = 0,
        add_offset: int = 0,
        ids: Sequence[int] | None = None,
    ) -> list[Any]:
        channel = self._channel(entity)
        self.calls.append(
            {
                "limit": limit,
                "offset_id": offset_id,
                "min_id": min_id,
                "ids": ids,
                "offset_date": offset_date,
            }
        )
        if ids is not None:
            return self._attach(channel, [channel.messages.get(i) for i in ids])
        selected = []
        for message in sorted(
            channel.messages.values(), key=lambda m: m.id, reverse=True
        ):
            if offset_id and message.id >= offset_id:
                continue
            if min_id and message.id <= min_id:
                continue
            if max_id and message.id >= max_id:
                continue
            if offset_date is not None and message.date >= offset_date:
                continue
            selected.append(message)
        return self._attach(channel, selected[: limit or None])

    @staticmethod
    def _attach(channel: FakeChannel, messages: list[Any]) -> list[Any]:
        """Attach entities exactly like Telethon does (real ``_finish_init``)."""
        stub = SimpleNamespace(_self_id=1, _mb_entity_cache=EntityCache())
        known = {utils.get_peer_id(e): e for e in [channel.entity(), *channel.entities]}
        for message in messages:
            if message is not None and hasattr(message, "_finish_init"):
                message._finish_init(stub, known, None)
        return messages


class Clock:
    """Controllable clock for time travel in tests."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now = self.now + timedelta(**delta)


def legacy_message_dict(message: Any) -> dict[str, Any]:
    """Reproduce exactly what FROG v1.0 stored in TinyDB for a message.

    v1.0 converted the top-level date to Europe/Berlin, renamed ``_`` to
    ``type`` in nested dicts (not inside lists) and serialised with a patched
    JSON encoder (bytes -> list of ints, datetime -> isoformat).
    """
    data = message.to_dict()
    data["date"] = data["date"].astimezone(timezone(timedelta(hours=1))).isoformat()

    def rename(value: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(item, dict):
                out[key] = rename(item)
                continue
            out["type" if key == "_" else key] = item
        return out

    def encode(value: object) -> object:
        if isinstance(value, bytes):
            return list(value)
        if isinstance(value, datetime):
            return value.isoformat()
        raise TypeError(type(value).__name__)

    result: dict[str, Any] = json.loads(json.dumps(rename(data), default=encode))
    return result


def make_user(
    user_id: int,
    *,
    username: str | None = None,
    first_name: str | None = "First",
    last_name: str | None = None,
    phone: str | None = None,
    bot: bool | None = None,
    premium: bool | None = None,
    scam: bool | None = None,
    verified: bool | None = None,
    is_min: bool | None = None,
    status: Any = None,
    photo_id: int | None = None,
) -> types.User:
    return types.User(
        id=user_id,
        access_hash=123456789,
        username=username,
        first_name=first_name,
        last_name=last_name,
        phone=phone,
        bot=bot,
        premium=premium,
        scam=scam,
        verified=verified,
        min=is_min,
        status=status,
        photo=(
            types.UserProfilePhoto(photo_id=photo_id, dc_id=2)
            if photo_id is not None
            else None
        ),
    )


def photo_media(photo_id: int, size: int = 1000) -> types.MessageMediaPhoto:
    return types.MessageMediaPhoto(
        photo=types.Photo(
            id=photo_id,
            access_hash=1,
            file_reference=b"\x00",
            date=T0,
            sizes=[types.PhotoSize(type="x", w=800, h=600, size=size)],
            dc_id=2,
        )
    )


def document_media(
    document_id: int,
    *,
    mime: str = "video/mp4",
    size: int = 5000,
    video: bool = True,
    file_name: str | None = None,
) -> types.MessageMediaDocument:
    attributes: list[Any] = []
    if video:
        attributes.append(types.DocumentAttributeVideo(duration=12.5, w=1280, h=720))
    if file_name:
        attributes.append(types.DocumentAttributeFilename(file_name=file_name))
    return types.MessageMediaDocument(
        document=types.Document(
            id=document_id,
            access_hash=1,
            file_reference=b"\x00",
            date=T0,
            mime_type=mime,
            size=size,
            dc_id=2,
            attributes=attributes,
        ),
        video=video or None,
    )
