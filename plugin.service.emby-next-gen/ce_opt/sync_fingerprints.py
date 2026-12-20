"""Incremental sync metadata fingerprinting with two-phase commit and gzip persistence.

Computes deterministic v4 SHA-1 digests of all Emby metadata + UserData fields written
to Kodi DB (excluding volatile server fields like Etag/DateModified) so unchanged
season pushes from WebSocket LibraryChanged skip redundant SQLite UPDATE storms.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from . import config, sync_stats

_MAX_FINGERPRINTS = 25000
_FP_SCHEMA_VERSION = 4
_FP_DEFAULT_SPECIAL_PATH = "special://profile/addon_data/plugin.service.emby-next-gen/ce_fingerprints.json.gz"
_FP_LOCK = threading.Lock()
_FP_IO_LOCK = threading.Lock()
_FINGERPRINTS: OrderedDict[tuple[str, str], str] = OrderedDict()
_FP_STAGED: set[tuple[str, str]] = set()
_FP_TOMBSTONES: set[tuple[str, str]] = set()
_FP_CLEARED_SERVERS: set[str] = set()
_FP_STORE_PATH: Path | None = None
_FP_LOADED: bool = False
_FP_DIRTY: bool = False
_FP_GEN: int = 0

_FINGERPRINT_TYPES = frozenset(("Episode", "Movie", "Series", "Season", "Video"))


def reset_fingerprint_state() -> None:
    """Clear in-memory fingerprint caches and persistence flags."""
    global _FP_STORE_PATH, _FP_LOADED, _FP_DIRTY, _FP_GEN
    with _FP_LOCK:
        _FINGERPRINTS.clear()
        _FP_STAGED.clear()
        _FP_TOMBSTONES.clear()
        _FP_CLEARED_SERVERS.clear()
        _FP_STORE_PATH = None
        _FP_LOADED = False
        _FP_DIRTY = False
        _FP_GEN = 0


def configure_fingerprint_store(path: str | Path | None) -> None:
    """Set explicit persistence path for fingerprints (useful in tests/CLI)."""
    global _FP_STORE_PATH, _FP_LOADED
    with _FP_LOCK:
        _FP_STORE_PATH = Path(path) if path else None
        _FP_LOADED = False


def _resolve_store_path(path: str | Path | None = None) -> Path | None:
    if path:
        return Path(path)
    if _FP_STORE_PATH is not None:
        return _FP_STORE_PATH
    try:
        import xbmcvfs  # type: ignore

        resolved = xbmcvfs.translatePath(_FP_DEFAULT_SPECIAL_PATH)
        return Path(resolved) if resolved else None
    except Exception:
        return None


def _finish_load_empty() -> int:
    global _FP_LOADED
    with _FP_LOCK:
        _FP_LOADED = True
        _FP_TOMBSTONES.clear()
        _FP_CLEARED_SERVERS.clear()
    return 0


def load_fingerprints(path: str | Path | None = None) -> int:
    """Load persisted item fingerprints from gzip-compressed JSON if available."""
    global _FP_LOADED
    if not config.is_enabled("ce_sync_fingerprint"):
        return 0
    store_path = _resolve_store_path(path)
    with _FP_IO_LOCK:
        if store_path is None or not store_path.is_file():
            return _finish_load_empty()

        try:
            with gzip.open(store_path, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return _finish_load_empty()

        if not isinstance(data, dict) or data.get("v") != _FP_SCHEMA_VERSION:
            return _finish_load_empty()
        entries = data.get("items")
        if not isinstance(entries, list):
            return _finish_load_empty()

        loaded = 0
        with _FP_LOCK:
            for entry in entries:
                if not isinstance(entry, (list, tuple)) or len(entry) != 3:
                    continue
                sid, iid, digest = entry
                if not sid or not iid or not isinstance(digest, str):
                    continue
                sid_s = str(sid)
                key = (sid_s, str(iid))
                # Respect invalidations / server clears that happened before or during load
                if sid_s in _FP_CLEARED_SERVERS or key in _FP_TOMBSTONES:
                    continue
                # Never overwrite a newer in-memory digest from the current session
                if key not in _FINGERPRINTS:
                    _FINGERPRINTS[key] = digest
                    loaded += 1
            while len(_FINGERPRINTS) > _MAX_FINGERPRINTS:
                _FINGERPRINTS.popitem(last=False)
            _FP_LOADED = True
            _FP_TOMBSTONES.clear()
            _FP_CLEARED_SERVERS.clear()

    if loaded:
        sync_stats.inc_stat("fingerprint_loaded", loaded)
    return loaded


def _ensure_loaded() -> None:
    if not _FP_LOADED:
        load_fingerprints()


def discard_staged_fingerprints(server_id: str | None = None) -> int:
    """Drop uncommitted staged fingerprints (e.g. if a DB transaction rolled back)."""
    sid = str(server_id) if server_id is not None else None
    removed = 0
    with _FP_LOCK:
        to_drop = [k for k in _FP_STAGED if sid is None or k[0] == sid]
        for key in to_drop:
            _FP_STAGED.discard(key)
            _FINGERPRINTS.pop(key, None)
            removed += 1
    return removed


def save_fingerprints(
    path: str | Path | None = None,
    force: bool = False,
    publish_staged: bool = True,
    server_id: str | None = None,
) -> bool:
    """Atomically persist committed item fingerprints to disk when dirty.

    Serialized with `_FP_IO_LOCK` and guarded by `_FP_GEN` so concurrent saves
    cannot overwrite newer state with an older snapshot or falsely clear `_FP_DIRTY`.
    When `publish_staged=False` (e.g. abrupt shutdown), entries still staged in an
    uncommitted DB transaction are strictly excluded from the persisted snapshot.
    """
    global _FP_DIRTY, _FP_GEN
    if not config.is_enabled("ce_sync_fingerprint"):
        return False
    store_path = _resolve_store_path(path)
    if store_path is None:
        return False

    _ensure_loaded()

    sid_filter = str(server_id) if server_id is not None else None
    with _FP_IO_LOCK:
        with _FP_LOCK:
            if publish_staged:
                if sid_filter is None:
                    if _FP_STAGED:
                        _FP_STAGED.clear()
                        _FP_DIRTY = True
                        _FP_GEN += 1
                else:
                    released = [k for k in _FP_STAGED if k[0] == sid_filter]
                    if released:
                        for k in released:
                            _FP_STAGED.discard(k)
                        _FP_DIRTY = True
                        _FP_GEN += 1
            if not force and not _FP_DIRTY:
                return False
            snap_gen = _FP_GEN
            snapshot = [
                [sid, iid, digest]
                for (sid, iid), digest in _FINGERPRINTS.items()
                if (sid, iid) not in _FP_STAGED
            ]

        payload = {"v": _FP_SCHEMA_VERSION, "items": snapshot}
        tmp_path = store_path.with_suffix(
            store_path.suffix + f".{os.getpid()}.{threading.get_ident()}.{snap_gen}.tmp"
        )
        try:
            store_path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(tmp_path, "wt", encoding="utf-8", compresslevel=3) as fh:
                json.dump(payload, fh, separators=(",", ":"), ensure_ascii=True)
            os.replace(tmp_path, store_path)
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            return False

        with _FP_LOCK:
            if _FP_GEN == snap_gen and not _FP_STAGED:
                _FP_DIRTY = False

    sync_stats.inc_stat("fingerprint_saved")
    return True


def compute_item_fingerprint(item: dict[str, Any]) -> str:
    """Compute a deterministic SHA-1 digest of all Emby item fields written to Kodi DB."""
    media_sources_sig = []
    for ms in item.get("MediaSources") or ():
        if not isinstance(ms, dict):
            continue
        streams_sig = [
            (
                s.get("Type"),
                s.get("Index"),
                s.get("Codec"),
                s.get("Profile"),
                s.get("Width"),
                s.get("Height"),
                s.get("BitRate"),
                s.get("Channels"),
                s.get("Language"),
                s.get("DisplayTitle"),
                s.get("VideoRange"),
                s.get("VideoRangeType"),
                s.get("ExtendedVideoSubType"),
                s.get("IsExternal"),
                s.get("IsDefault"),
                s.get("IsForced"),
            )
            for s in (ms.get("MediaStreams") or ())
            if isinstance(s, dict)
        ]
        chapters_sig = [
            (c.get("StartPositionTicks"), c.get("Name"), c.get("MarkerType"), c.get("ImageTag"))
            for c in (ms.get("Chapters") or ())
            if isinstance(c, dict)
        ]
        media_sources_sig.append(
            (
                ms.get("Id"),
                ms.get("Path"),
                ms.get("Name"),
                ms.get("Size"),
                ms.get("RunTimeTicks"),
                ms.get("Container"),
                streams_sig,
                chapters_sig,
            )
        )

    ud = item.get("UserData") or {}
    userdata_sig = (
        ud.get("Played"),
        ud.get("PlayCount"),
        ud.get("PlaybackPositionTicks"),
        ud.get("IsFavorite"),
        ud.get("LastPlayedDate"),
    )

    people_sig = [
        (p.get("Id"), p.get("Name"), p.get("Type"), p.get("Role"), p.get("PrimaryImageTag"))
        for p in (item.get("People") or ())
        if isinstance(p, dict)
    ]

    chapters_top = [
        (c.get("StartPositionTicks"), c.get("Name"), c.get("MarkerType"), c.get("ImageTag"))
        for c in (item.get("Chapters") or ())
        if isinstance(c, dict)
    ]

    payload = {
        "Id": item.get("Id"),
        "Type": item.get("Type"),
        "LibraryId": item.get("LibraryId"),
        "ParentId": item.get("ParentId"),
        "ExtraType": item.get("ExtraType"),
        "Status": item.get("Status"),
        "Name": item.get("Name"),
        "OriginalTitle": item.get("OriginalTitle"),
        "SortName": item.get("SortName"),
        "Overview": item.get("Overview"),
        "ShortOverview": item.get("ShortOverview"),
        "Tagline": item.get("Tagline"),
        "Taglines": item.get("Taglines"),
        "ProductionLocations": item.get("ProductionLocations"),
        "ProductionYear": item.get("ProductionYear"),
        "PremiereDate": item.get("PremiereDate"),
        "DateCreated": item.get("DateCreated"),
        "RunTimeTicks": item.get("RunTimeTicks"),
        "CommunityRating": item.get("CommunityRating"),
        "CriticRating": item.get("CriticRating"),
        "OfficialRating": item.get("OfficialRating"),
        "IndexNumber": item.get("IndexNumber"),
        "ParentIndexNumber": item.get("ParentIndexNumber"),
        "SortIndexNumber": item.get("SortIndexNumber"),
        "SortParentIndexNumber": item.get("SortParentIndexNumber"),
        "PartCount": item.get("PartCount"),
        "SeriesId": item.get("SeriesId"),
        "SeriesName": item.get("SeriesName"),
        "SeriesPrimaryImageTag": item.get("SeriesPrimaryImageTag"),
        "SeasonId": item.get("SeasonId"),
        "Path": item.get("Path"),
        "Container": item.get("Container"),
        "PresentationUniqueKey": item.get("PresentationUniqueKey"),
        "ImageTags": item.get("ImageTags"),
        "BackdropImageTags": item.get("BackdropImageTags"),
        "ParentLogoImageTag": item.get("ParentLogoImageTag"),
        "ParentLogoItemId": item.get("ParentLogoItemId"),
        "ParentBackdropImageTags": item.get("ParentBackdropImageTags"),
        "ParentBackdropItemId": item.get("ParentBackdropItemId"),
        "ParentThumbImageTag": item.get("ParentThumbImageTag"),
        "ParentThumbItemId": item.get("ParentThumbItemId"),
        "ProviderIds": item.get("ProviderIds"),
        "Genres": item.get("Genres"),
        "GenreItems": item.get("GenreItems"),
        "Studios": item.get("Studios"),
        "TagItems": item.get("TagItems"),
        "SpecialFeatureCount": item.get("SpecialFeatureCount"),
        "LocalTrailerCount": item.get("LocalTrailerCount"),
        "RemoteTrailers": item.get("RemoteTrailers"),
        "People": people_sig,
        "MediaSources": media_sources_sig,
        "Chapters": chapters_top,
        "UserData": userdata_sig,
        "_ce_avdv": bool(config.is_enabled("ce_avdvplus_badges")),
        "_ce_skip_bm": bool(config.is_enabled("ce_skip_chapter_bookmarks")),
        "_ce_mv": str(config.get("ce_multiversion_policy", "prefer_local")),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def check_or_prepare_fingerprint(
    server_id: str,
    item: dict[str, Any],
    incremental_sync: Any,
    sqls: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Check whether an incremental update item is unchanged BEFORE mutation."""
    global _FP_DIRTY, _FP_GEN
    if not config.is_enabled("ce_sync_fingerprint"):
        return False, None

    _ensure_loaded()

    item_type = item.get("Type")
    item_id = item.get("Id")
    if item_type not in _FINGERPRINT_TYPES or not item_id:
        return False, None

    digest = compute_item_fingerprint(item)
    if not incremental_sync:
        return False, digest

    key = (str(server_id), str(item_id))
    has_emby_sql = bool(sqls and "emby" in sqls and sqls["emby"] is not None)
    with _FP_LOCK:
        cached = _FINGERPRINTS.get(key)
        hit = cached is not None and cached == digest
        if hit and not has_emby_sql:
            _FINGERPRINTS.move_to_end(key)
            sync_stats.inc_stat("fingerprint_skipped")
            return True, digest

    if hit:
        try:
            exists_in_db = bool(sqls["emby"].get_item_by_id(item_id, item_type))  # type: ignore[index]
        except Exception:
            return False, digest
        with _FP_LOCK:
            if not exists_in_db:
                if _FINGERPRINTS.get(key) == digest:
                    _FINGERPRINTS.pop(key, None)
                    _FP_STAGED.discard(key)
                    if not _FP_LOADED:
                        _FP_TOMBSTONES.add(key)
                    _FP_DIRTY = True
                    _FP_GEN += 1
                return False, digest
            if _FINGERPRINTS.get(key) == digest:
                _FINGERPRINTS.move_to_end(key)
                sync_stats.inc_stat("fingerprint_skipped")
                return True, digest

    return False, digest


