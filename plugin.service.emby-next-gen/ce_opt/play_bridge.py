"""Playback metadata bridge for YoPlayer skin & lazy skip-dialog loader.

Publishes in-memory playback facts (source kind, EmbyFolder, sanitized path,
byte size, LAN-vs-public flag) to `Window(10000)` `YoEmby.Play.*` properties
so companion skins such as YoPlayer can render playback source badges and file
sizes in 0ms without spawning extra SQLite connections during playback start.

Pure Python with optional Kodi imports so it can be unit-tested offline.
"""

from __future__ import annotations

import ipaddress
import json
import re
import threading
from typing import Any
from urllib.parse import unquote, urlparse

from . import config as ce_config

SCHEMA_VERSION = "1"
PROP_PREFIX = "YoEmby.Play."
BRIDGE_KEYS = (
    "Snapshot",
    "Schema",
    "Gen",
    "ItemId",
    "KodiId",
    "Type",
    "RealPath",
    "Folder",
    "SourceKind",
    "ServerIsLan",
    "SizeBytes",
)
_BRIDGE_LOCK = threading.RLock()
_BRIDGE_GEN = 0

_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)
_USERINFO_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@]+)@")
_EMBY_FOLDER_TABLES = {
    "movie": "Movie",
    "episode": "Episode",
    "video": "Video",
    "videoversion": "Video",
}


def is_lan_host(host: str | None) -> bool | None:
    """Return True for RFC1918/loopback/link-local/LAN hosts, False for public hosts."""
    h = str(host or "").strip().strip("[]").rstrip(".").lower()
    if not h:
        return None
    try:
        ip = ipaddress.ip_address(h)
        return any(ip in net for net in _LAN_NETWORKS if ip.version == net.version)
    except ValueError:
        pass
    if h == "localhost" or "." not in h:
        return True
    if h.endswith((".local", ".lan", ".home", ".internal", ".arpa", ".localhost")):
        return True
    return False


