"""Unit tests for ce.10 runtime log-driven optimizations:
1. Native / path-substituted SMB playback bridge (`play_bridge.publish_from_native`).
2. Stable v4 sync fingerprints ignoring volatile Emby `Etag` / `DateModified`.
3. Playback-aware & active-music-aware `WidgetRefreshDebouncer`.
"""

from __future__ import annotations

import gzip
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ADDON_ROOT = Path(__file__).resolve().parent.parent / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import config, play_bridge, sync_fast


class _FakeWindow:
    def __init__(self) -> None:
        self.props: dict[str, str] = {}

    def setProperty(self, key: str, value: str) -> None:
        self.props[key] = str(value)

    def clearProperty(self, key: str) -> None:
        self.props.pop(key, None)

    def getProperty(self, key: str) -> str:
        return self.props.get(key, "")


class _FakeCursor:
    def __init__(self, folder_map: dict[tuple[str, str], str]) -> None:
        self._folder_map = folder_map
        self._last: tuple[str] | None = None

    def execute(self, sql: str, params: tuple) -> None:
        table = sql.split("FROM ", 1)[1].split(" ", 1)[0]
        item_id = str(params[0])
        val = self._folder_map.get((table, item_id))
        self._last = (val,) if val is not None else None

    def fetchone(self):
        return self._last


class _FakeDBIO:
    def __init__(self, folder_map: dict[tuple[str, str], str]) -> None:
        self._cursor = _FakeCursor(folder_map)
        self.closed = 0

    def DBOpenRO(self, _server_id: str, _caller: str):
        return SimpleNamespace(cursor=self._cursor)

    def DBCloseRO(self, _server_id: str, _caller: str) -> None:
        self.closed += 1


class _FakeServer:
    def __init__(
        self,
        url: str = "http://192.168.1.10:8096",
        view_items=None,
        library_synced=None,
        settings_loaded=None,
    ) -> None:
        self.ServerData = {"ServerUrl": url}
        self.Views = SimpleNamespace(ViewItems=view_items if view_items is not None else {})
        lib_ns = SimpleNamespace(LibrarySynced=library_synced if library_synced is not None else [])
        if settings_loaded is not None:
            lib_ns.SettingsLoaded = settings_loaded
        self.library = lib_ns


class _FakeEmbySQL:
    def __init__(self, existing: set[tuple[str, str]]) -> None:
        self.existing = existing

    def get_item_by_id(self, item_id, item_type):
        return (item_id,) if (str(item_id), str(item_type)) in self.existing else None