def commit_fingerprint(
    server_id: str,
    item_id: Any,
    digest: str | None,
    staged: bool = False,
) -> None:
    """Record the pre-mutation digest after a DB write."""
    global _FP_DIRTY, _FP_GEN
    if not digest or not item_id or not config.is_enabled("ce_sync_fingerprint"):
        return
    key = (str(server_id), str(item_id))
    with _FP_LOCK:
        prev = _FINGERPRINTS.get(key)
        _FINGERPRINTS[key] = digest
        _FINGERPRINTS.move_to_end(key)
        _FP_TOMBSTONES.discard(key)
        if staged:
            _FP_STAGED.add(key)
        else:
            _FP_STAGED.discard(key)
            if prev != digest:
                _FP_DIRTY = True
                _FP_GEN += 1
        while len(_FINGERPRINTS) > _MAX_FINGERPRINTS:
            evicted_key, _ = _FINGERPRINTS.popitem(last=False)
            _FP_STAGED.discard(evicted_key)
    sync_stats.inc_stat("fingerprint_written")


def invalidate_item_fingerprint(server_id: str, item_ids: Any) -> None:
    """Remove cached fingerprints when items are deleted or force-refreshed."""
    global _FP_DIRTY, _FP_GEN
    if not item_ids:
        return
    if isinstance(item_ids, (str, int)):
        item_ids = (item_ids,)
    sid = str(server_id)
    with _FP_LOCK:
        for item_id in item_ids:
            key = (sid, str(item_id))
            if not _FP_LOADED:
                _FP_TOMBSTONES.add(key)
            _FP_STAGED.discard(key)
            if _FINGERPRINTS.pop(key, None) is not None or not _FP_LOADED:
                _FP_DIRTY = True
                _FP_GEN += 1