def is_lan_server_url(server_url: str | None) -> bool | None:
    """Inspect a ServerUrl and return True (LAN), False (public), or None (unknown)."""
    raw = str(server_url or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    return is_lan_host(parsed.hostname)


def sanitize_real_path(path: str | None) -> str:
    """Strip URL query tokens/fragments and embedded user:pass@ credentials."""
    text = str(path or "").strip()
    if not text:
        return ""
    low = text.lower()
    if low.startswith(("http://", "https://", "dav://", "davs://")):
        text = text.split("?", 1)[0].split("#", 1)[0]
    text = _USERINFO_RE.sub(r"\1", text)
    return text


def classify_source(
    real_path: str | None,
    emby_folder: str | None = "",
    server_url: str | None = "",
) -> tuple[str, bool | None]:
    """Classify playback source into ('cloud'|'local'|'online', server_is_lan)."""
    folder = str(emby_folder or "").strip()
    raw = str(real_path or "").strip()
    low_raw = raw.lower()
    server_is_lan = is_lan_server_url(server_url)

    if folder.lower().endswith(".strm"):
        return "cloud", server_is_lan
    if low_raw.startswith(("dav://", "davs://")):
        return "cloud", server_is_lan
    if low_raw.startswith(("smb://", "nfs://", "\\\\", "//")):
        return "local", server_is_lan
    if low_raw.startswith(("http://", "https://")):
        if folder:
            low_f = folder.lower()
            if low_f.startswith(("dav://", "davs://")):
                return "cloud", server_is_lan
            if low_f.startswith(("smb://", "nfs://", "\\\\", "//")):
                return "local", server_is_lan
            if not low_f.startswith(("http://", "https://")):
                return ("online" if server_is_lan is False else "local"), server_is_lan
        return "online", server_is_lan
    if server_is_lan is False:
        return "online", server_is_lan
    return "local", server_is_lan


def _default_window():
    try:
        import xbmcgui  # type: ignore

        return xbmcgui.Window(10000)
    except Exception:
        return None


def _lookup_emby_folder(dbio, server_id: str, media_type: str, emby_id: Any) -> str:
    """Best-effort read-only EmbyFolder lookup via existing YoEmby DB pool."""
    table = _EMBY_FOLDER_TABLES.get(str(media_type or "").lower())
    if not dbio or not server_id or not table or not emby_id:
        return ""
    emby_db = None
    try:
        emby_db = dbio.DBOpenRO(server_id, "ce_play_bridge")
        cursor = getattr(emby_db, "cursor", None)
        if cursor is None:
            return ""
        cursor.execute(f"SELECT EmbyFolder FROM {table} WHERE EmbyId = ? LIMIT 1", (str(emby_id),))
        row = cursor.fetchone()
        return str(row[0]).strip() if (row and row[0]) else ""
    except Exception:
        return ""
    finally:
        if emby_db is not None:
            try:
                dbio.DBCloseRO(server_id, "ce_play_bridge")
            except Exception:
                pass


def build_bridge_properties(
    metadata: dict[str, Any],
    emby_servers: dict[str, Any] | None = None,
    emby_folder: str = "",
) -> dict[str, str]:
    """Build the pure string dict for Window(10000) YoEmby.Play.* properties."""
    if not isinstance(metadata, dict):
        return {}
    sources = metadata.get("MediaSources") or []
    idx = int(metadata.get("SelectionIndexMediaSource") or 0)
    if idx < 0 or idx >= len(sources):
        idx = 0
    selected = sources[idx][0] if (sources and sources[idx]) else {}
    raw_path = selected.get("Path") or ""
    raw_size = selected.get("Size") or 0
    try:
        size_int = int(float(raw_size))
    except (TypeError, ValueError):
        size_int = 0

    server_id = str(metadata.get("ServerId") or "")
    server_url = ""
    if emby_servers and server_id in emby_servers:
        sdata = getattr(emby_servers[server_id], "ServerData", None) or {}
        server_url = str(sdata.get("ServerUrl") or sdata.get("ManualAddress") or "")

    folder = str(emby_folder or metadata.get("EmbyFolder") or "").strip()
    clean_path = sanitize_real_path(raw_path)
    source_kind, server_is_lan = classify_source(raw_path, emby_folder=folder, server_url=server_url)
    lan_flag = "" if server_is_lan is None else ("1" if server_is_lan else "0")

    return {
        "Schema": SCHEMA_VERSION,
        "ItemId": str(metadata.get("EmbyId") or ""),
        "KodiId": str(metadata.get("KodiId") or ""),
        "Type": str(metadata.get("Type") or ""),
        "RealPath": clean_path,
        "Folder": sanitize_real_path(folder),
        "SourceKind": source_kind,
        "ServerIsLan": lan_flag,
        "SizeBytes": str(size_int) if size_int > 0 else "",
    }


def publish_from_metadata(
    metadata: dict[str, Any],
    emby_servers: dict[str, Any] | None = None,
    dbio=None,
    window=None,
) -> dict[str, str]:
    """Atomically publish YoEmby.Play.* properties when ce_play_bridge is enabled."""
    global _BRIDGE_GEN
    if not ce_config.is_enabled("ce_play_bridge"):
        return {}
    folder = str(metadata.get("EmbyFolder") or "").strip() if isinstance(metadata, dict) else ""
    if not folder and dbio is not None and isinstance(metadata, dict):
        folder = _lookup_emby_folder(
            dbio,
            str(metadata.get("ServerId") or ""),
            str(metadata.get("Type") or ""),
            metadata.get("EmbyId"),
        )
    props = build_bridge_properties(metadata, emby_servers=emby_servers, emby_folder=folder)
    if not props:
        return {}
    win = window if window is not None else _default_window()
    with _BRIDGE_LOCK:
        _BRIDGE_GEN += 1
        props["Gen"] = str(_BRIDGE_GEN)
        snapshot = json.dumps(props, ensure_ascii=False, separators=(",", ":"))
        if win is not None:
            # Invalidate Schema before mutating legacy keys, then commit Snapshot & Schema last.
            win.clearProperty(PROP_PREFIX + "Schema")
            for key in ("Gen", "ItemId", "KodiId", "Type", "RealPath", "Folder", "SourceKind", "ServerIsLan", "SizeBytes"):
                full_key = PROP_PREFIX + key
                value = props.get(key, "")
                if value:
                    win.setProperty(full_key, value)
                else:
                    win.clearProperty(full_key)
            win.setProperty(PROP_PREFIX + "Snapshot", snapshot)
            win.setProperty(PROP_PREFIX + "Schema", props["Schema"])
    return props


def _normalize_native_path(path: Any) -> str:
    """Normalize UNC Windows paths to smb:// style for cross-matching with Kodi paths."""
    text = str(path or "").strip()
    if not text:
        return ""
    if text.startswith("\\\\"):
        return text.replace("\\\\", "smb://", 1).replace("\\\\", "\\").replace("\\", "/")
    return text.replace("\\", "/")


def _path_match_key(path: Any) -> str:
    """Return a percent-decoded, lowercase normalized key for native path matching."""
    norm = _normalize_native_path(path)
    if not norm:
        return ""
    try:
        norm = unquote(norm)
    except Exception:
        pass
    return norm.lower()


def _select_native_source(
    media_sources: Any,
    media_source_id: Any = None,
    full_path: str = "",
) -> tuple[str, int]:
    """Match a MediaSources tuple/dict row and return (normalized_source_path, size_bytes)."""
    if not media_sources:
        return "", 0

    rows: list[tuple[str, str, int]] = []
    for row in media_sources:
        if isinstance(row, dict):
            ms_id = str(row.get("Id") or row.get("MediaSourceId") or "")
            ms_path = str(row.get("Path") or "")
            raw_size = row.get("Size") or 0
        elif isinstance(row, (list, tuple)) and len(row) >= 5:
            ms_id = str(row[1] or "")
            ms_path = str(row[2] or "")
            raw_size = row[4] or 0
        else:
            continue
        try:
            size_int = int(float(raw_size))
        except (TypeError, ValueError):
            size_int = 0
        rows.append((ms_id, ms_path, max(0, size_int)))

    if not rows:
        return "", 0

    if media_source_id not in (None, ""):
        target_id = str(media_source_id).strip().lower()
        for ms_id, ms_path, size_int in rows:
            if ms_id.strip().lower() == target_id:
                return _normalize_native_path(ms_path), size_int

    norm_full = _path_match_key(full_path)
    if norm_full:
        for _ms_id, ms_path, size_int in rows:
            norm_cand = _path_match_key(ms_path)
            if norm_cand and norm_cand == norm_full:
                return _normalize_native_path(ms_path), size_int
        for _ms_id, ms_path, size_int in rows:
            norm_cand = _path_match_key(ms_path)
            if not norm_cand:
                continue
            cand_tail = norm_cand.lstrip("/")
            full_tail = norm_full.lstrip("/")
            if norm_full.endswith("/" + cand_tail) or norm_cand.endswith("/" + full_tail):
                return _normalize_native_path(ms_path), size_int
        full_base = norm_full.rsplit("/", 1)[-1]
        if full_base:
            base_matches = [
                (_normalize_native_path(ms_path), size_int)
                for _ms_id, ms_path, size_int in rows
                if _path_match_key(ms_path).rsplit("/", 1)[-1] == full_base
            ]
            if len(base_matches) == 1:
                return base_matches[0]

    if len(rows) == 1:
        return _normalize_native_path(rows[0][1]), rows[0][2]
    return "", 0


def publish_from_native(
    server_id: Any,
    emby_id: Any,
    kodi_id: Any,
    media_type: Any,
    queued_path: str,
    full_path: str = "",
    media_sources: Any = None,
    media_source_id: Any = None,
    emby_servers: dict[str, Any] | None = None,
    dbio=None,
    window=None,
) -> dict[str, str]:
    """Publish YoEmby.Play.* properties for native / path-substituted playback."""
    if not ce_config.is_enabled("ce_play_bridge"):
        return {}
    if emby_id in (None, "") and kodi_id in (None, ""):
        return {}

    lookup_path = str(queued_path or full_path or "").strip()
    matched_path, size_bytes = _select_native_source(
        media_sources,
        media_source_id=media_source_id,
        full_path=lookup_path,
    )
    # Single-version / unchanged playback keeps Kodi's active path (`queued_path`);
    # after a multiversion switch (`queued_path == ""`), prefer the newly chosen MediaSource path.
    effective_path = str(queued_path or "").strip() or matched_path or str(full_path or "").strip()
    norm_type = str(media_type or "").strip().lower()
    metadata = {
        "ServerId": str(server_id or ""),
        "EmbyId": str(emby_id or ""),
        "KodiId": str(kodi_id or ""),
        "Type": norm_type,
        "SelectionIndexMediaSource": 0,
        "MediaSources": [[{"Path": effective_path, "Size": size_bytes}]],
    }
    return publish_from_metadata(metadata, emby_servers=emby_servers, dbio=dbio, window=window)


def clear(window=None, expected_item_id: Any = None) -> bool:
    """Atomically clear YoEmby.Play.* properties when playback stops.

    When `expected_item_id` is supplied (seamless switch from Item A to Item B),
    refuse to wipe if Item B has already published a different ItemId.
    """
    win = window if window is not None else _default_window()
    if win is None:
        return False
    with _BRIDGE_LOCK:
        if expected_item_id not in (None, ""):
            try:
                current_id = str(win.getProperty(PROP_PREFIX + "ItemId") or "")
                if current_id and current_id != str(expected_item_id):
                    return False
            except Exception:
                pass
        for key in BRIDGE_KEYS:
            try:
                win.clearProperty(PROP_PREFIX + key)
            except Exception:
                pass
        return True


class LazySkipDialogProxy:
    """Defer Kodi XML dialog instantiation until show() is actually called."""

    def __init__(self, factory):
        self._factory = factory
        self._instance = None
        self._jump_fn = None

    @property
    def dialog_open(self) -> bool:
        return bool(self._instance is not None and getattr(self._instance, "dialog_open", False))

    def set_JumpFunction(self, fn) -> None:
        self._jump_fn = fn
        if self._instance is not None:
            self._instance.set_JumpFunction(fn)

    def _ensure(self):
        if self._instance is None:
            self._instance = self._factory()
            if self._jump_fn is not None:
                self._instance.set_JumpFunction(self._jump_fn)
        return self._instance

    def show(self) -> None:
        self._ensure().show()

    def close(self) -> None:
        if self._instance is not None:
            self._instance.close()
