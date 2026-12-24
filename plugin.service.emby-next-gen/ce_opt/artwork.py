"""Artwork 307 redirect optimization and WebP dimension parser.

1. Appends `tag={ImageTag}` and bounded `maxWidth`/`quality` query parameters on
   live HTTP 307 redirects so Kodi caches appropriately sized images instead of
   raw multi-MB 4K originals (preventing Thumbnails/ bloat on S905X4 eMMC).
2. Adds pure-stdlib WebP header dimension parsing (VP8, VP8L, VP8X) for
   `helper/artworkcache.py` so WebP posters from Emby 4.8+ don't fail metadata checks.
"""

from __future__ import annotations

import re
import struct
import threading
from typing import Any, Callable
from urllib.parse import urlencode

from . import config

_BACKDROP_TYPES = frozenset(("Backdrop", "Banner"))
_CHAPTER_TYPES = frozenset(("Chapter",))
_ICON_TAG_RE = re.compile(r"<icon>(.*?)</icon>", re.DOTALL)
_DEFAULT_NODE_ICONS = frozenset((
    "DefaultTVShows.png",
    "DefaultMovies.png",
    "DefaultMusicVideos.png",
    "DefaultMusicSongs.png",
    "special://home/addons/plugin.service.emby-next-gen/resources/icon.png",
))
_VIEW_REFRESH_LOCK = threading.Lock()
_VIEW_REFRESH_ACTIVE: dict[str, object] = {}
_VIEW_REFRESH_PENDING: set[str] = set()


def _resize_params(image_type: str) -> dict[str, int]:
    if image_type in _BACKDROP_TYPES:
        width = int(config.get("ce_artwork_backdrop_width", 1920))
    elif image_type in _CHAPTER_TYPES:
        width = 480
    else:
        width = int(config.get("ce_artwork_poster_width", 800))

    params = {}
    if width > 0:
        params["MaxWidth"] = width
    quality = int(config.get("ce_artwork_quality", 85))
    if 50 <= quality < 100:
        params["Quality"] = quality
    return params


def limit_cached_image(params: dict, image_type: str) -> None:
    """Bound cache downloads while retaining stricter upstream limits and image formats."""
    if config.is_enabled("ce_artwork_307_opt"):
        for name, limit in _resize_params(image_type).items():
            params[name] = min(params.get(name, limit), limit)


def build_artwork_redirect_url(
    server_url: str,
    access_token: str,
    emby_id: str,
    image_type: str,
    image_index: str,
    image_tag: str,
    enable_cover_art: bool,
) -> str:
    """Build Emby artwork target URL for 307 redirect in `hooks/webservice.py`."""
    base = f"{server_url}/emby/Items/{emby_id}/Images/{image_type}/{image_index}"
    enhancers = "True" if enable_cover_art else "False"

    if not config.is_enabled("ce_artwork_307_opt"):
        return f"{base}?&api_key={access_token}&EnableImageEnhancers={enhancers}"

    params: list[tuple[str, str]] = [
        ("api_key", str(access_token)),
        ("EnableImageEnhancers", enhancers),
    ]

    tag_clean = str(image_tag or "").strip()
    if tag_clean and tag_clean.lower() not in ("0", "none", "noimage"):
        params.append(("tag", tag_clean))

    for name, limit in _resize_params(image_type).items():
        params.append((name[0].lower() + name[1:], str(limit)))

    return f"{base}?{urlencode(params)}"


def parse_webp_dimensions(data: bytes) -> tuple[int, int]:
    """Parse (width, height) from RIFF WEBP binary data (VP8, VP8L, VP8X).

    Returns `(0, 0)` if `data` is not a valid WebP image or WebP support is disabled.
    """
    if not config.is_enabled("ce_artwork_webp"):
        return 0, 0
    if not data or len(data) < 30:
        return 0, 0
    if data[0:4] != b"RIFF" or data[8:12] != b"WEBP":
        return 0, 0

    chunk = data[12:16]
    try:
        if chunk == b"VP8X" and len(data) >= 30:
            # Canvas width-1 (24-bit LE at bytes 24..27), height-1 (24-bit LE at bytes 27..30)
            w = 1 + (data[24] | (data[25] << 8) | (data[26] << 16))
            h = 1 + (data[27] | (data[28] << 8) | (data[29] << 16))
            return w, h

        if chunk == b"VP8 " and len(data) >= 30:
            # Lossy VP8 bitstream: keyframe start code 0x9d 0x01 0x2a at offset 23..26
            if data[23:26] == b"\x9d\x01\x2a":
                raw_w, raw_h = struct.unpack("<HH", data[26:30])
                return raw_w & 0x3FFF, raw_h & 0x3FFF

        if chunk == b"VP8L" and len(data) >= 25:
            # Lossless VP8L: signature byte 0x2f at offset 20, followed by 14-bit w-1 & 14-bit h-1
            if data[20] == 0x2F:
                bits = struct.unpack("<I", data[21:25])[0]
                w = (bits & 0x3FFF) + 1
                h = ((bits >> 14) & 0x3FFF) + 1
                return w, h
    except Exception:
        return 0, 0

    return 0, 0


