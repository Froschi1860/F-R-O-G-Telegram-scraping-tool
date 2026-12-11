"""Storage of peer profiles: current state plus a version per descriptive change."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from frog.collection.profiles import DESCRIPTIVE_COLUMNS, VOLATILE_COLUMNS, PeerProfile
from frog.collection.timeutil import to_utc_iso
from frog.storage.database import Database


@dataclass
class ProfileStats:
    new: int = 0
    changed: int = 0
    seen: int = 0


def _value(profile: PeerProfile, column: str) -> object:
    value = getattr(profile, column)
    return int(value) if isinstance(value, bool) else value


def _insert_version(
    conn: sqlite3.Connection,
    profile: PeerProfile,
    version: int,
    observed: str,
    run_id: str | None,
) -> None:
    columns = ", ".join(DESCRIPTIVE_COLUMNS)
    placeholders = ", ".join("?" for _ in DESCRIPTIVE_COLUMNS)
    conn.execute(
        f"INSERT INTO peer_profile_versions (peer_type, peer_id, version, observed_at, run_id, "
        f"profile_hash, {columns}, raw_json) VALUES (?, ?, ?, ?, ?, ?, {placeholders}, ?)",
        (
            profile.peer_type,
            profile.peer_id,
            version,
            observed,
            run_id,
            profile.profile_hash,
            *(_value(profile, column) for column in DESCRIPTIVE_COLUMNS),
            profile.raw_json,
        ),
    )


def _volatile_update(
    conn: sqlite3.Connection, profile: PeerProfile, observed: str, full_upgrade: bool
) -> None:
    """Refresh latest-value fields; ``COALESCE`` keeps known values if Telegram omits them."""
    assignments = ["last_seen_at = MAX(last_seen_at, ?)"]
    params: list[object] = [observed]
    for column in ("participants_count", "bot_active_users", "boost_level"):
        assignments.append(f"{column} = COALESCE(?, {column})")
        params.append(_value(profile, column))
    if profile.status_kind is not None:
        assignments += [
            "status_kind = ?",
            "last_online_utc = ?",
            "status_observed_at = ?",
        ]
        params += [profile.status_kind, profile.last_online_utc, observed]
    if full_upgrade:
        assignments.append("is_min = 0")
    conn.execute(
        f"UPDATE peer_profiles SET {', '.join(assignments)} "
        "WHERE peer_type = ? AND peer_id = ?",
        (*params, profile.peer_type, profile.peer_id),
    )


def record_profiles(
    db: Database,
    profiles: Iterable[PeerProfile],
    *,
    run_id: str | None,
    observed_at: datetime,
) -> ProfileStats:
    """Store profiles observed at ``observed_at`` (one transaction)."""
    stats = ProfileStats()
    observed = to_utc_iso(observed_at)
    with db.transaction() as conn:
        for profile in profiles:
            row = conn.execute(
                "SELECT current_version, profile_hash, is_min FROM peer_profiles "
                "WHERE peer_type = ? AND peer_id = ?",
                (profile.peer_type, profile.peer_id),
            ).fetchone()
            if row is None:
                columns = ", ".join(DESCRIPTIVE_COLUMNS + VOLATILE_COLUMNS)
                placeholders = ", ".join(
                    "?" for _ in DESCRIPTIVE_COLUMNS + VOLATILE_COLUMNS
                )
                conn.execute(
                    f"INSERT INTO peer_profiles (peer_type, peer_id, first_seen_at, "
                    f"first_seen_run_id, last_seen_at, current_version, profile_hash, "
                    f"status_observed_at, {columns}) VALUES (?, ?, ?, ?, ?, 1, ?, ?, "
                    f"{placeholders})",
                    (
                        profile.peer_type,
                        profile.peer_id,
                        observed,
                        run_id,
                        observed,
                        profile.profile_hash,
                        observed if profile.status_kind is not None else None,
                        *(
                            _value(profile, column)
                            for column in DESCRIPTIVE_COLUMNS + VOLATILE_COLUMNS
                        ),
                    ),
                )
                _insert_version(conn, profile, 1, observed, run_id)
                stats.new += 1
                continue
            stats.seen += 1
            stored_is_min = bool(row["is_min"])
            if profile.is_min and not stored_is_min:
                # Incomplete data never overwrites a complete profile.
                _volatile_update(conn, profile, observed, full_upgrade=False)
                continue
            if profile.profile_hash != row["profile_hash"]:
                version = int(row["current_version"]) + 1
                assignments = ", ".join(
                    f"{column} = ?" for column in DESCRIPTIVE_COLUMNS
                )
                conn.execute(
                    f"UPDATE peer_profiles SET {assignments}, profile_hash = ?, "
                    "current_version = ? WHERE peer_type = ? AND peer_id = ?",
                    (
                        *(_value(profile, column) for column in DESCRIPTIVE_COLUMNS),
                        profile.profile_hash,
                        version,
                        profile.peer_type,
                        profile.peer_id,
                    ),
                )
                _insert_version(conn, profile, version, observed, run_id)
                stats.changed += 1
            _volatile_update(
                conn,
                profile,
                observed,
                full_upgrade=stored_is_min and not profile.is_min,
            )
    return stats
