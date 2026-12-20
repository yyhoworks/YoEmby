"""Event coalescing and playback-aware widget refresh debouncing for YoEmby.

Uses one-shot Timers only when work is queued (zero permanent polling threads).
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Callable

from . import config, sync_stats

_MUSIC_VIEW_TYPES = frozenset(("music", "audiobooks", "podcasts", "playlistsaudio", "mixed"))


class LibraryChangedCoalescer:
    """Debounces and deduplicates bursts of Emby WebSocket LibraryChanged events."""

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
        sync_stats.inc_stat("ws_events_received")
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
            sync_stats.inc_stat("ws_batches_flushed")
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


def has_active_music_library(emby_servers: dict[str, Any] | None) -> bool:
    """Return True if any connected server has a live synced music/mixed library."""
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
                continue
            view_info = view_items[lib_id]
            content_type = (
                str(view_info[1]).lower()
                if isinstance(view_info, (list, tuple)) and len(view_info) >= 2
                else ""
            )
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
        """Run immediately if outside cooldown window, otherwise schedule a single trailing run."""
        if not config.is_enabled("ce_widget_debounce"):
            sync_stats.inc_stat("widget_refreshes_executed")
            run_fn(is_video)
            return True

        if self._should_skip_audio(is_video, has_audio_library_fn):
            sync_stats.inc_stat("widget_refreshes_audio_skipped")
            return False

        cooldown = float(config.get("ce_widget_debounce_sec", 20.0))
        cross_gap = min(2.0, cooldown)
        now = time.monotonic()

        deferred_for_playback = False
        with self._lock:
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
            sync_stats.inc_stat("widget_refreshes_deferred_playback")
            return False
        if execute_now:
            sync_stats.inc_stat("widget_refreshes_executed")
            run_fn(is_video)
            return True
        sync_stats.inc_stat("widget_refreshes_coalesced")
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
                self._deferred[is_video] = (run_fn, is_playing_fn, has_audio_library_fn)
                action = "defer"
            else:
                self._deferred[is_video] = None
                self._last_run[is_video] = time.monotonic()
                action = "run"

        if action == "skip_audio":
            sync_stats.inc_stat("widget_refreshes_audio_skipped")
            return
        if action == "defer":
            sync_stats.inc_stat("widget_refreshes_deferred_playback")
            return
        sync_stats.inc_stat("widget_refreshes_executed")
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
                        sync_stats.inc_stat("widget_refreshes_audio_skipped")
                        continue
                    slot_delay = delay_sec + (cross_gap if scheduled > 0 else 0.0)
                    self._schedule_timer_locked(is_video, slot_delay, run_fn, is_playing_fn, has_audio_library_fn)
                    scheduled += 1
                return scheduled

        executed = 0
        for is_video, run_fn, is_playing_fn, has_audio_library_fn in pending:
            if self._should_skip_audio(is_video, has_audio_library_fn):
                sync_stats.inc_stat("widget_refreshes_audio_skipped")
                continue
            with self._lock:
                if self._is_playback_paused(is_playing_fn):
                    self._deferred[is_video] = (run_fn, is_playing_fn, has_audio_library_fn)
                    deferred_now = True
                else:
                    self._last_run[is_video] = time.monotonic()
                    deferred_now = False
            if deferred_now:
                sync_stats.inc_stat("widget_refreshes_deferred_playback")
                continue
            sync_stats.inc_stat("widget_refreshes_executed")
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
