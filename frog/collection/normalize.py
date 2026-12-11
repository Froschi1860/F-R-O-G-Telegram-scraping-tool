"""Normalisation of Telegram messages into FROG's analytical schema.

Input is either ``telethon.tl.custom.Message.to_dict()`` (current scraper) or
a message dict as stored by FROG v1.0 in TinyDB (legacy import). Both formats
are mapped onto one :class:`NormalizedMessage`. The raw dict is kept,
pseudonymised, as JSON for full reproducibility.

Measurement decisions are documented in ``docs/baustein-1.md``. The key ones:

* ``content_hash`` fingerprints only author-controlled content (text,
  entities, media identity, buttons, service action). It ignores engagement
  counters, Telegram's rotating ``file_reference`` bytes and link-preview
  metadata, so re-fetching a message does not produce false "edits". It is
  also independent of the raw format (legacy vs. Telethon), so the first
  re-fetch after a migration does not count as an edit either.
* ``moderation_json`` captures platform interventions (``restriction_reason``,
  ``factcheck``, ``noforwards``), which are tracked separately from edits.
* Telegram entity offsets count UTF-16 code units, not Python characters.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from frog.collection.pseudonymize import Pseudonymizer
from frog.collection.telegram_links import parse_url
from frog.collection.timeutil import coerce_utc_iso, ensure_utc, parse_iso

RAW_FORMAT_TELETHON = "telethon_to_dict"
RAW_FORMAT_LEGACY = "frog_v1_tinydb"
RAW_FORMATS = frozenset({RAW_FORMAT_TELETHON, RAW_FORMAT_LEGACY})

FINGERPRINT_VERSION = 1

# Keys that change without any action by the author.
_VOLATILE_KEYS = frozenset(
    {
        "file_reference",
        "access_hash",
        "dc_id",
        "thumbs",
        "sizes",
        "video_sizes",
        "stripped_thumb",
        "results",
        "recent_voters",
        "cached_page",
        "hash",
    }
)

_MEDIA_DOCUMENT_ATTRIBUTE_TYPES: tuple[tuple[str, str], ...] = (
    ("DocumentAttributeSticker", "sticker"),
    ("DocumentAttributeAnimated", "gif"),
)


class MessageNormalizationError(ValueError):
    """A message dict cannot be interpreted."""


@dataclass(frozen=True)
class ReactionCount:
    reaction: str
    count: int


@dataclass(frozen=True)
class Engagement:
    views: int | None
    forwards: int | None
    replies: int | None
    reactions: tuple[ReactionCount, ...]

    @property
    def reactions_total(self) -> int | None:
        if not self.reactions:
            return None
        return sum(reaction.count for reaction in self.reactions)

    def reactions_json(self) -> str | None:
        if not self.reactions:
            return None
        return canonical_json(
            [{"reaction": r.reaction, "count": r.count} for r in self.reactions]
        )


@dataclass(frozen=True)
class ForwardInfo:
    from_peer_type: str | None
    from_peer_id: int | None
    from_user_key: str | None
    from_name_key: str | None
    orig_post_id: int | None
    orig_date_utc: str | None
    post_author: str | None
    saved_from_peer_type: str | None
    saved_from_peer_id: int | None
    saved_from_msg_id: int | None
    imported: bool
    psa_type: str | None


@dataclass(frozen=True)
class UrlRef:
    position: int
    source: str  # 'text' | 'text_link' | 'webpage' | 'button'
    url: str
    domain: str | None
    tg_username: str | None
    tg_post_id: int | None
    tg_channel_id: int | None
    tg_invite: bool


@dataclass(frozen=True)
class Mention:
    position: int
    kind: str  # 'username' | 'user'
    value: str


@dataclass(frozen=True)
class Hashtag:
    position: int
    kind: str  # 'hashtag' | 'cashtag'
    tag: str


@dataclass(frozen=True)
class NormalizedMessage:
    message_id: int
    message_kind: str  # 'message' | 'service'
    date_utc: str
    edit_date_utc: str | None
    text: str | None
    media_type: str | None
    grouped_id: int | None
    post_author: str | None
    sender_type: str | None
    sender_peer_id: int | None
    sender_user_key: str | None
    via_bot_id: int | None
    reply_to_msg_id: int | None
    reply_to_top_id: int | None
    reply_to_peer_type: str | None
    reply_to_peer_id: int | None
    replies_channel_id: int | None
    service_action: str | None
    content_hash: str
    moderation_json: str | None
    engagement: Engagement
    forward: ForwardInfo | None
    urls: tuple[UrlRef, ...]
    mentions: tuple[Mention, ...]
    hashtags: tuple[Hashtag, ...]
    raw_format: str
    raw_json: str

    @property
    def date(self) -> datetime:
        return parse_iso(self.date_utc)


# --------------------------------------------------------------------------- #
# Generic helpers
# --------------------------------------------------------------------------- #


def canonical_json(value: Any) -> str:
    """Deterministic JSON (sorted keys, no whitespace, UTF-8)."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def to_jsonable(value: Any) -> Any:
    """Convert Telethon ``to_dict()`` output into JSON-compatible values.

    Mirrors FROG v1.0's encoder (bytes → list of ints, datetimes → ISO with
    offset) so legacy and new raw data share one representation; datetimes are
    converted to UTC first.
    """
    if isinstance(value, Mapping):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, (bytes, bytearray)):
        return list(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def tl_kind(value: Any) -> str | None:
    """TL constructor name; FROG v1.0 renamed ``_`` to ``type`` in nested dicts."""
    if isinstance(value, Mapping):
        kind = value.get("_", value.get("type"))
        return kind if isinstance(kind, str) else None
    return None


def _mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    return None


def utf16_slice(text: str, offset: int, length: int) -> str:
    """Slice ``text`` by UTF-16 code units (Telegram's entity coordinate system)."""
    encoded = text.encode("utf-16-le")
    start = max(offset, 0) * 2
    end = max(offset + length, 0) * 2
    return encoded[start:end].decode("utf-16-le", errors="replace")


def _peer(value: Any) -> tuple[str | None, int | None, str | None]:
    """Return ``(peer_type, peer_id, user_key)`` for a Peer dict."""
    peer = _mapping(value)
    if peer is None:
        return None, None, None
    kind = tl_kind(peer)
    if kind == "PeerChannel":
        return "channel", _int_or_none(peer.get("channel_id")), None
    if kind == "PeerChat":
        return "chat", _int_or_none(peer.get("chat_id")), None
    if kind == "PeerUser":
        user = peer.get("user_id")
        if not isinstance(user, str):
            raise MessageNormalizationError("user peer was not pseudonymised")
        return "user", None, user
    return None, None, None


# --------------------------------------------------------------------------- #
# Fingerprints
# --------------------------------------------------------------------------- #


def _canon(value: Any, key: str | None = None) -> Any:
    """Format-independent canonical form used for fingerprints."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        kind = tl_kind(value)
        if kind is not None:
            out["@"] = kind
        for item_key, item in value.items():
            if item_key == "_" or (item_key == "type" and "_" not in value):
                continue
            if item_key in _VOLATILE_KEYS:
                continue
            out[item_key] = _canon(item, item_key)
        return out
    if isinstance(value, list):
        return [_canon(item) for item in value]
    if key is not None and key.endswith("date") and isinstance(value, str):
        try:
            return coerce_utc_iso(value)
        except (TypeError, ValueError):
            return value
    return value


def _media_fingerprint(media: Mapping[str, Any] | None) -> Any:
    if media is None:
        return None
    kind = tl_kind(media)
    if kind == "MessageMediaPhoto":
        photo = _mapping(media.get("photo"))
        return {"@": kind, "photo_id": photo.get("id") if photo else None}
    if kind == "MessageMediaDocument":
        document = _mapping(media.get("document"))
        return {"@": kind, "document_id": document.get("id") if document else None}
    if kind == "MessageMediaWebPage":
        webpage = _mapping(media.get("webpage"))
        url = webpage.get("url") if webpage else None
        return {"@": kind, "url": url if isinstance(url, str) else None}
    return _canon(media)


def _button_fingerprint(markup: Any) -> list[str]:
    return [value for value in _walk_strings(markup, ("text", "url"))]


def _walk_strings(value: Any, keys: Sequence[str]) -> Iterator[str]:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in keys and isinstance(item, str):
                yield item
            else:
                yield from _walk_strings(item, keys)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_strings(item, keys)


def content_fingerprint(data: Mapping[str, Any]) -> str:
    """Hash of author-controlled content (see module docstring)."""
    payload = {
        "v": FINGERPRINT_VERSION,
        "kind": tl_kind(data),
        "text": data.get("message") or "",
        "entities": [_canon(entity) for entity in data.get("entities") or []],
        "media": _media_fingerprint(_mapping(data.get("media"))),
        "buttons": _button_fingerprint(data.get("reply_markup")),
        "action": _canon(data.get("action")),
    }
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def moderation_state(data: Mapping[str, Any]) -> str | None:
    """Canonical JSON of platform interventions, ``None`` if there are none."""
    reasons = []
    for reason in data.get("restriction_reason") or []:
        reason_map = _mapping(reason)
        if reason_map is not None:
            reasons.append(
                {
                    "platform": reason_map.get("platform"),
                    "reason": reason_map.get("reason"),
                    "text": reason_map.get("text"),
                }
            )
    reasons.sort(key=canonical_json)
    factcheck_map = _mapping(data.get("factcheck"))
    factcheck: dict[str, Any] | None = None
    if factcheck_map is not None:
        text_map = _mapping(factcheck_map.get("text"))
        factcheck = {
            "country": factcheck_map.get("country"),
            "text": text_map.get("text") if text_map else None,
        }
    noforwards = bool(data.get("noforwards"))
    if not reasons and factcheck is None and not noforwards:
        return None
    return canonical_json(
        {
            "restriction_reason": reasons,
            "factcheck": factcheck,
            "noforwards": noforwards,
        }
    )


# --------------------------------------------------------------------------- #
# Field extraction
# --------------------------------------------------------------------------- #


def _media_type(media: Mapping[str, Any] | None) -> str | None:
    if media is None:
        return None
    kind = tl_kind(media)
    if kind is None or kind == "MessageMediaEmpty":
        return None
    if kind == "MessageMediaDocument":
        if media.get("voice"):
            return "voice"
        if media.get("round"):
            return "video_note"
        if media.get("video"):
            return "video"
        document = _mapping(media.get("document"))
        attributes = document.get("attributes") if document else None
        attribute_kinds = {
            tl_kind(attribute) for attribute in attributes or [] if _mapping(attribute)
        }
        for attribute_kind, label in _MEDIA_DOCUMENT_ATTRIBUTE_TYPES:
            if attribute_kind in attribute_kinds:
                return label
        if "DocumentAttributeVideo" in attribute_kinds:
            return "video"
        if "DocumentAttributeAudio" in attribute_kinds:
            return "audio"
        return "document"
    name = kind.removeprefix("MessageMedia")
    snake = "".join(f"_{ch.lower()}" if ch.isupper() else ch for ch in name)
    return snake.lstrip("_") or None


def _reaction_label(reaction: Any) -> str:
    reaction_map = _mapping(reaction)
    kind = tl_kind(reaction_map)
    if reaction_map is not None and kind == "ReactionEmoji":
        return str(reaction_map.get("emoticon"))
    if reaction_map is not None and kind == "ReactionCustomEmoji":
        return f"custom:{reaction_map.get('document_id')}"
    if kind == "ReactionPaid":
        return "paid"
    return kind or "unknown"


def _engagement(data: Mapping[str, Any]) -> Engagement:
    replies_map = _mapping(data.get("replies"))
    reactions: list[ReactionCount] = []
    reactions_map = _mapping(data.get("reactions"))
    for result in (reactions_map.get("results") if reactions_map else None) or []:
        result_map = _mapping(result)
        count = _int_or_none(result_map.get("count")) if result_map else None
        if result_map is None or count is None:
            continue
        reactions.append(
            ReactionCount(_reaction_label(result_map.get("reaction")), count)
        )
    reactions.sort(key=lambda item: (-item.count, item.reaction))
    return Engagement(
        views=_int_or_none(data.get("views")),
        forwards=_int_or_none(data.get("forwards")),
        replies=_int_or_none(replies_map.get("replies")) if replies_map else None,
        reactions=tuple(reactions),
    )


def _forward(data: Mapping[str, Any]) -> ForwardInfo | None:
    header = _mapping(data.get("fwd_from"))
    if header is None:
        return None
    from_type, from_id, from_user = _peer(header.get("from_id"))
    saved_type, saved_id, _saved_user = _peer(header.get("saved_from_peer"))
    from_name = header.get("from_name")
    post_author = header.get("post_author")
    psa_type = header.get("psa_type")
    return ForwardInfo(
        from_peer_type=from_type,
        from_peer_id=from_id,
        from_user_key=from_user,
        from_name_key=from_name if isinstance(from_name, str) and from_name else None,
        orig_post_id=_int_or_none(header.get("channel_post")),
        orig_date_utc=coerce_utc_iso(header.get("date")),
        post_author=post_author if isinstance(post_author, str) else None,
        saved_from_peer_type=saved_type,
        saved_from_peer_id=saved_id,
        saved_from_msg_id=_int_or_none(header.get("saved_from_msg_id")),
        imported=bool(header.get("imported")),
        psa_type=psa_type if isinstance(psa_type, str) else None,
    )


def _url_ref(position: int, source: str, raw_url: str) -> UrlRef:
    parsed = parse_url(raw_url)
    link = parsed.telegram
    return UrlRef(
        position=position,
        source=source,
        url=parsed.url,
        domain=parsed.domain,
        tg_username=link.username if link else None,
        tg_post_id=link.post_id if link else None,
        tg_channel_id=link.channel_id if link else None,
        tg_invite=link.invite if link else False,
    )


def _entities(
    data: Mapping[str, Any], text: str
) -> tuple[tuple[UrlRef, ...], tuple[Mention, ...], tuple[Hashtag, ...]]:
    urls: list[UrlRef] = []
    mentions: list[Mention] = []
    hashtags: list[Hashtag] = []
    for entity in data.get("entities") or []:
        entity_map = _mapping(entity)
        if entity_map is None:
            continue
        kind = tl_kind(entity_map)
        offset = _int_or_none(entity_map.get("offset")) or 0
        length = _int_or_none(entity_map.get("length")) or 0
        if kind == "MessageEntityUrl":
            snippet = utf16_slice(text, offset, length).strip()
            if snippet:
                urls.append(_url_ref(len(urls), "text", snippet))
        elif kind == "MessageEntityTextUrl":
            target = entity_map.get("url")
            if isinstance(target, str) and target.strip():
                urls.append(_url_ref(len(urls), "text_link", target))
        elif kind == "MessageEntityMention":
            username = utf16_slice(text, offset, length).strip().lstrip("@").lower()
            if username:
                mentions.append(Mention(len(mentions), "username", username))
        elif kind == "MessageEntityMentionName":
            user_key = entity_map.get("user_id")
            if isinstance(user_key, str):
                mentions.append(Mention(len(mentions), "user", user_key))
        elif kind in ("MessageEntityHashtag", "MessageEntityCashtag"):
            tag = utf16_slice(text, offset, length).strip().lstrip("#$").casefold()
            if tag:
                label = "hashtag" if kind == "MessageEntityHashtag" else "cashtag"
                hashtags.append(Hashtag(len(hashtags), label, tag))
    media = _mapping(data.get("media"))
    if media is not None and tl_kind(media) == "MessageMediaWebPage":
        webpage = _mapping(media.get("webpage"))
        page_url = webpage.get("url") if webpage else None
        if isinstance(page_url, str) and page_url.strip():
            urls.append(_url_ref(len(urls), "webpage", page_url))
    for button_url in _walk_strings(data.get("reply_markup"), ("url",)):
        if button_url.strip():
            urls.append(_url_ref(len(urls), "button", button_url))
    return tuple(urls), tuple(mentions), tuple(hashtags)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def normalize_message(
    raw: Mapping[str, Any], pseudonymizer: Pseudonymizer, *, raw_format: str
) -> NormalizedMessage:
    """Normalise one message dict (Telethon ``to_dict()`` or FROG v1.0 legacy)."""
    if raw_format not in RAW_FORMATS:
        raise ValueError(f"unknown raw format {raw_format!r}")
    data = pseudonymizer.scrub(to_jsonable(raw))
    if not isinstance(data, dict):
        raise MessageNormalizationError("message is not a mapping")
    kind = tl_kind(data)
    if kind not in ("Message", "MessageService"):
        raise MessageNormalizationError(f"unsupported message constructor {kind!r}")
    message_id = _int_or_none(data.get("id"))
    if message_id is None or message_id <= 0:
        raise MessageNormalizationError("message has no valid id")
    try:
        date_utc = coerce_utc_iso(data.get("date"))
        edit_date_utc = coerce_utc_iso(data.get("edit_date"))
    except (TypeError, ValueError) as exc:
        raise MessageNormalizationError(f"invalid timestamp: {exc}") from exc
    if date_utc is None:
        raise MessageNormalizationError("message has no date")

    is_service = kind == "MessageService"
    raw_text = data.get("message")
    text = raw_text if isinstance(raw_text, str) else None
    if is_service and not text:
        text = None
    sender_type, sender_peer_id, sender_user_key = _peer(data.get("from_id"))
    reply = _mapping(data.get("reply_to"))
    reply_peer_type: str | None = None
    reply_peer_id: int | None = None
    reply_msg_id: int | None = None
    reply_top_id: int | None = None
    if reply is not None and tl_kind(reply) == "MessageReplyHeader":
        reply_msg_id = _int_or_none(reply.get("reply_to_msg_id"))
        reply_top_id = _int_or_none(reply.get("reply_to_top_id"))
        reply_peer_type, reply_peer_id, _reply_user = _peer(
            reply.get("reply_to_peer_id")
        )
    replies_map = _mapping(data.get("replies"))
    action = _mapping(data.get("action"))
    post_author = data.get("post_author")
    urls, mentions, hashtags = _entities(data, text or "")

    return NormalizedMessage(
        message_id=message_id,
        message_kind="service" if is_service else "message",
        date_utc=date_utc,
        edit_date_utc=edit_date_utc,
        text=text,
        media_type=_media_type(_mapping(data.get("media"))),
        grouped_id=_int_or_none(data.get("grouped_id")),
        post_author=post_author if isinstance(post_author, str) else None,
        sender_type=sender_type,
        sender_peer_id=sender_peer_id,
        sender_user_key=sender_user_key,
        via_bot_id=_int_or_none(data.get("via_bot_id")),
        reply_to_msg_id=reply_msg_id,
        reply_to_top_id=reply_top_id,
        reply_to_peer_type=reply_peer_type,
        reply_to_peer_id=reply_peer_id,
        replies_channel_id=(
            _int_or_none(replies_map.get("channel_id")) if replies_map else None
        ),
        service_action=tl_kind(action) if action is not None else None,
        content_hash=content_fingerprint(data),
        moderation_json=moderation_state(data),
        engagement=_engagement(data),
        forward=_forward(data),
        urls=urls,
        mentions=mentions,
        hashtags=hashtags,
        raw_format=raw_format,
        raw_json=canonical_json(data),
    )