class TestNativePlayBridge(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()

    def tearDown(self) -> None:
        config.reset_defaults()

    def test_native_smb_path_substitution_matches_unc_source_and_size(self) -> None:
        win = _FakeWindow()
        servers = {"srv1": _FakeServer("http://192.168.1.10:8096")}
        dbio = _FakeDBIO({("Episode", "9001"): r"\\192.168.1.10\media\Shows\Demo\S01E01.mkv"})
        media_sources = [
            (9001, "ms_9001", r"\\192.168.1.10\media\Shows\Demo\S01E01.mkv", "S01E01", 4_294_967_296, 0, 0, 0),
        ]

        props = play_bridge.publish_from_native(
            server_id="srv1",
            emby_id=9001,
            kodi_id=123,
            media_type="episode",
            queued_path="smb://demo_user:secret@192.168.1.10/media/Shows/Demo/S01E01.mkv",
            full_path="smb://demo_user:secret@192.168.1.10/media/Shows/Demo/S01E01.mkv",
            media_sources=media_sources,
            media_source_id=None,
            emby_servers=servers,
            dbio=dbio,
            window=win,
        )

        self.assertEqual(props["ItemId"], "9001")
        self.assertEqual(props["KodiId"], "123")
        self.assertEqual(props["Type"], "episode")
        self.assertEqual(props["SourceKind"], "local")
        self.assertEqual(props["ServerIsLan"], "1")
        self.assertEqual(props["SizeBytes"], "4294967296")
        self.assertNotIn("secret", props["RealPath"])
        self.assertEqual(props["RealPath"], "smb://192.168.1.10/media/Shows/Demo/S01E01.mkv")
        self.assertEqual(dbio.closed, 1)

        snap = json.loads(win.getProperty("YoEmby.Play.Snapshot"))
        self.assertEqual(snap["ItemId"], "9001")
        self.assertEqual(snap["SizeBytes"], "4294967296")
        self.assertEqual(win.getProperty("YoEmby.Play.Schema"), play_bridge.SCHEMA_VERSION)

    def test_native_multiversion_switch_and_percent_encoded_matching(self) -> None:
        win = _FakeWindow()
        servers = {"srv1": _FakeServer("http://192.168.1.10:8096")}
        media_sources = [
            (7001, "ms_1080", r"\\192.168.1.10\movies\Demo Movie\Demo Movie 1080p.mkv", "1080p", 5_000_000_000, 0, 0, 0),
            (7001, "ms_4k", r"\\192.168.1.10\movies\Demo Movie\Demo Movie 4K.mkv", "4K", 35_000_000_000, 0, 0, 0),
        ]

        # Percent-encoded path matches exact version when media_source_id is None
        props_enc = play_bridge.publish_from_native(
            server_id="srv1",
            emby_id=7001,
            kodi_id=88,
            media_type="movie",
            queued_path="smb://192.168.1.10/movies/Demo%20Movie/Demo%20Movie%201080p.mkv",
            full_path="smb://192.168.1.10/movies/Demo%20Movie/Demo%20Movie%201080p.mkv",
            media_sources=media_sources,
            media_source_id=None,
            emby_servers=servers,
            window=win,
        )
        self.assertEqual(props_enc["SizeBytes"], "5000000000")

        # After multiversion switch, queued_path is "" and media_source_id selects the 4K source
        props_sw = play_bridge.publish_from_native(
            server_id="srv1",
            emby_id=7001,
            kodi_id=88,
            media_type="movie",
            queued_path="",
            full_path="smb://192.168.1.10/movies/Demo Movie/Demo Movie 1080p.mkv",
            media_sources=media_sources,
            media_source_id="ms_4k",
            emby_servers=servers,
            window=win,
        )
        self.assertEqual(props_sw["SizeBytes"], "35000000000")
        self.assertEqual(props_sw["RealPath"], "smb://192.168.1.10/movies/Demo Movie/Demo Movie 4K.mkv")

    def test_native_strm_classified_as_cloud_and_respects_switch(self) -> None:
        win = _FakeWindow()
        servers = {"srv1": _FakeServer("http://192.168.1.10:8096")}
        dbio = _FakeDBIO({("Movie", "8001"): "/CloudNAS/Movies/Demo/Demo.strm"})
        media_sources = [
            (8001, "ms_8001", "http://192.168.1.10:8796/s/abc/demo.mkv?token=secret", "Cloud", 18_000_000_000, 0, 0, 0),
        ]

        props = play_bridge.publish_from_native(
            server_id="srv1",
            emby_id=8001,
            kodi_id=501,
            media_type="movie",
            queued_path="http://192.168.1.10:8796/s/abc/demo.mkv?token=secret",
            full_path="http://192.168.1.10:8796/s/abc/demo.mkv?token=secret",
            media_sources=media_sources,
            emby_servers=servers,
            dbio=dbio,
            window=win,
        )
        self.assertEqual(props["SourceKind"], "cloud")
        self.assertNotIn("token=", props["RealPath"])

        config.set_override(ce_play_bridge=False)
        self.assertEqual(
            play_bridge.publish_from_native("srv1", 8001, 501, "movie", "smb://192.168.1.10/a.mkv", window=win),
            {},
        )

    def test_player_and_utils_wiring_hooks_present(self) -> None:
        player_src = (ADDON_ROOT / "helper" / "player.py").read_text(encoding="utf-8")
        utils_src = (ADDON_ROOT / "helper" / "utils.py").read_text(encoding="utf-8")
        self.assertIn("ce_play_bridge.publish_from_native", player_src)
        self.assertIn("ce_sync_fast.widget_debouncer.flush_deferred()", utils_src)
        self.assertIn("ce_sync_fast.has_active_music_library(EmbyServers)", utils_src)


class TestStableFingerprintV4(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def tearDown(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def _sample_episode(self, **overrides) -> dict:
        base = {
            "Id": "925764",
            "Type": "Episode",
            "LibraryId": "lib_anime",
            "ParentId": "season_1",
            "Etag": "etag_v1",
            "DateModified": "2026-12-18T11:27:00Z",
            "Name": "Episode One",
            "Overview": "Original summary",
            "Taglines": ["Tag A"],
            "ProductionLocations": ["CN"],
            "Status": "Continuing",
            "SeriesPrimaryImageTag": "img_series_1",
            "ParentLogoImageTag": "img_logo_1",
            "MediaSources": [
                {
                    "Id": "ms_1",
                    "Path": r"\\192.168.1.10\media\Show\S01E01.mkv",
                    "Size": 1_234_567_890,
                    "MediaStreams": [{"Type": "Video", "Index": 0, "Codec": "hevc", "Width": 3840}],
                }
            ],
            "UserData": {"Played": False, "PlayCount": 0, "PlaybackPositionTicks": 0, "IsFavorite": False},
        }
        base.update(overrides)
        return base

    def test_volatile_etag_and_date_modified_do_not_bust_fingerprint(self) -> None:
        sqls = {"emby": _FakeEmbySQL({("925764", "Episode")})}
        ep1 = self._sample_episode(Etag="etag_v1", DateModified="2026-12-18T11:27:00Z")
        ep2 = self._sample_episode(Etag="etag_v2_refreshed", DateModified="2026-12-19T05:07:09Z")

        skip1, digest1 = sync_fast.check_or_prepare_fingerprint("srv1", ep1, True, sqls)
        self.assertFalse(skip1)
        sync_fast.commit_fingerprint("srv1", "925764", digest1)

        skip2, digest2 = sync_fast.check_or_prepare_fingerprint("srv1", ep2, True, sqls)
        self.assertTrue(skip2)
        self.assertEqual(digest1, digest2)

    def test_real_kodi_metadata_changes_still_invalidate_fingerprint(self) -> None:
        d_base = sync_fast.compute_item_fingerprint(self._sample_episode())
        for field, val in (
            ("Overview", "Updated summary"),
            ("Taglines", ["Tag B"]),
            ("ProductionLocations", ["JP"]),
            ("Status", "Ended"),
            ("SeriesPrimaryImageTag", "img_series_2"),
            ("ParentLogoImageTag", "img_logo_2"),
            ("UserData", {"Played": True, "PlayCount": 1, "PlaybackPositionTicks": 0, "IsFavorite": False}),
        ):
            d_mod = sync_fast.compute_item_fingerprint(self._sample_episode(**{field: val}))
            self.assertNotEqual(d_base, d_mod, f"Field {field} must affect fingerprint")

    def test_v3_cache_is_cleanly_ignored_and_replaced_by_v4(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "ce_fingerprints.json.gz"
            with gzip.open(store, "wt", encoding="utf-8") as fh:
                json.dump({"v": 3, "items": [["srv1", "925764", "stale_v3_digest"]]}, fh)
            sync_fast.configure_fingerprint_store(store)
            self.assertEqual(sync_fast.load_fingerprints(), 0)


class TestWidgetDebouncerHardening(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def tearDown(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def test_has_active_music_library_ignores_stale_removed_music_library(self) -> None:
        # Stale music library 886294 exists in LibrarySynced but not in Views.ViewItems
        srv_video_only = _FakeServer(
            view_items={"293396": ["Movies", "movies", ""], "293402": ["TV", "tvshows", ""]},
            library_synced=[
                ("886294", "Music", "Audio", "music"),
                ("886294", "Music", "Playlist", "video,music"),
                ("293396", "Movies", "Movie", "video"),
            ],
        )
        self.assertFalse(sync_fast.has_active_music_library({"srv1": srv_video_only}))

        # Live music library present -> returns True
        srv_with_music = _FakeServer(
            view_items={"886294": ["Music", "music", ""], "293396": ["Movies", "movies", ""]},
            library_synced=[("886294", "Music", "Audio", "music")],
        )
        self.assertTrue(sync_fast.has_active_music_library({"srv1": srv_with_music}))

        # Uninitialized views -> conservative True
        srv_loading = _FakeServer(view_items={}, library_synced=[], settings_loaded=False)
        self.assertTrue(sync_fast.has_active_music_library({"srv1": srv_loading}))
        self.assertTrue(sync_fast.has_active_music_library({}))

        # Multi-server: initialized video-only server + initialized empty server -> still False
        srv_empty_ready = _FakeServer(view_items={}, library_synced=[], settings_loaded=True)
        self.assertFalse(sync_fast.has_active_music_library({"srv1": srv_video_only, "srv2": srv_empty_ready}))

        # Multi-server: initialized video-only server + still-loading server -> conservative True
        self.assertTrue(sync_fast.has_active_music_library({"srv1": srv_video_only, "srv2": srv_loading}))

    def test_fire_and_flush_deferred_race_never_loses_refresh(self) -> None:
        """Deterministic regression test for stop/flush racing with `_fire()`."""
        config.set_override(ce_widget_debounce=True, ce_widget_debounce_sec=0.1, ce_pause_sync_during_playback=True)
        debouncer = sync_fast.WidgetRefreshDebouncer()
        playing = [True]
        calls: list[bool] = []
        audio_checked = threading.Event()
        allow_continue = threading.Event()

        def slow_audio_check() -> bool:
            audio_checked.set()
            allow_continue.wait(timeout=2.0)
            return True

        try:
            # Start `_fire` in a background thread paused right before acquiring `_lock`
            seq = debouncer._timer_seq[False]
            t = threading.Thread(
                target=debouncer._fire,
                args=(False, seq, calls.append, lambda: playing[0], slow_audio_check),
            )
            t.start()
            self.assertTrue(audio_checked.wait(timeout=1.0))

            # Playback stops and flushes BEFORE `_fire` enters `_lock`
            playing[0] = False
            self.assertEqual(debouncer.flush_deferred(delay_sec=0.0), 0)

            # Release `_fire`: because playback state is checked under `_lock`, it executes now instead of stranding
            allow_continue.set()
            t.join(timeout=2.0)
            self.assertEqual(calls, [False])
        finally:
            allow_continue.set()
            debouncer.cancel_all()

    def test_playback_defers_immediate_and_trailing_scans_until_flush(self) -> None:
        config.set_override(ce_widget_debounce=True, ce_widget_debounce_sec=0.12, ce_pause_sync_during_playback=True)
        debouncer = sync_fast.WidgetRefreshDebouncer()
        playing = [False]
        calls: list[bool] = []

        try:
            # First trigger outside playback executes immediately
            self.assertTrue(debouncer.trigger(True, calls.append, is_playing_fn=lambda: playing[0]))
            self.assertEqual(calls, [True])

            # Second trigger within cooldown schedules a trailing timer
            self.assertFalse(debouncer.trigger(True, calls.append, is_playing_fn=lambda: playing[0]))
            # Playback starts BEFORE the trailing timer fires (reproduces CE 13:42:55 log)
            playing[0] = True
            time.sleep(0.22)
            self.assertEqual(calls, [True])
            self.assertGreaterEqual(sync_fast.get_stats()["widget_refreshes_deferred_playback"], 1)

            # Direct trigger during playback is also deferred without running
            self.assertFalse(debouncer.trigger(True, calls.append, is_playing_fn=lambda: playing[0]))
            self.assertEqual(calls, [True])

            # Stop playback -> event-driven flush runs exactly once
            playing[0] = False
            flushed = debouncer.flush_deferred(delay_sec=0.05)
            self.assertEqual(flushed, 1)
            time.sleep(0.15)
            self.assertEqual(calls, [True, True])
        finally:
            debouncer.cancel_all()

    def test_audio_skip_and_cross_channel_stagger(self) -> None:
        config.set_override(ce_widget_debounce=True, ce_widget_debounce_sec=0.25)
        debouncer = sync_fast.WidgetRefreshDebouncer()
        calls: list[tuple[bool, float]] = []

        def record(is_video: bool) -> None:
            calls.append((is_video, time.monotonic()))

        try:
            # Audio scan skipped when no active music library exists
            self.assertFalse(debouncer.trigger(False, record, has_audio_library_fn=lambda: False))
            self.assertEqual(calls, [])
            self.assertEqual(sync_fast.get_stats()["widget_refreshes_audio_skipped"], 1)

            # When active music library exists, video + audio triggered back-to-back are staggered
            self.assertTrue(debouncer.trigger(True, record, has_audio_library_fn=lambda: True))
            self.assertFalse(debouncer.trigger(False, record, has_audio_library_fn=lambda: True))
            self.assertEqual(len(calls), 1)

            time.sleep(0.35)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[0][0], True)
            self.assertEqual(calls[1][0], False)
            self.assertGreaterEqual(calls[1][1] - calls[0][1], 0.15)
        finally:
            debouncer.cancel_all()


if __name__ == "__main__":
    unittest.main()
