from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from telethon.tl import types

from frog.collection.normalize import (
    RAW_FORMAT_LEGACY,
    RAW_FORMAT_TELETHON,
    MessageNormalizationError,
    normalize_message,
    to_jsonable,
    utf16_slice,
)
from frog.collection.pseudonymize import Pseudonymizer
from tests.fakes import T0, legacy_message_dict, make_message

UTC = timezone.utc


def _norm(message: types.Message, p: Pseudonymizer):  # type: ignore[no-untyped-def]
    return normalize_message(message.to_dict(), p, raw_format=RAW_FORMAT_TELETHON)


def test_utf16_offsets_with_emoji() -> None:
    text = "🔥 @someone reads https://example.org"
    assert utf16_slice(text, 3, 8) == "@someone"
    assert utf16_slice(text, 18, 19) == "https://example.org"


def test_entities_urls_mentions_hashtags(pseudonymizer: Pseudonymizer) -> None:
    text = "🔥 @SomeOne shares https://t.me/otherchan/5 #Breaking $TSLA link"
    message = make_message(
        10,
        text=text,
        entities=[
            types.MessageEntityMention(offset=3, length=8),
            types.MessageEntityUrl(offset=19, length=24),
            types.MessageEntityHashtag(offset=44, length=9),
            types.MessageEntityCashtag(offset=54, length=5),
            types.MessageEntityTextUrl(
                offset=60, length=4, url="https://www.example.org/a"
            ),
            types.MessageEntityMentionName(offset=3, length=8, user_id=4242),
        ],
        media=types.MessageMediaWebPage(
            webpage=types.WebPage(
                id=1,
                url="https://news.example.com/x",
                display_url="news.example.com/x",
                hash=0,
            )
        ),
        reply_markup=types.ReplyInlineMarkup(
            rows=[
                types.KeyboardInlineButtonRow(
                    buttons=[
                        types.KeyboardInlineButton(
                            text="Join",
                            type=types.InlineButtonTypeUrl(url="https://t.me/+invite"),
                        )
                    ]
                )
            ]
        ),
    )
    n = _norm(message, pseudonymizer)
    assert [(u.source, u.domain) for u in n.urls] == [
        ("text", "t.me"),
        ("text_link", "example.org"),
        ("webpage", "news.example.com"),
        ("button", "t.me"),
    ]
    assert n.urls[0].tg_username == "otherchan" and n.urls[0].tg_post_id == 5
    assert n.urls[3].tg_invite is True
    assert [(m.kind, m.value) for m in n.mentions] == [
        ("username", "someone"),
        ("user", pseudonymizer.user(4242)),
    ]
    assert [(h.kind, h.tag) for h in n.hashtags] == [
        ("hashtag", "breaking"),
        ("cashtag", "tsla"),
    ]
    assert n.media_type == "web_page"


def test_forward_reply_and_engagement(pseudonymizer: Pseudonymizer) -> None:
    message = make_message(
        11,
        views=1500,
        forwards=12,
        replies=4,
        replies_channel_id=777,
        reactions=[("👍", 30), ("🔥", 30), ("😡", 2)],
        fwd_from=types.MessageFwdHeader(
            date=datetime(2026, 2, 1, 8, 0, tzinfo=UTC),
            from_id=types.PeerChannel(555),
            channel_post=99,
            post_author="Editor",
        ),
        reply_to=types.MessageReplyHeader(reply_to_msg_id=3, reply_to_top_id=2),
    )
    n = _norm(message, pseudonymizer)
    assert n.engagement.views == 1500
    assert n.engagement.forwards == 12
    assert n.engagement.replies == 4
    assert n.engagement.reactions_total == 62
    assert json.loads(n.engagement.reactions_json() or "[]")[0] == {
        "reaction": "👍",
        "count": 30,
    }
    assert n.replies_channel_id == 777
    assert n.forward is not None
    assert (
        n.forward.from_peer_type,
        n.forward.from_peer_id,
        n.forward.orig_post_id,
    ) == (
        "channel",
        555,
        99,
    )
    assert n.forward.orig_date_utc == "2026-02-01T08:00:00.000000Z"
    assert (n.reply_to_msg_id, n.reply_to_top_id) == (3, 2)


