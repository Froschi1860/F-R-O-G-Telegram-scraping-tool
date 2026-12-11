from __future__ import annotations

import time
from datetime import date, datetime, timezone

import pytest

from frog.collection.timeutil import (
    NaiveDatetimeError,
    coerce_utc_iso,
    day_bounds_utc,
    parse_iso,
    parse_legacy_last_access,
    struct_time_to_utc,
    to_timezone_iso,
    to_utc_iso,
)

UTC = timezone.utc


def test_storage_format_is_fixed_width_and_sortable() -> None:
    early = to_utc_iso(datetime(2026, 1, 1, 9, 5, 3, tzinfo=UTC))
    late = to_utc_iso(datetime(2026, 1, 1, 10, 0, 0, 123456, tzinfo=UTC))
    assert early == "2026-01-01T09:05:03.000000Z"
    assert late == "2026-01-01T10:00:00.123456Z"
    assert len(early) == len(late)
    assert early < late


def test_berlin_offsets_are_converted_to_utc() -> None:
    # Summer (CEST, +02:00) and winter (CET, +01:00) as written by FROG v1.0.
    assert coerce_utc_iso("2023-07-01T14:00:00+02:00") == "2023-07-01T12:00:00.000000Z"
    assert coerce_utc_iso("2023-01-01T14:00:00+01:00") == "2023-01-01T13:00:00.000000Z"
    assert coerce_utc_iso("2023-01-01T13:00:00Z") == "2023-01-01T13:00:00.000000Z"


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(NaiveDatetimeError):
        to_utc_iso(datetime(2026, 1, 1))
    with pytest.raises(NaiveDatetimeError):
        parse_iso("2026-01-01T10:00:00")


def test_coerce_handles_none_and_rejects_other_types() -> None:
    assert coerce_utc_iso(None) is None
    assert coerce_utc_iso("  ") is None
    with pytest.raises(TypeError):
        coerce_utc_iso(1700000000)


@pytest.mark.parametrize(
    ("legacy", "expected"),
    [
        ("2023-05-02 14:03:11 CEST+0200", "2023-05-02T12:03:11.000000Z"),
        (
            "2023-12-02 14:03:11 Mitteleuropäische Zeit+0100",
            "2023-12-02T13:03:11.000000Z",
        ),
        ("2023-12-02 14:03:11 EST-0500", "2023-12-02T19:03:11.000000Z"),
    ],
)
def test_legacy_last_access_formats(legacy: str, expected: str) -> None:
    parsed = parse_legacy_last_access(legacy)
    assert parsed is not None
    assert to_utc_iso(parsed) == expected


def test_legacy_last_access_without_offset_is_unknown() -> None:
    assert parse_legacy_last_access("") is None
    assert parse_legacy_last_access("2023-05-02 14:03:11 CEST") is None


def test_struct_time_conversion_matches_epoch() -> None:
    epoch = 1_700_000_000
    assert struct_time_to_utc(time.localtime(epoch)) == datetime.fromtimestamp(
        epoch, UTC
    )


def test_day_bounds_respect_the_configured_timezone() -> None:
    start, end = day_bounds_utc(date(2026, 7, 1), "Europe/Berlin")
    assert start == datetime(2026, 6, 30, 22, 0, tzinfo=UTC)
    assert end == datetime(2026, 7, 1, 22, 0, tzinfo=UTC)
    start_utc, end_utc = day_bounds_utc(date(2026, 7, 1), "UTC")
    assert (start_utc, end_utc) == (
        datetime(2026, 7, 1, tzinfo=UTC),
        datetime(2026, 7, 2, tzinfo=UTC),
    )


def test_export_conversion() -> None:
    assert (
        to_timezone_iso("2026-07-01T12:00:00.000000Z", "Europe/Berlin")
        == "2026-07-01T14:00:00+02:00"
    )
