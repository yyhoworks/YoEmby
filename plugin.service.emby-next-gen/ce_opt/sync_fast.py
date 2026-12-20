"""Sync acceleration facade re-exporting focused fingerprint & debounce modules.

Implementation split across:
- `sync_stats`: shared thread-safe runtime counters
- `sync_fingerprints`: v4 metadata fingerprinting, LRU cache & atomic persistence
- `sync_debounce`: WebSocket LibraryChanged coalescer & playback-aware widget debouncer
"""

from __future__ import annotations

from .sync_debounce import (
    LibraryChangedCoalescer,
    WidgetRefreshDebouncer,
    has_active_music_library,
    widget_debouncer,
)
from .sync_fingerprints import (
    _FINGERPRINTS,
    _FP_CLEARED_SERVERS,
    _FP_IO_LOCK,
    _FP_LOCK,
    _FP_SCHEMA_VERSION,
    _FP_STAGED,
    _FP_TOMBSTONES,
    _MAX_FINGERPRINTS,
    check_or_prepare_fingerprint,
    clear_server_fingerprints,
    commit_fingerprint,
    compute_item_fingerprint,
    configure_fingerprint_store,
    discard_staged_fingerprints,
    invalidate_item_fingerprint,
    load_fingerprints,
    purge_persisted_fingerprints,
    reset_fingerprint_state,
    save_fingerprints,
)
from .sync_stats import get_stats, inc_stat as _inc_stat, reset_stats


def reset_state() -> None:
    """Clear fingerprint caches and sync counters (used on full resync or unit tests)."""
    reset_fingerprint_state()
    reset_stats()


__all__ = [
    "LibraryChangedCoalescer",
    "WidgetRefreshDebouncer",
    "check_or_prepare_fingerprint",
    "clear_server_fingerprints",
    "commit_fingerprint",
    "compute_item_fingerprint",
    "configure_fingerprint_store",
    "discard_staged_fingerprints",
    "get_stats",
    "has_active_music_library",
    "invalidate_item_fingerprint",
    "load_fingerprints",
    "purge_persisted_fingerprints",
    "reset_state",
    "save_fingerprints",
    "widget_debouncer",
]