def _is_managed_node_icon(icon_text: str) -> bool:
    """Return True if an index.xml <icon> is Emby-managed rather than a manual local override."""
    cleaned = str(icon_text or "").strip()
    if not cleaned or cleaned in _DEFAULT_NODE_ICONS:
        return True
    normalized = cleaned.replace("\\", "/").lower()
    if "127.0.0.1:57342/picture/" in normalized or "127.0.0.1%3a57342%2fpicture%2f" in normalized:
        return True
    if "plugin.service.emby-next-gen/temp/" in normalized:
        return True
    return False


def sync_existing_node_icon(
    file_path: str,
    new_icon_encoded: str,
    *,
    read_fn: Callable[[str], Any],
    write_fn: Callable[[str, bytes], Any],
) -> bool:
    """Update an existing Emby-managed node index.xml <icon> in-place when changed.

    Fail-closed on empty/failed reads or missing <icon> tags so transient I/O
    errors never overwrite an existing (or user-customized) index.xml.
    Returns True iff the file was updated.
    """
    if not config.is_enabled("ce_sync_node_icons"):
        return False

    raw_existing = read_fn(file_path)
    if isinstance(raw_existing, (bytes, bytearray)):
        existing_text = bytes(raw_existing).decode("utf-8", errors="replace")
    else:
        existing_text = str(raw_existing or "")

    if not existing_text.strip():
        return False

    match = _ICON_TAG_RE.search(existing_text)
    if match is None:
        return False

    current_icon = match.group(1)
    if current_icon == new_icon_encoded:
        return False

    if not _is_managed_node_icon(current_icon):
        return False

    updated_text = _ICON_TAG_RE.sub(lambda _m: f"<icon>{new_icon_encoded}</icon>", existing_text, count=1)
    write_fn(file_path, updated_text.encode("utf-8"))
    return True


def maybe_refresh_changed_view_nodes(
    views_obj: Any,
    library_changed_data: Any,
    *,
    start_thread_fn: Callable[[Callable[..., Any], tuple[Any, ...]], Any],
    is_shutdown_fn: Callable[[], bool] | None = None,
    log_fn: Callable[[str, int], Any] | None = None,
) -> bool:
    """Refresh library view icons asynchronously when WebSocket LibraryChanged updates a view ID."""
    if not config.is_enabled("ce_sync_node_icons"):
        return False
    if is_shutdown_fn is not None and is_shutdown_fn():
        return False
    if views_obj is None or not isinstance(library_changed_data, dict):
        return False

    items_updated = library_changed_data.get("ItemsUpdated") or ()
    snapshot_fn = getattr(views_obj, "get_view_items_snapshot", None)
    if callable(snapshot_fn):
        view_items = snapshot_fn() or {}
    else:
        raw_view_items = getattr(views_obj, "ViewItems", None) or {}
        view_items = dict(list(raw_view_items.items()))
    if not items_updated or not view_items:
        return False

    view_keys = {str(k) for k in view_items}
    if not any(str(item_id) in view_keys for item_id in items_updated):
        return False

    server_data = getattr(views_obj, "ServerData", None)
    server_id = str(server_data.get("ServerId", "")) if isinstance(server_data, dict) else ""
    token = object()

    with _VIEW_REFRESH_LOCK:
        if server_id in _VIEW_REFRESH_ACTIVE:
            _VIEW_REFRESH_PENDING.add(server_id)
            return True
        _VIEW_REFRESH_ACTIVE[server_id] = token

    def _worker() -> None:
        try:
            while True:
                if is_shutdown_fn is not None and is_shutdown_fn():
                    break
                try:
                    views_obj.update_views()
                    if is_shutdown_fn is not None and is_shutdown_fn():
                        break
                    views_obj.update_nodes()
                except Exception as exc:
                    if log_fn is not None:
                        log_fn(f"EMBY.ce_opt.artwork: library node icon refresh failed: {exc}", 2)
                with _VIEW_REFRESH_LOCK:
                    if server_id in _VIEW_REFRESH_PENDING and (is_shutdown_fn is None or not is_shutdown_fn()):
                        _VIEW_REFRESH_PENDING.discard(server_id)
                        continue
                    if _VIEW_REFRESH_ACTIVE.get(server_id) is token:
                        _VIEW_REFRESH_ACTIVE.pop(server_id, None)
                    break
        finally:
            with _VIEW_REFRESH_LOCK:
                if _VIEW_REFRESH_ACTIVE.get(server_id) is token:
                    _VIEW_REFRESH_ACTIVE.pop(server_id, None)
                    _VIEW_REFRESH_PENDING.discard(server_id)

    try:
        start_thread_fn(_worker, ())
    except Exception:
        with _VIEW_REFRESH_LOCK:
            if _VIEW_REFRESH_ACTIVE.get(server_id) is token:
                _VIEW_REFRESH_ACTIVE.pop(server_id, None)
                _VIEW_REFRESH_PENDING.discard(server_id)
        return False
    return True
