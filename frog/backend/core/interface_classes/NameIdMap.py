"""Name-ID map API (facade over frog.storage.compat, signatures unchanged)."""

from frog.backend.core.db import sqlite_db
from frog.storage import compat
from frog.storage.compat import NameIdMap

__all__ = [
    "NameIdMap",
    "query_name_id_mapping",
    "save_name_id_mapping",
    "delete_mappings_by_id",
    "query_all_mappings_sorted_by_ref",
]


def query_name_id_mapping(channel_ref: str) -> NameIdMap:
    return compat.query_name_id_mapping(sqlite_db, channel_ref)


def save_name_id_mapping(mapping: NameIdMap) -> None:
    compat.save_name_id_mapping(sqlite_db, mapping)


def delete_mappings_by_id(channel_id: int) -> bool:
    return compat.delete_mappings_by_id(sqlite_db, channel_id)


def query_all_mappings_sorted_by_ref():
    return compat.query_all_mappings_sorted_by_ref(sqlite_db)
