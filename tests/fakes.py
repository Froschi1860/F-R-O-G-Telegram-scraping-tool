"""Test doubles: a fake Telethon client serving real Telethon TL objects."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from telethon.errors import ChannelPrivateError, FloodWaitError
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
    flood_wait: int | None = None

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

    def __init__(self, *channels: FakeChannel) -> None:
        self.channels = {channel.channel_id: channel for channel in channels}
        self.calls: list[dict[str, Any]] = []

    def _channel(self, entity: Any) -> FakeChannel:
        channel_id = entity if isinstance(entity, int) else entity.id
        channel = self.channels[channel_id]
        if channel.private:
            raise ChannelPrivateError(request=None)
        if channel.flood_wait is not None:
            raise FloodWaitError(request=None, capture=channel.flood_wait)
        return channel

    async def get_entity(self, entity: Any) -> types.Channel:
        return self._channel(entity).entity()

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
            return [channel.messages.get(message_id) for message_id in ids]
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
        return selected[: limit or None]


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
