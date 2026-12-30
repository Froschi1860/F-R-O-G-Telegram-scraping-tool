"""Channel storage API used by the views and the exporter.

Since Baustein 1 this is a thin facade over the SQLite storage layer
(frog.storage.compat); the function signatures are unchanged.
"""

from frog.backend.core.db import sqlite_db
from frog.storage import compat
from frog.storage.compat import ChannelMeta
from frog.storage.privacy import ExportPrivacy

__all__ = [
    "ChannelMeta",
    "channel_is_known",
    "query_meta_data",
    "save_meta_data",
    "query_msgs",
    "query_msgs_as_list",
    "delete_msgs",
    "delete_channel",
]


def channel_is_known(channel_id: int) -> bool:
    return compat.channel_is_known(sqlite_db, channel_id)


def query_meta_data(channel_id: int, privacy: ExportPrivacy = None) -> ChannelMeta:
    return compat.query_meta_data(sqlite_db, channel_id, privacy)


def save_meta_data(channel_id: int, new_meta: ChannelMeta) -> None:
    compat.save_meta_data(sqlite_db, channel_id, new_meta)


def query_msgs(channel_id: int, privacy: ExportPrivacy = None) -> dict:
    return compat.query_msgs(sqlite_db, channel_id, privacy)


def query_msgs_as_list(channel_id: int, privacy: ExportPrivacy = None) -> list:
    return compat.query_msgs_as_list(sqlite_db, channel_id, privacy)


def delete_msgs(channel_id: int) -> bool:
    return compat.delete_msgs(sqlite_db, channel_id)


def delete_channel(channel_id: int) -> bool:
    return compat.delete_channel(sqlite_db, channel_id)
