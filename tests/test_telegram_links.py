from __future__ import annotations

import pytest

from frog.collection.telegram_links import TelegramLink, parse_url


@pytest.mark.parametrize(
    ("url", "domain", "link"),
    [
        (
            "https://t.me/SomeChannel/123",
            "t.me",
            TelegramLink(username="somechannel", post_id=123),
        ),
        (
            "t.me/s/somechannel/45?single",
            "t.me",
            TelegramLink(username="somechannel", post_id=45),
        ),
        (
            "https://telegram.me/somechannel",
            "telegram.me",
            TelegramLink(username="somechannel"),
        ),
        (
            "https://t.me/c/1234567890/77",
            "t.me",
            TelegramLink(channel_id=1234567890, post_id=77),
        ),
        ("https://t.me/+AbCdEf123", "t.me", TelegramLink(invite=True)),
        ("https://t.me/joinchat/AAAAAE", "t.me", TelegramLink(invite=True)),
        ("https://durov.t.me", "durov.t.me", TelegramLink(username="durov")),
        (
            "tg://resolve?domain=somechannel&post=9",
            None,
            TelegramLink(username="somechannel", post_id=9),
        ),
        (
            "tg://privatepost?channel=123&post=4",
            None,
            TelegramLink(channel_id=123, post_id=4),
        ),
        ("https://t.me/share/url?url=x", "t.me", None),
        ("https://t.me/addstickers/pack", "t.me", None),
    ],
)
def test_telegram_links(
    url: str, domain: str | None, link: TelegramLink | None
) -> None:
    parsed = parse_url(url)
    assert parsed.domain == domain
    assert parsed.telegram == link


@pytest.mark.parametrize(
    ("url", "domain"),
    [
        ("https://www.Example.org/path?q=1", "example.org"),
        ("example.org/article", "example.org"),
        ("HTTP://news.example.co.uk.", "news.example.co.uk"),
        ("https://bücher.de/x", "bücher.de"),
        ("http://[::1", None),
        ("mailto:someone@example.org", None),
    ],
)
def test_web_domains(url: str, domain: str | None) -> None:
    parsed = parse_url(url)
    assert parsed.domain == domain
    assert parsed.telegram is None