def clear_server_fingerprints(server_id: str) -> None:
    """Drop all cached fingerprints for a server (e.g. on full repair/sync)."""
    global _FP_DIRTY, _FP_GEN
    sid = str(server_id)
    with _FP_LOCK:
        if not _FP_LOADED:
            _FP_CLEARED_SERVERS.add(sid)
        removed = False
        for k in [key for key in _FINGERPRINTS if key[0] == sid]:
            _FINGERPRINTS.pop(k, None)
            _FP_STAGED.discard(k)
            removed = True
        if removed or not _FP_LOADED:
            _FP_DIRTY = True
            _FP_GEN += 1


def purge_persisted_fingerprints(path: str | Path | None = None) -> bool:
    """Clear in-memory fingerprints and remove the persisted file (used on DB reset)."""
    global _FP_LOADED, _FP_DIRTY, _FP_GEN
    store_path = _resolve_store_path(path)
    removed_file = False
    with _FP_IO_LOCK:
        with _FP_LOCK:
            _FINGERPRINTS.clear()
            _FP_STAGED.clear()
            _FP_TOMBSTONES.clear()
            _FP_CLEARED_SERVERS.clear()
            _FP_LOADED = True
            _FP_DIRTY = False
            _FP_GEN += 1
        if store_path is not None:
            try:
                if store_path.is_file():
                    store_path.unlink()
                    removed_file = True
            except OSError:
                pass
    return removed_file
