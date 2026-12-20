"""Thread-safe runtime counters shared across YoEmby sync optimization modules."""

from __future__ import annotations

import threading

_STATS_LOCK = threading.Lock()
_STATS: dict[str, int] = {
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


def inc_stat(key: str, delta: int = 1) -> None:
    with _STATS_LOCK:
        _STATS[key] = _STATS.get(key, 0) + delta


def get_stats() -> dict[str, int]:
    with _STATS_LOCK:
        return dict(_STATS)


def reset_stats() -> None:
    with _STATS_LOCK:
        for k in list(_STATS):
            _STATS[k] = 0
