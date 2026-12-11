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
    replies_max_id: int | None = None,
    post_author: str | None = None,
    post: bool = True,
) -> types.Message:
    """Build a real ``telethon.tl.types.Message``."""
    return types.Message(
        id=message_id,
        peer_id=types.PeerChannel(channel_id),
        date=date or T0 + timedelta(minutes=message_id),
        message=text,
        post=post,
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
                max_id=replies_max_id,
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
    # channels.getFullChannel: extra ChannelFull fields (participants_count, ...)
    full: dict[str, Any] = field(default_factory=dict)
    full_error: BaseException | None = None
    # Linked discussion group and, per channel post, the ID of the thread start
    # (the automatic copy of the post) in that group.
    discussion: FakeChannel | None = None
    thread_tops: dict[int, int] = field(default_factory=dict)
    megagroup: bool = False

    def add(self, message: Any) -> None:
        self.messages[message.id] = message

    def entity(self) -> types.Channel:
        return types.Channel(
            id=self.channel_id,
            title=self.title,
            photo=types.ChatPhotoEmpty(),
            date=T0,
            broadcast=not self.megagroup,
            megagroup=self.megagroup or None,
            username=self.username,
        )

    def channel_full(self) -> types.ChannelFull:
        values = {
            "id": self.channel_id,
            "about": "about " + self.title,
            "read_inbox_max_id": 0,
            "read_outbox_max_id": 0,
            "unread_count": 0,
            "chat_photo": types.PhotoEmpty(id=0),
            "notify_settings": types.PeerNotifySettings(),
            "bot_info": [],
            "pts": 1,
        }
        if self.discussion is not None:
            values["linked_chat_id"] = self.discussion.channel_id
        values.update(self.full)
        return types.ChannelFull(**values)


def make_comment(
    comment_id: int,
    *,
    group_id: int,
    top_id: int,
    reply_to_msg_id: int | None = None,
    from_user: int | None = None,
    text: str = "",
    date: datetime | None = None,
) -> types.Message:
    """A comment in a discussion group (direct reply or nested reply)."""
    nested = reply_to_msg_id is not None and reply_to_msg_id != top_id
    return make_message(
        comment_id,
        channel_id=group_id,
        text=text,
        date=date,
        from_user=from_user,
        post=False,
        reply_to=types.MessageReplyHeader(
            reply_to_msg_id=reply_to_msg_id if nested else top_id,
            reply_to_top_id=top_id if nested else None,
        ),
    )


class FakeTelegramClient:
    """Implements ``get_entity``/``get_messages`` with Telethon's semantics."""

    def __init__(self, *channels: FakeChannel, phone: str | None = "491510000") -> None:
        self.channels = {channel.channel_id: channel for channel in channels}
        self.calls: list[dict[str, Any]] = []
        self.downloads: list[int] = []
        self.full_requests: list[int] = []  # channels.getFullChannel calls
        self.phone = phone
        self.started = False
        self.disconnected = False
        self.authorized = True
        self.name_lookups: list[str] = []

    async def start(self) -> None:
        self.started = True

    # Used by background runs (connect without interactive login).
    async def connect(self) -> None:
        self.started = True

    async def is_user_authorized(self) -> bool:
        return self.authorized

    def is_connected(self) -> bool:
        return self.started and not self.disconnected

    async def disconnect(self) -> None:
        self.disconnected = True

    async def get_me(self) -> Any:
        return SimpleNamespace(phone=self.phone)

    def _channel(self, entity: Any) -> FakeChannel:
        if isinstance(entity, str):
            self.name_lookups.append(entity)
            name = entity.lstrip("@").split("/")[-1].lower()
            matches = [c for c in self.channels.values() if (c.username or "") == name]
            if not matches:
                raise ValueError(f'No user has "{entity}" as username')
            channel = matches[0]
        elif isinstance(entity, FakeChannel):
            channel = entity
        else:
            channel_id = entity if isinstance(entity, int) else entity.id
            groups = {
                c.discussion.channel_id: c.discussion
                for c in self.channels.values()
                if c.discussion is not None
            }
            channel = self.channels.get(channel_id) or groups[channel_id]
        if channel.missing:
            raise ChannelInvalidError(request=None)
        if channel.private:
            raise ChannelPrivateError(request=None)
        if channel.flood_wait is not None:
            raise FloodWaitError(request=None, capture=channel.flood_wait)
        return channel

    async def get_entity(self, entity: Any) -> types.Channel:
        return self._channel(entity).entity()

    async def __call__(self, request: Any) -> Any:
        """Raw API calls; only ``channels.getFullChannel`` is used by FROG."""
        from telethon.tl.functions.channels import GetFullChannelRequest

        if not isinstance(request, GetFullChannelRequest):
            raise NotImplementedError(type(request).__name__)
        channel = self._channel(request.channel)
        self.full_requests.append(channel.channel_id)
        if channel.full_error is not None:
            raise channel.full_error
        chats = [channel.entity()]
        if channel.discussion is not None:
            chats.append(channel.discussion.entity())
        return types.messages.ChatFull(
            full_chat=channel.channel_full(), chats=chats, users=[]
        )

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
        reply_to: int | None = None,
    ) -> list[Any]:
        if reply_to is not None:
            return self._replies(entity, reply_to, limit, offset_id, min_id)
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

    def _replies(
        self, entity: Any, post_id: int, limit: int | None, offset_id: int, min_id: int
    ) -> list[Any]:
        """``messages.getReplies``: comments of a post, newest first."""
        channel = self._channel(entity)
        self.calls.append(
            {"reply_to": post_id, "offset_id": offset_id, "min_id": min_id, "ids": None}
        )
        group = channel.discussion
        if group is None or post_id not in channel.thread_tops:
            from telethon.errors import MsgIdInvalidError

            raise MsgIdInvalidError(request=None)
        group = self._channel(group)
        top = channel.thread_tops[post_id]
        selected = []
        for message in sorted(
            group.messages.values(), key=lambda m: m.id, reverse=True
        ):
            header = message.reply_to
            if (
                header is None
                or (header.reply_to_top_id or header.reply_to_msg_id) != top
            ):
                continue
            if offset_id and message.id >= offset_id:
                continue
            if min_id and message.id <= min_id:
                continue
            selected.append(message)
        return self._attach(group, selected[: limit or None])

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
