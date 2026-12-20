"""Sync acceleration: WebSocket LibraryChanged coalescing, item fingerprinting,
and widget refresh debouncing.

All mechanisms are strictly switch-controlled via `ce_opt.config` and avoid
permanent high-frequency polling threads (using one-shot Timers only when work
is actually queued).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from . import config

# Bounded LRU cache: (server_id, item_id) -> sha1 hex digest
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

# Stats counters (used by maintenance diagnostics & tests)
_STATS_LOCK = threading.Lock()
_STATS = {
    "fingerprint_skipped": 0,
    "fingerprint_written": 0,
    "fingerprint_loaded": 0,
    "fingerprint_saved": 0,
    "ws_events_received": 0,
    "ws_batches_flushed": 0,
    "widget_refreshes_coalesced": 0,
    "widget_refreshes_executed": 0,
    "widget_refreshes_deferred_playback": 0,
    "widget_refreshes_audio_skipped": 0,
}

_FINGERPRINT_TYPES = frozenset(("Episode", "Movie", "Series", "Season", "Video"))


def _inc_stat(key: str, delta: int = 1) -> None:
    with _STATS_LOCK:
        _STATS[key] = _STATS.get(key, 0) + delta


def get_stats() -> dict[str, int]:
    with _STATS_LOCK:
        return dict(_STATS)


def reset_state() -> None:
    """Clear caches and counters (used on full resync or unit tests)."""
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
    with _STATS_LOCK:
        for k in list(_STATS):
            _STATS[k] = 0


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


def load_fingerprints(path: str | Path | None = None) -> int:
    """Load persisted item fingerprints from gzip-compressed JSON if available."""
    global _FP_LOADED
    if not config.is_enabled("ce_sync_fingerprint"):
        return 0
    store_path = _resolve_store_path(path)
    with _FP_IO_LOCK:
        if store_path is None or not store_path.is_file():
            with _FP_LOCK:
                _FP_LOADED = True
                _FP_TOMBSTONES.clear()
                _FP_CLEARED_SERVERS.clear()
            return 0

        try:
            with gzip.open(store_path, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            with _FP_LOCK:
                _FP_LOADED = True
                _FP_TOMBSTONES.clear()
                _FP_CLEARED_SERVERS.clear()
            return 0

        if not isinstance(data, dict) or data.get("v") != _FP_SCHEMA_VERSION:
            with _FP_LOCK:
                _FP_LOADED = True
                _FP_TOMBSTONES.clear()
                _FP_CLEARED_SERVERS.clear()
            return 0
        entries = data.get("items")
        if not isinstance(entries, list):
            with _FP_LOCK:
                _FP_LOADED = True
                _FP_TOMBSTONES.clear()
                _FP_CLEARED_SERVERS.clear()
            return 0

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
        _inc_stat("fingerprint_loaded", loaded)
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

    # Ensure prior persisted entries are loaded before writing back if dirty (e.g. invalidation before load)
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

    _inc_stat("fingerprint_saved")
    return True


def compute_item_fingerprint(item: dict[str, Any]) -> str:
    """Compute a deterministic SHA-1 digest of all Emby item fields written to Kodi DB.

    Includes both metadata AND UserData playstate fields so any real change
    invalidates the fingerprint, while identical repeated season pushes from
    Emby's LibraryChanged event produce the exact same hash.
    """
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
    """Check whether an incremental update item is unchanged BEFORE mutation.

    Returns `(should_skip, pre_mutation_digest)`. Callers MUST compute this
    before `ClassObject.change(item, ...)` because upstream mutates `item`
    in-place, then pass `pre_mutation_digest` to `commit_fingerprint()` once
    the DB write completes.
    """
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
        # Full sync / repair still records the latest digest, never skips.
        return False, digest

    key = (str(server_id), str(item_id))
    has_emby_sql = bool(sqls and "emby" in sqls and sqls["emby"] is not None)
    with _FP_LOCK:
        cached = _FINGERPRINTS.get(key)
        hit = cached is not None and cached == digest
        if hit and not has_emby_sql:
            _FINGERPRINTS.move_to_end(key)
            _inc_stat("fingerprint_skipped")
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
                _inc_stat("fingerprint_skipped")
                return True, digest

    return False, digest


def commit_fingerprint(
    server_id: str,
    item_id: Any,
    digest: str | None,
    staged: bool = False,
) -> None:
    """Record the pre-mutation digest after a DB write.

    Pass `staged=True` while the SQLite transaction is still open; call
    `save_fingerprints(publish_staged=True)` after DB commit to persist it.
    """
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
    _inc_stat("fingerprint_written")


def should_skip_unchanged(
    server_id: str,
    item: dict[str, Any],
    incremental_sync: Any,
    sqls: dict[str, Any] | None = None,
) -> bool:
    skip, _ = check_or_prepare_fingerprint(server_id, item, incremental_sync, sqls)
    return skip


def record_item_fingerprint(server_id: str, item: dict[str, Any]) -> None:
    """Store the fingerprint of an item after it has been written to DB."""
    if not config.is_enabled("ce_sync_fingerprint"):
        return
    item_type = item.get("Type")
    item_id = item.get("Id")
    if item_type not in _FINGERPRINT_TYPES or not item_id:
        return
    commit_fingerprint(server_id, item_id, compute_item_fingerprint(item))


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


class LibraryChangedCoalescer:
    """Debounces and deduplicates bursts of Emby WebSocket LibraryChanged events.

    Emby emits one LibraryChanged per episode during season imports, each listing
    every episode already in the season. Coalescing over a short window collapses
    bursts into a single ordered (remove -> update) dispatch.
    """

    def __init__(self, emit_fn: Callable[[tuple[Any, ...]], None], max_wait_factor: float = 3.0):
        self._emit = emit_fn
        self._max_wait_factor = max_wait_factor
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._first_event_ts: float = 0.0
        self._pending_removes: list[Any] = []
        self._pending_remove_set: set[str] = set()
        self._pending_updates: OrderedDict[str, tuple[Any, str, str]] = OrderedDict()

    def submit(self, removed_ids: list[Any], update_items: list[tuple[Any, str, str]]) -> None:
        _inc_stat("ws_events_received")
        if not config.is_enabled("ce_sync_debounce"):
            self._dispatch_direct(removed_ids, update_items)
            return

        debounce = float(config.get("ce_sync_debounce_sec", 4.0))
        max_wait = debounce * self._max_wait_factor
        now = time.monotonic()

        flush_now = False
        with self._lock:
            if not self._first_event_ts:
                self._first_event_ts = now

            batch_removed: set[str] = set()
            for rid in removed_ids or ():
                rkey = str(rid)
                batch_removed.add(rkey)
                if rkey not in self._pending_remove_set:
                    self._pending_remove_set.add(rkey)
                    self._pending_removes.append(rid)
                self._pending_updates.pop(rkey, None)

            for item in update_items or ():
                ukey = str(item[0])
                if ukey not in batch_removed:
                    self._pending_updates[ukey] = item

            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

            if (now - self._first_event_ts) >= max_wait:
                flush_now = True
            else:
                remaining = min(debounce, max(0.05, max_wait - (now - self._first_event_ts)))
                self._timer = threading.Timer(remaining, self.flush)
                self._timer.daemon = True
                self._timer.start()

        if flush_now:
            self.flush()

    def _dispatch_direct(self, removed_ids: list[Any], update_items: list[tuple[Any, str, str]]) -> None:
        batch = []
        if removed_ids:
            batch.append(("remove", list(removed_ids)))
        if update_items:
            batch.append(("update", list(update_items)))
        if batch:
            _inc_stat("ws_batches_flushed")
            self._emit(tuple(batch))

    def flush(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            removes = self._pending_removes
            updates = list(self._pending_updates.values())
            self._pending_removes = []
            self._pending_remove_set.clear()
            self._pending_updates.clear()
            self._first_event_ts = 0.0

        self._dispatch_direct(removes, updates)

    def cancel(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._pending_removes.clear()
            self._pending_remove_set.clear()
            self._pending_updates.clear()
            self._first_event_ts = 0.0


_MUSIC_VIEW_TYPES = frozenset(("music", "audiobooks", "podcasts", "playlistsaudio", "mixed"))


def has_active_music_library(emby_servers: dict[str, Any] | None) -> bool:
    """Return True if any connected server has a live synced music/mixed library.

    Conservative fallback: returns True whenever servers/views are not yet
    initialized so early startup never accidentally suppresses valid music scans.
    """
    if not config.is_enabled("ce_widget_debounce"):
        return True
    if not emby_servers:
        return True
    try:
        servers = list(emby_servers.values())
    except Exception:
        return True
    if not servers:
        return True

    for server in servers:
        views_obj = getattr(server, "Views", None)
        view_items = getattr(views_obj, "ViewItems", None)
        lib_obj = getattr(server, "library", None)
        synced = getattr(lib_obj, "LibrarySynced", None)
        if views_obj is None or lib_obj is None or view_items is None or synced is None:
            return True
        settings_loaded = getattr(lib_obj, "SettingsLoaded", None)
        if settings_loaded is False:
            return True
        if settings_loaded is None and (not view_items or not synced):
            return True
        for entry in synced:
            if not isinstance(entry, (list, tuple)) or len(entry) < 4:
                continue
            lib_id = str(entry[0])
            kodi_dbs = str(entry[3] or "").lower()
            if lib_id not in view_items:
                # Ignore stale/deleted libraries still lingering in LibrarySynced
                continue
            view_info = view_items[lib_id]
            content_type = str(view_info[1]).lower() if isinstance(view_info, (list, tuple)) and len(view_info) >= 2 else ""
            if "music" in kodi_dbs or content_type in _MUSIC_VIEW_TYPES:
                return True
    return False


def _safe_bool_call(fn: Callable[[], bool] | None, default: bool) -> bool:
    if fn is None:
        return default
    try:
        return bool(fn())
    except Exception:
        return default


class WidgetRefreshDebouncer:
    """Coalesces repeated `refresh_widgets(isVideo)` calls into a bounded rate.

    Also defers scans while media playback is active (event-driven flush on stop),
    skips idle `AudioLibrary.Scan` calls when no live music library is synced,
    and staggers cross-channel video+audio triggers to prevent bursty CPython storms.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_run: dict[bool, float | None] = {True: None, False: None}
        self._timers: dict[bool, threading.Timer | None] = {True: None, False: None}
        self._timer_seq: dict[bool, int] = {True: 0, False: 0}
        self._deferred: dict[
            bool,
            tuple[Callable[[bool], None], Callable[[], bool] | None, Callable[[], bool] | None] | None,
        ] = {True: None, False: None}

    def _is_playback_paused(self, is_playing_fn: Callable[[], bool] | None) -> bool:
        if not config.is_enabled("ce_pause_sync_during_playback"):
            return False
        return _safe_bool_call(is_playing_fn, False)

    def _should_skip_audio(self, is_video: bool, has_audio_library_fn: Callable[[], bool] | None) -> bool:
        if is_video or has_audio_library_fn is None:
            return False
        return not _safe_bool_call(has_audio_library_fn, True)

    def _cancel_timer_locked(self, is_video: bool) -> None:
        self._timer_seq[is_video] += 1
        old = self._timers[is_video]
        if old is not None:
            old.cancel()
            self._timers[is_video] = None

    def _schedule_timer_locked(
        self,
        is_video: bool,
        delay: float,
        run_fn: Callable[[bool], None],
        is_playing_fn: Callable[[], bool] | None,
        has_audio_library_fn: Callable[[], bool] | None,
    ) -> None:
        self._cancel_timer_locked(is_video)
        seq = self._timer_seq[is_video]
        timer = threading.Timer(
            max(0.05, delay),
            self._fire,
            args=(is_video, seq, run_fn, is_playing_fn, has_audio_library_fn),
        )
        timer.daemon = True
        self._timers[is_video] = timer
        timer.start()

    def trigger(
        self,
        is_video: bool,
        run_fn: Callable[[bool], None],
        is_playing_fn: Callable[[], bool] | None = None,
        has_audio_library_fn: Callable[[], bool] | None = None,
    ) -> bool:
        """Run immediately if outside cooldown window, otherwise schedule a single trailing run.

        Returns True if executed synchronously, False if skipped, deferred, or coalesced.
        """
        if not config.is_enabled("ce_widget_debounce"):
            _inc_stat("widget_refreshes_executed")
            run_fn(is_video)
            return True

        if self._should_skip_audio(is_video, has_audio_library_fn):
            _inc_stat("widget_refreshes_audio_skipped")
            return False

        cooldown = float(config.get("ce_widget_debounce_sec", 20.0))
        cross_gap = min(2.0, cooldown)
        now = time.monotonic()

        deferred_for_playback = False
        with self._lock:
            # Evaluate playback pause inside `_lock` so `flush_deferred()` on stop
            # is strictly ordered against writing `_deferred[is_video]` (no lost wakeup).
            if self._is_playback_paused(is_playing_fn):
                self._cancel_timer_locked(is_video)
                self._deferred[is_video] = (run_fn, is_playing_fn, has_audio_library_fn)
                deferred_for_playback = True
                execute_now = False
            else:
                self._deferred[is_video] = None
                last_same = self._last_run[is_video]
                last_other = self._last_run[not is_video]
                same_wait = max(0.0, cooldown - (now - last_same)) if last_same is not None else 0.0
                cross_wait = max(0.0, cross_gap - (now - last_other)) if last_other is not None else 0.0

                if same_wait <= 0.0 and cross_wait <= 0.0 and self._timers[is_video] is None:
                    self._last_run[is_video] = now
                    execute_now = True
                else:
                    execute_now = False
                    if self._timers[is_video] is None:
                        delay = max(0.1, same_wait, cross_wait)
                        self._schedule_timer_locked(is_video, delay, run_fn, is_playing_fn, has_audio_library_fn)

        if deferred_for_playback:
            _inc_stat("widget_refreshes_deferred_playback")
            return False
        if execute_now:
            _inc_stat("widget_refreshes_executed")
            run_fn(is_video)
            return True
        _inc_stat("widget_refreshes_coalesced")
        return False

    def _fire(
        self,
        is_video: bool,
        seq: int,
        run_fn: Callable[[bool], None],
        is_playing_fn: Callable[[], bool] | None = None,
        has_audio_library_fn: Callable[[], bool] | None = None,
    ) -> None:
        skip_audio = self._should_skip_audio(is_video, has_audio_library_fn)

        with self._lock:
            if self._timer_seq[is_video] != seq:
                return
            self._timers[is_video] = None
            if skip_audio:
                self._deferred[is_video] = None
                action = "skip_audio"
            elif self._is_playback_paused(is_playing_fn):
                # Checked under `_lock` so a concurrent stop + `flush_deferred()`
                # either runs after `_deferred` is stored or sees playing=False here.
                self._deferred[is_video] = (run_fn, is_playing_fn, has_audio_library_fn)
                action = "defer"
            else:
                self._deferred[is_video] = None
                self._last_run[is_video] = time.monotonic()
                action = "run"

        if action == "skip_audio":
            _inc_stat("widget_refreshes_audio_skipped")
            return
        if action == "defer":
            _inc_stat("widget_refreshes_deferred_playback")
            return
        _inc_stat("widget_refreshes_executed")
        try:
            run_fn(is_video)
        except Exception:
            pass

    def flush_deferred(self, delay_sec: float = 1.0) -> int:
        """Schedule (or run if delay_sec <= 0) widget refreshes deferred during playback."""
        pending: list[
            tuple[bool, Callable[[bool], None], Callable[[], bool] | None, Callable[[], bool] | None]
        ] = []
        cooldown = float(config.get("ce_widget_debounce_sec", 20.0))
        cross_gap = min(2.0, cooldown)

        with self._lock:
            for is_video in (True, False):
                item = self._deferred[is_video]
                if item is not None:
                    self._deferred[is_video] = None
                    pending.append((is_video, item[0], item[1], item[2]))

            if not pending:
                return 0

            if delay_sec > 0.0:
                scheduled = 0
                for is_video, run_fn, is_playing_fn, has_audio_library_fn in pending:
                    if self._should_skip_audio(is_video, has_audio_library_fn):
                        _inc_stat("widget_refreshes_audio_skipped")
                        continue
                    slot_delay = delay_sec + (cross_gap if scheduled > 0 else 0.0)
                    self._schedule_timer_locked(is_video, slot_delay, run_fn, is_playing_fn, has_audio_library_fn)
                    scheduled += 1
                return scheduled

        executed = 0
        for is_video, run_fn, is_playing_fn, has_audio_library_fn in pending:
            if self._should_skip_audio(is_video, has_audio_library_fn):
                _inc_stat("widget_refreshes_audio_skipped")
                continue
            with self._lock:
                if self._is_playback_paused(is_playing_fn):
                    self._deferred[is_video] = (run_fn, is_playing_fn, has_audio_library_fn)
                    deferred_now = True
                else:
                    self._last_run[is_video] = time.monotonic()
                    deferred_now = False
            if deferred_now:
                _inc_stat("widget_refreshes_deferred_playback")
                continue
            _inc_stat("widget_refreshes_executed")
            executed += 1
            try:
                run_fn(is_video)
            except Exception:
                pass
        return executed

    def cancel_all(self) -> None:
        with self._lock:
            for key in (True, False):
                self._cancel_timer_locked(key)
                self._deferred[key] = None
                self._last_run[key] = None


widget_debouncer = WidgetRefreshDebouncer()
