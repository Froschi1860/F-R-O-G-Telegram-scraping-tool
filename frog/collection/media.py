"""Media metadata from Telegram message dicts (no download required).

Telegram identifies every uploaded photo and document by a stable ID. A
forwarded or re-posted file keeps that ID, so ``tg_file_id`` traces the
same video or image across channels even when the files themselves are not
downloaded. The metadata (type, MIME type, size, duration, dimensions, file
name) remains available after the message itself has been deleted.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# Download categories the researcher can select.
MEDIA_CATEGORIES = frozenset(
    {"photo", "video", "video_note", "gif", "voice", "audio", "sticker", "document"}
)


@dataclass(frozen=True)
class MediaInfo:
    category: str  # one of MEDIA_CATEGORIES
    tg_file_kind: str  # 'photo' | 'document'
    tg_file_id: int
    mime_type: str | None
    size_bytes: int | None
    duration_s: float | None
    width: int | None
    height: int | None
    file_name: str | None


def _kind(value: Any) -> str | None:
    if isinstance(value, Mapping):
        kind = value.get("_", value.get("type"))
        return kind if isinstance(kind, str) else None
    return None


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _photo_size(sizes: Any) -> tuple[int | None, int | None, int | None]:
    """Largest photo size: (width, height, bytes)."""
    best: tuple[int | None, int | None, int | None] = (None, None, None)
    best_area = -1
    for size in sizes or []:
        if not isinstance(size, Mapping):
            continue
        width, height = _number(size.get("w")), _number(size.get("h"))
        nbytes = _number(size.get("size"))
        progressive = size.get("sizes")
        if nbytes is None and isinstance(progressive, list) and progressive:
            nbytes = max(v for v in progressive if isinstance(v, int))
        area = (width or 0) * (height or 0)
        if area > best_area:
            best, best_area = (width, height, nbytes), area
    return best


def media_info(message: Mapping[str, Any]) -> MediaInfo | None:
    """Metadata of the photo or document attached to a message, if any."""
    media = message.get("media")
    if not isinstance(media, Mapping):
        return None
    kind = _kind(media)
    if kind == "MessageMediaPhoto":
        photo = media.get("photo")
        if not isinstance(photo, Mapping) or _number(photo.get("id")) is None:
            return None
        width, height, nbytes = _photo_size(photo.get("sizes"))
        return MediaInfo(
            "photo",
            "photo",
            int(photo["id"]),
            "image/jpeg",
            nbytes,
            None,
            width,
            height,
            None,
        )
    if kind != "MessageMediaDocument":
        return None
    document = media.get("document")
    if not isinstance(document, Mapping) or _number(document.get("id")) is None:
        return None
    attributes = [a for a in document.get("attributes") or [] if isinstance(a, Mapping)]
    by_kind = {_kind(a): a for a in attributes}
    duration: float | None = None
    width = height = None
    file_name = None
    if "DocumentAttributeFilename" in by_kind:
        name = by_kind["DocumentAttributeFilename"].get("file_name")
        file_name = name if isinstance(name, str) else None
    for size_kind in ("DocumentAttributeVideo", "DocumentAttributeImageSize"):
        if size_kind in by_kind:
            width = _number(by_kind[size_kind].get("w"))
            height = _number(by_kind[size_kind].get("h"))
            break
    for duration_kind in ("DocumentAttributeVideo", "DocumentAttributeAudio"):
        value = by_kind.get(duration_kind, {}).get("duration")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            duration = float(value)
            break
    audio = by_kind.get("DocumentAttributeAudio")
    video = by_kind.get("DocumentAttributeVideo")
    if media.get("voice") or (audio is not None and audio.get("voice")):
        category = "voice"
    elif media.get("round") or (video is not None and video.get("round_message")):
        category = "video_note"
    elif "DocumentAttributeSticker" in by_kind:
        category = "sticker"
    elif "DocumentAttributeAnimated" in by_kind:
        category = "gif"
    elif video is not None or media.get("video"):
        category = "video"
    elif audio is not None:
        category = "audio"
    else:
        category = "document"
    mime = document.get("mime_type")
    return MediaInfo(
        category,
        "document",
        int(document["id"]),
        mime if isinstance(mime, str) else None,
        _number(document.get("size")),
        duration,
        width,
        height,
        file_name,
    )