def test_user_ids_never_reach_the_normalized_record(
    pseudonymizer: Pseudonymizer,
) -> None:
    message = make_message(12, from_user=31337, text="hi")
    n = _norm(message, pseudonymizer)
    assert n.sender_type == "user"
    assert n.sender_user_key == pseudonymizer.user(31337)
    assert "31337" not in n.raw_json


def test_content_hash_ignores_engagement_and_file_reference(
    pseudonymizer: Pseudonymizer,
) -> None:
    def photo(reference: bytes) -> types.MessageMediaPhoto:
        return types.MessageMediaPhoto(
            photo=types.Photo(
                id=5,
                access_hash=1,
                file_reference=reference,
                date=T0,
                sizes=[],
                dc_id=2,
            )
        )

    first = _norm(
        make_message(13, text="same", views=1, media=photo(b"\x01")), pseudonymizer
    )
    second = _norm(
        make_message(
            13, text="same", views=99, reactions=[("👍", 3)], media=photo(b"\x02")
        ),
        pseudonymizer,
    )
    edited = _norm(
        make_message(13, text="changed", media=photo(b"\x01")), pseudonymizer
    )
    assert first.content_hash == second.content_hash
    assert first.content_hash != edited.content_hash


def test_legacy_and_telethon_format_have_the_same_fingerprint(
    pseudonymizer: Pseudonymizer,
) -> None:
    message = make_message(
        14,
        text="Legacy check https://example.org",
        entities=[types.MessageEntityUrl(offset=13, length=19)],
        views=5,
        fwd_from=types.MessageFwdHeader(
            date=T0, from_id=types.PeerChannel(9), channel_post=1
        ),
        media=types.MessageMediaPhoto(
            photo=types.Photo(
                id=8, access_hash=1, file_reference=b"\x07", date=T0, sizes=[], dc_id=2
            )
        ),
        from_user=77,
    )
    new = _norm(message, pseudonymizer)
    legacy = normalize_message(
        legacy_message_dict(message), pseudonymizer, raw_format=RAW_FORMAT_LEGACY
    )
    assert legacy.content_hash == new.content_hash
    assert legacy.date_utc == new.date_utc
    assert legacy.forward == new.forward
    assert legacy.urls == new.urls
    assert legacy.sender_user_key == new.sender_user_key
    assert legacy.media_type == new.media_type == "photo"


def test_moderation_state(pseudonymizer: Pseudonymizer) -> None:
    plain = _norm(make_message(15), pseudonymizer)
    restricted = _norm(
        make_message(15, restriction=[("android", "porn", "blocked")]), pseudonymizer
    )
    assert plain.moderation_json is None
    assert restricted.moderation_json is not None
    assert (
        json.loads(restricted.moderation_json)["restriction_reason"][0]["platform"]
        == "android"
    )
    assert plain.content_hash == restricted.content_hash


def test_service_message(pseudonymizer: Pseudonymizer) -> None:
    service = types.MessageService(
        id=16,
        peer_id=types.PeerChannel(1001),
        date=T0,
        action=types.MessageActionPinMessage(),
    )
    n = normalize_message(
        service.to_dict(), pseudonymizer, raw_format=RAW_FORMAT_TELETHON
    )
    assert n.message_kind == "service"
    assert n.service_action == "MessageActionPinMessage"
    assert n.text is None


@pytest.mark.parametrize(
    "raw",
    [
        {"_": "MessageEmpty", "id": 1},
        {"_": "Message", "id": 0, "date": "2026-01-01T00:00:00Z"},
        {"_": "Message", "id": 3},
        {"_": "Message", "id": 3, "date": "2026-01-01T00:00:00"},
    ],
)
def test_invalid_messages_raise(raw: dict, pseudonymizer: Pseudonymizer) -> None:  # type: ignore[type-arg]
    with pytest.raises(MessageNormalizationError):
        normalize_message(raw, pseudonymizer, raw_format=RAW_FORMAT_TELETHON)


def test_unknown_raw_format(pseudonymizer: Pseudonymizer) -> None:
    with pytest.raises(ValueError):
        normalize_message({}, pseudonymizer, raw_format="csv")


def test_to_jsonable_matches_v1_encoder() -> None:
    value = {
        "b": b"\x01\x02",
        "d": datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=1))),
    }
    assert to_jsonable(value) == {"b": [1, 2], "d": "2026-01-01T11:00:00+00:00"}
