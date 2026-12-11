"""URL parsing: web domains and Telegram-internal links (basis for snowball sampling)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

TELEGRAM_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog"})

# Path segments on t.me that are not usernames.
_RESERVED_PATHS = frozenset(
    {
        "addemoji",
        "addlist",
        "addstickers",
        "addtheme",
        "bg",
        "boost",
        "c",
        "confirmphone",
        "contact",
        "giftcode",
        "invoice",
        "iv",
        "joinchat",
        "login",
        "m",
        "nft",
        "proxy",
        "s",
        "setlanguage",
        "share",
        "socks",
    }
)
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class TelegramLink:
    """A parsed Telegram link (``t.me/...`` or ``tg://...``)."""

    username: str | None = None
    post_id: int | None = None
    channel_id: int | None = None
    invite: bool = False


@dataclass(frozen=True)
class ParsedUrl:
    """A URL with its normalised host (``domain``) and Telegram link details."""

    url: str
    domain: str | None
    telegram: TelegramLink | None


def _as_int(value: str | None) -> int | None:
    if value is not None and value.isdigit():
        return int(value)
    return None


def _valid_username(candidate: str) -> str | None:
    if _USERNAME_RE.match(candidate) and candidate.lower() not in _RESERVED_PATHS:
        return candidate.lower()
    return None


def _parse_tg_scheme(url: str) -> TelegramLink | None:
    parts = urlsplit(url)
    action = (parts.netloc or parts.path).lower()
    query = {key: values[0] for key, values in parse_qs(parts.query).items() if values}
    if action == "resolve":
        username = _valid_username(query.get("domain", ""))
        if username is None:
            return None
        return TelegramLink(username=username, post_id=_as_int(query.get("post")))
    if action == "privatepost":
        channel_id = _as_int(query.get("channel"))
        if channel_id is None:
            return None
        return TelegramLink(channel_id=channel_id, post_id=_as_int(query.get("post")))
    if action == "join":
        return TelegramLink(invite=True)
    return None


def _parse_telegram_path(host: str, path: str) -> TelegramLink | None:
    segments = [segment for segment in path.split("/") if segment]
    if host not in TELEGRAM_HOSTS:
        # Subdomain form: https://username.t.me
        subdomain = host.split(".", 1)[0]
        username = _valid_username(subdomain)
        return TelegramLink(username=username) if username else None
    if not segments:
        return None
    head = segments[0]
    if head.startswith("+") or head.lower() == "joinchat":
        return TelegramLink(invite=True)
    if head.lower() == "c" and len(segments) >= 2:
        channel_id = _as_int(segments[1])
        if channel_id is None:
            return None
        post_id = _as_int(segments[2]) if len(segments) >= 3 else None
        return TelegramLink(channel_id=channel_id, post_id=post_id)
    if head.lower() == "s" and len(segments) >= 2:
        segments = segments[1:]
        head = segments[0]
    username = _valid_username(head)
    if username is None:
        return None
    post_id = _as_int(segments[1]) if len(segments) >= 2 else None
    return TelegramLink(username=username, post_id=post_id)


def parse_url(raw_url: str) -> ParsedUrl:
    """Parse a URL as it appears in a message (scheme may be missing)."""
    url = raw_url.strip()
    if url.lower().startswith("tg:"):
        return ParsedUrl(url=url, domain=None, telegram=_parse_tg_scheme(url))
    candidate = url if _SCHEME_RE.match(url) else f"http://{url}"
    try:
        parts = urlsplit(candidate)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return ParsedUrl(url=url, domain=None, telegram=None)
    if not host:
        return ParsedUrl(url=url, domain=None, telegram=None)
    domain = host[4:] if host.startswith("www.") else host
    telegram: TelegramLink | None = None
    if domain in TELEGRAM_HOSTS or domain.endswith(".t.me"):
        telegram = _parse_telegram_path(domain, parts.path)
    return ParsedUrl(url=url, domain=domain, telegram=telegram)
