"""Time handling: everything is stored in UTC, conversion happens only on export.

All timestamps written by FROG use one fixed-width ISO-8601 format
(``YYYY-MM-DDTHH:MM:SS.ffffffZ``). Because the width is fixed, lexicographic
order equals chronological order, which keeps SQL comparisons on TEXT columns
correct.
"""

from __future__ import annotations

import calendar
import re
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
STORAGE_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

# FROG v1.0 wrote ``time.strftime("%Y-%m-%d %H:%M:%S %Z%z", time.localtime())``.
# %Z is platform dependent ("CEST", "Mitteleuropäische Sommerzeit", ...), the
# numeric %z offset at the end is reliable.
_LEGACY_ACCESS_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?([+-])(\d{2}):?(\d{2})\s*$"
)


class NaiveDatetimeError(ValueError):
    """Raised when a datetime without timezone information is encountered."""


def utc_now() -> datetime:
    """Current time as an aware UTC datetime."""
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Convert an aware datetime to UTC; naive datetimes are rejected."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise NaiveDatetimeError(f"naive datetime is ambiguous: {value!r}")
    return value.astimezone(UTC)


def to_utc_iso(value: datetime) -> str:
    """Serialise an aware datetime in FROG's fixed-width UTC storage format."""
    return ensure_utc(value).strftime(STORAGE_FORMAT)


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 string with offset or ``Z`` suffix into aware UTC."""
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    return ensure_utc(datetime.fromisoformat(text))


def coerce_utc_iso(value: object) -> str | None:
    """Normalise ``None``, aware datetimes and ISO strings to the storage format."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return to_utc_iso(value)
    if isinstance(value, str):
        if not value.strip():
            return None
        return to_utc_iso(parse_iso(value))
    raise TypeError(f"cannot interpret {type(value).__name__} as a timestamp")


def parse_legacy_last_access(value: str | None) -> datetime | None:
    """Parse the ``last_access`` string written by FROG v1.0 into aware UTC.

    Returns ``None`` if the string is empty or has no numeric UTC offset.
    """
    if not value:
        return None
    match = _LEGACY_ACCESS_RE.match(value)
    if match is None:
        return None
    local, sign, hours, minutes = match.groups()
    offset = timedelta(hours=int(hours), minutes=int(minutes))
    if sign == "-":
        offset = -offset
    naive = datetime.strptime(local, "%Y-%m-%d %H:%M:%S")
    return naive.replace(tzinfo=timezone(offset)).astimezone(UTC)


def struct_time_to_utc(value: _time.struct_time) -> datetime:
    """Convert a ``time.localtime()`` result into aware UTC."""
    gmtoff = getattr(value, "tm_gmtoff", None)
    if gmtoff is None:
        return datetime.fromtimestamp(_time.mktime(value), UTC)
    return datetime.fromtimestamp(calendar.timegm(value) - gmtoff, UTC)


def day_bounds_utc(day: date, tz_name: str) -> tuple[datetime, datetime]:
    """Return ``[start, end)`` of a calendar day in ``tz_name`` as UTC datetimes."""
    zone = ZoneInfo(tz_name)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def to_timezone_iso(stored: str, tz_name: str) -> str:
    """Convert a stored UTC timestamp to ISO-8601 in ``tz_name`` (export only)."""
    return parse_iso(stored).astimezone(ZoneInfo(tz_name)).isoformat()
