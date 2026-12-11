"""Channel references (``@name``, ``t.me/name``, numeric ID) to channel IDs.

References already in the name-ID map are taken from the database without a
request: Telegram limits how often usernames may be resolved, and repeated
runs (monitoring, background runs) would otherwise hit that limit. The
Telethon session still knows the channel from the first resolution.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from frog.collection.timeutil import utc_now
from frog.storage import channels as channel_store
from frog.storage.database import Database


async def resolve_refs(
    db: Database,
    client: Any,
    refs: Sequence[str],
    *,
    use_stored: bool = True,
    on_error: Callable[[str, BaseException], None] = lambda ref, exc: None,
) -> list[int]:
    channel_ids: list[int] = []
    for ref in refs:
        stored = channel_store.get_mapping(db, ref) if use_stored else None
        if stored is not None:
            channel_ids.append(int(stored))
            continue
        try:
            entity = await client.get_entity(
                int(ref) if ref.lstrip("-").isdigit() else ref
            )
        except Exception as exc:
            on_error(ref, exc)
            continue
        channel_id = int(entity.id)
        now = utc_now()
        channel_store.ensure_channel(db, channel_id, now)
        channel_store.add_ref(db, channel_id, ref, now)
        if channel_store.get_mapping(db, ref) is None:
            channel_store.save_mapping(db, ref, channel_id, now)
        channel_ids.append(channel_id)
    return list(dict.fromkeys(channel_ids))
