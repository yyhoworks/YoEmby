"""Unit tests for Emby library node index.xml icon sync and WebSocket refresh."""

from __future__ import annotations

from pathlib import Path
import importlib.util
import json
import queue as stdlib_queue
import sys
import threading
import time
import types
import unittest
from unittest import mock

ADDON_ROOT = Path(__file__).resolve().parents[1] / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import artwork, config  # noqa: E402


class _FakeFs:
    def __init__(self, initial: dict[str, bytes] | None = None):
        self.files: dict[str, bytes] = dict(initial or {})
        self.writes: list[tuple[str, bytes]] = []

    def read_str(self, path: str) -> str:
        return self.files[path].decode("utf-8", errors="replace")

    def write(self, path: str, data: bytes) -> None:
        self.files[path] = bytes(data)
        self.writes.append((path, bytes(data)))


def _make_xml(label: str, icon: str, order: str = "0") -> bytes:
    text = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
        f'<node order="{order}">\n'
        f"    <label>{label}</label>\n"
        f"    <icon>{icon}</icon>\n"
        "</node>"
    )
    return text.encode("utf-8")


OLD_ICON = (
    "image://epg@http%3A%2F%2F127.0.0.1%3A57342%2Fpicture%2Fserver1%2F"
    "p-293396-0-p-oldtag111%7Credirect-limit%3D1000%26amp%3Bfailonerror%3Dfalse/unknown"
)
NEW_ICON = (
    "image://epg@http%3A%2F%2F127.0.0.1%3A57342%2Fpicture%2Fserver1%2F"
    "p-293396-0-p-newtag222%7Credirect-limit%3D1000%26amp%3Bfailonerror%3Dfalse/unknown"
)


class NodeIconSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        with artwork._VIEW_REFRESH_LOCK:
            artwork._VIEW_REFRESH_ACTIVE.clear()
            artwork._VIEW_REFRESH_PENDING.clear()

    def tearDown(self) -> None:
        config.reset_defaults()
        with artwork._VIEW_REFRESH_LOCK:
            artwork._VIEW_REFRESH_ACTIVE.clear()
            artwork._VIEW_REFRESH_PENDING.clear()

    def test_unchanged_index_xml_performs_zero_writes(self) -> None:
        path = "special://profile/library/video/emby_movies_demo/index.xml"
        payload = _make_xml("EMBY: Demo (movies)", NEW_ICON)
        fs = _FakeFs({path: payload})

        changed = artwork.sync_existing_node_icon(path, NEW_ICON, read_fn=fs.read_str, write_fn=fs.write)
        self.assertFalse(changed)
        self.assertEqual(fs.writes, [])

    def test_updates_changed_emby_icon_and_preserves_custom_order_and_label(self) -> None:
        path = "special://profile/library/video/emby_movies_demo/index.xml"
        existing = _make_xml("My Custom Label", OLD_ICON, order="7")
        fs = _FakeFs({path: existing})

        changed = artwork.sync_existing_node_icon(path, NEW_ICON, read_fn=fs.read_str, write_fn=fs.write)
        self.assertTrue(changed)
        updated = fs.read_str(path)
        self.assertIn('<node order="7">', updated)
        self.assertIn("<label>My Custom Label</label>", updated)
        self.assertIn(f"<icon>{NEW_ICON}</icon>", updated)
        self.assertNotIn(OLD_ICON, updated)

    def test_updates_legacy_ukn_and_default_icon(self) -> None:
        for old_icon in (
            "special://profile/addon_data/plugin.service.emby-next-gen/temp/demo_293396.ukn",
            "DefaultMovies.png",
            "",
        ):
            path = "special://profile/library/video/emby_movies_demo/index.xml"
            fs = _FakeFs({path: _make_xml("EMBY: Demo (movies)", old_icon)})
            changed = artwork.sync_existing_node_icon(path, NEW_ICON, read_fn=fs.read_str, write_fn=fs.write)
            self.assertTrue(changed, f"Expected update from {old_icon!r}")
            self.assertIn(NEW_ICON, fs.read_str(path))

    def test_preserves_manual_non_emby_custom_icon(self) -> None:
        path = "special://profile/library/video/emby_movies_demo/index.xml"
        custom_icon = "/storage/covers/my_custom_movies.png"
        fs = _FakeFs({path: _make_xml("EMBY: Demo (movies)", custom_icon)})

        changed = artwork.sync_existing_node_icon(path, NEW_ICON, read_fn=fs.read_str, write_fn=fs.write)
        self.assertFalse(changed)
        self.assertEqual(fs.writes, [])

    def test_fail_closed_on_read_failure_empty_string_or_missing_icon_tag(self) -> None:
        path = "special://profile/library/video/emby_movies_demo/index.xml"
        custom = _make_xml("Custom", "/storage/custom.png")
        fs = _FakeFs({path: custom})
        # Production utils.readFileString() returns "" on transient I/O errors; must NOT overwrite.
        self.assertFalse(artwork.sync_existing_node_icon(path, NEW_ICON, read_fn=lambda _p: "", write_fn=fs.write))
        self.assertEqual(fs.writes, [])
        self.assertEqual(fs.files[path], custom)

        # Missing <icon> tag also fails closed.
        no_icon = b"<node order='0'><label>Custom</label></node>"
        fs2 = _FakeFs({path: no_icon})
        self.assertFalse(artwork.sync_existing_node_icon(path, NEW_ICON, read_fn=fs2.read_str, write_fn=fs2.write))
        self.assertEqual(fs2.writes, [])

    def test_respects_ce_sync_node_icons_and_master_kill_switch(self) -> None:
        path = "special://profile/library/video/emby_movies_demo/index.xml"
        for overrides in ({"ce_sync_node_icons": False}, {"ce_enabled": False}):
            config.reset_defaults()
            config.set_override(**overrides)
            fs = _FakeFs({path: _make_xml("EMBY: Demo (movies)", OLD_ICON)})
            changed = artwork.sync_existing_node_icon(path, NEW_ICON, read_fn=fs.read_str, write_fn=fs.write)
            self.assertFalse(changed)
            self.assertEqual(fs.writes, [])

    def test_websocket_refreshes_only_when_view_id_is_in_items_updated(self) -> None:
        calls: list[str] = []

        class _FakeViews:
            ServerData = {"ServerId": "srv-1"}
            ViewItems = {"293396": ["Chinese Movies", "movies", OLD_ICON]}

            def update_views(self) -> None:
                calls.append("update_views")

            def update_nodes(self) -> None:
                calls.append("update_nodes")

        views = _FakeViews()
        # Regular movie update carrying library ID only in CollectionFolders must NOT trigger view refresh
        triggered = artwork.maybe_refresh_changed_view_nodes(
            views,
            {"ItemsUpdated": ["927783"], "CollectionFolders": ["293396"]},
            start_thread_fn=lambda fn, args: fn(*args),
        )
        self.assertFalse(triggered)
        self.assertEqual(calls, [])

        # Library itself in ItemsUpdated MUST trigger update_views + update_nodes
        triggered = artwork.maybe_refresh_changed_view_nodes(
            views,
            {"ItemsUpdated": ["293396"], "CollectionFolders": []},
            start_thread_fn=lambda fn, args: fn(*args),
        )
        self.assertTrue(triggered)
        self.assertEqual(calls, ["update_views", "update_nodes"])

    def test_websocket_skips_when_shutting_down_without_leaking_active_token(self) -> None:
        spawned: list[object] = []

        class _FakeViews:
            ServerData = {"ServerId": "srv-shut"}
            ViewItems = {"293396": ["Chinese Movies", "movies", OLD_ICON]}

        triggered = artwork.maybe_refresh_changed_view_nodes(
            _FakeViews(),
            {"ItemsUpdated": ["293396"]},
            start_thread_fn=lambda fn, args: spawned.append((fn, args)),
            is_shutdown_fn=lambda: True,
        )
        self.assertFalse(triggered)
        self.assertEqual(spawned, [])
        self.assertNotIn("srv-shut", artwork._VIEW_REFRESH_ACTIVE)

    def test_websocket_worker_exception_logs_and_releases_active_slot(self) -> None:
        logs: list[tuple[str, int]] = []

        class _BrokenViews:
            ServerData = {"ServerId": "srv-err"}
            ViewItems = {"293396": ["Chinese Movies", "movies", OLD_ICON]}

            def update_views(self) -> None:
                raise RuntimeError("boom")

            def update_nodes(self) -> None:
                pass

        triggered = artwork.maybe_refresh_changed_view_nodes(
            _BrokenViews(),
            {"ItemsUpdated": ["293396"]},
            start_thread_fn=lambda fn, args: fn(*args),
            log_fn=lambda msg, lvl: logs.append((msg, lvl)),
        )
        self.assertTrue(triggered)
        self.assertEqual(len(logs), 1)
        self.assertIn("boom", logs[0][0])
        self.assertNotIn("srv-err", artwork._VIEW_REFRESH_ACTIVE)

    def test_websocket_coalesces_concurrent_view_refreshes_and_token_owned_cleanup(self) -> None:
        gate = threading.Event()
        entered = threading.Event()
        runs = 0

        class _SlowViews:
            ServerData = {"ServerId": "srv-coal"}
            ViewItems = {"293396": ["Chinese Movies", "movies", OLD_ICON]}

            def update_views(self) -> None:
                nonlocal runs
                runs += 1
                entered.set()
                gate.wait(timeout=2.0)

            def update_nodes(self) -> None:
                pass

        threads: list[threading.Thread] = []

        def _spawn(fn, args):
            t = threading.Thread(target=fn, args=args)
            t.start()
            threads.append(t)

        views = _SlowViews()
        self.assertTrue(
            artwork.maybe_refresh_changed_view_nodes(views, {"ItemsUpdated": ["293396"]}, start_thread_fn=_spawn)
        )
        self.assertTrue(entered.wait(timeout=1.0))
        self.assertTrue(
            artwork.maybe_refresh_changed_view_nodes(views, {"ItemsUpdated": ["293396"]}, start_thread_fn=_spawn)
        )
        self.assertEqual(len(threads), 1)
        gate.set()
        threads[0].join(timeout=2.0)
        self.assertEqual(runs, 2)
        self.assertNotIn("srv-coal", artwork._VIEW_REFRESH_ACTIVE)


class _ThreadSafeFakeFs(_FakeFs):
    def __init__(self, initial: dict[str, bytes] | None = None, write_delay: float = 0.0):
        super().__init__(initial)
        self._lock = threading.Lock()
        self._write_delay = write_delay

    def exists(self, path: str) -> bool:
        with self._lock:
            return path in self.files

    def read_str(self, path: str) -> str:
        with self._lock:
            data = self.files.get(path, b"")
        return data.decode("utf-8", errors="replace")

    def write(self, path: str, data: bytes) -> None:
        if self._write_delay > 0:
            time.sleep(self._write_delay)
        with self._lock:
            self.files[path] = bytes(data)
            self.writes.append((path, bytes(data)))


def _load_views_module(fs: _ThreadSafeFakeFs, *, on_refresh=None):
    """Load real emby/views.py with isolated in-memory Kodi stubs (no sys.modules leak)."""
    fake_xbmc = types.ModuleType("xbmc")
    fake_xbmc.log = lambda *_a, **_kw: None

    fake_xbmcvfs = types.ModuleType("xbmcvfs")
    fake_xbmcvfs.exists = fs.exists

    fake_utils = types.ModuleType("helper.utils")
    fake_utils.BoxSetsToTags = False
    fake_utils.SystemShutdown = False
    fake_utils.xspplaylists = False
    fake_utils.maxnodeitems = 25
    fake_utils.Translate = lambda key: f"T_{key}"
    fake_utils.valid_Filename = lambda name: "".join(c if c.isalnum() or c in "_-" else "_" for c in str(name))
    fake_utils.mkDir = lambda _path: None
    fake_utils.writeFile = fs.write
    fake_utils.readFileString = fs.read_str
    fake_utils.delFile = lambda _path: None
    fake_utils.delFolder = lambda _path: None
    fake_utils.download_Icon = lambda *_a, **_kw: ""
    fake_utils.encode_XML = lambda s: str(s).replace("&", "&amp;")
    fake_utils.decode_XML = lambda s: str(s)
    fake_utils.image_url_encode = lambda url, fn: f"image://epg@{url}/{fn}"
    fake_utils.refresh_widgets = on_refresh if on_refresh is not None else (lambda _is_video: None)

    fake_helper_pkg = types.ModuleType("helper")
    fake_helper_pkg.utils = fake_utils

    fake_dbio = types.ModuleType("database.dbio")
    fake_dbio.DBOpenRO = lambda *_a, **_kw: None
    fake_dbio.DBCloseRO = lambda *_a, **_kw: None
    fake_db_pkg = types.ModuleType("database")
    fake_db_pkg.dbio = fake_dbio

    views_path = ADDON_ROOT / "emby" / "views.py"
    spec = importlib.util.spec_from_file_location("_ce_test_views_mod", str(views_path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    stubs = {
        "xbmc": fake_xbmc,
        "xbmcvfs": fake_xbmcvfs,
        "helper": fake_helper_pkg,
        "helper.utils": fake_utils,
        "database": fake_db_pkg,
        "database.dbio": fake_dbio,
    }
    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module, fake_utils


class ViewsConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()

    def tearDown(self) -> None:
        config.reset_defaults()

    def test_concurrent_update_nodes_serializes_state_and_writes_each_index_once(self) -> None:
        synced_idx = "special://profile/library/video/emby_movies_DemoMovies/index.xml"
        dynamic_idx = "special://profile/library/video/emby_dynamic_movies_DemoMovies/index.xml"
        fs = _ThreadSafeFakeFs(
            {
                synced_idx: _make_xml("EMBY: DemoMovies (movies)", OLD_ICON),
                dynamic_idx: _make_xml("EMBY DYNAMIC: DemoMovies (movies)", OLD_ICON),
            },
            write_delay=0.01,
        )
        refresh_calls: list[bool] = []
        lock_free_during_refresh: list[bool] = []
        views_holder: list[object] = []

        def _on_refresh(is_video: bool) -> None:
            refresh_calls.append(is_video)
            v = views_holder[0]
            # Verify from another thread that Views._lock is NOT held during refresh_widgets
            res: list[bool] = []

            def _probe() -> None:
                acquired = v._lock.acquire(blocking=False)
                if acquired:
                    v._lock.release()
                res.append(acquired)

            t = threading.Thread(target=_probe)
            t.start()
            t.join(timeout=2.0)
            lock_free_during_refresh.append(bool(res and res[0]))

        views_mod, _ = _load_views_module(fs, on_refresh=_on_refresh)
        shared_views = {"293396": ["DemoMovies", "movies", OLD_ICON]}
        views = views_mod.Views(
            {"ServerId": "srv1"},
            shared_views,
            [("293396", "DemoMovies", "Movie", "video")],
            types.SimpleNamespace(get_views=lambda: {"Items": []}),
        )
        views_holder.append(views)
        expected_dynamic_len = len(views.Nodes["NodesDynamic"])
        expected_synced_len = len(views.Nodes["NodesSynced"])

        # Now update ViewItems icon in-place and race two concurrent update_nodes() calls
        fs.writes.clear()
        refresh_calls.clear()
        lock_free_during_refresh.clear()
        shared_views["293396"][2] = NEW_ICON.replace("&amp;", "&")

        barrier = threading.Barrier(2)
        errors: list[Exception] = []

        def _runner() -> None:
            try:
                barrier.wait(timeout=2.0)
                views.update_nodes()
            except Exception as exc:  # pragma: no cover - assertion target
                errors.append(exc)

        t1 = threading.Thread(target=_runner)
        t2 = threading.Thread(target=_runner)
        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        self.assertEqual(errors, [])
        # Each index.xml must be rewritten exactly once across both concurrent callers
        written_indexes = [p for p, _ in fs.writes if p.endswith("/index.xml")]
        self.assertEqual(written_indexes.count(synced_idx), 1)
        self.assertEqual(written_indexes.count(dynamic_idx), 1)
        # Final Nodes must remain complete with exact single-threaded counts (no truncation or duplicates)
        self.assertEqual(len(views.Nodes["NodesDynamic"]), expected_dynamic_len)
        self.assertEqual(len(views.Nodes["NodesSynced"]), expected_synced_len)
        demo_dyn = [n for n in views.Nodes["NodesDynamic"] if n.get("title") == "DemoMovies"]
        demo_sync = [n for n in views.Nodes["NodesSynced"] if n.get("title") == "DemoMovies"]
        self.assertEqual(len(demo_dyn), 1)
        self.assertEqual(len(demo_sync), 1)
        self.assertEqual(demo_dyn[0]["icon"], NEW_ICON.replace("&amp;", "&"))
        self.assertEqual(demo_sync[0]["icon"], NEW_ICON.replace("&amp;", "&"))
        # Verify atomic swap against lock-free Nodes/PictureNodes readers (e.g. pluginmenu.browse)
        self.assertEqual(refresh_calls, [True])
        self.assertEqual(lock_free_during_refresh, [True])

    def test_concurrent_readers_never_observe_empty_or_partial_nodes_or_picture_nodes(self) -> None:
        fs = _ThreadSafeFakeFs(write_delay=0.005)
        views_mod, _ = _load_views_module(fs)
        shared_views = {
            "293396": ["DemoMovies", "movies", OLD_ICON],
            "444555": ["DemoPhotos", "homevideos", OLD_ICON],
        }
        views = views_mod.Views(
            {"ServerId": "srv1"},
            shared_views,
            [
                ("293396", "DemoMovies", "Movie", "video"),
                ("444555", "DemoPhotos", "Video", "video"),
            ],
            types.SimpleNamespace(get_views=lambda: {"Items": []}),
        )
        expected_dyn = len(views.Nodes["NodesDynamic"])
        expected_sync = len(views.Nodes["NodesSynced"])
        pic_key = "homephotos_DemoPhotos/"
        self.assertIn(pic_key, views.PictureNodes)
        expected_pic_len = len(views.PictureNodes[pic_key])

        barrier = threading.Barrier(2)
        stop = threading.Event()
        samples = 0
        errors: list[str] = []

        def _writer() -> None:
            barrier.wait(timeout=2.0)
            try:
                for _ in range(3):
                    views.update_nodes()
                # Also exercise direct add_nodes() caller path (hooks/monitor.py:419-420)
                views.add_nodes({"ContentType": "rootvideo"}, False)
            finally:
                stop.set()

        def _reader() -> None:
            nonlocal samples
            barrier.wait(timeout=2.0)
            while not stop.is_set():
                nodes_snap = views.Nodes
                pics_snap = views.PictureNodes
                if len(nodes_snap["NodesDynamic"]) != expected_dyn:
                    errors.append(f"partial NodesDynamic: {len(nodes_snap['NodesDynamic'])} != {expected_dyn}")
                    return
                if len(nodes_snap["NodesSynced"]) < expected_sync:
                    errors.append(f"partial NodesSynced: {len(nodes_snap['NodesSynced'])} < {expected_sync}")
                    return
                if pic_key not in pics_snap or len(pics_snap[pic_key]) != expected_pic_len:
                    errors.append(f"missing/partial PictureNodes[{pic_key}]")
                    return
                samples += 1

        tw = threading.Thread(target=_writer)
        tr = threading.Thread(target=_reader)
        tw.start()
        tr.start()
        tw.join(timeout=10.0)
        tr.join(timeout=10.0)

        self.assertEqual(errors, [])
        self.assertGreater(samples, 0)

    def test_update_views_keeps_network_io_outside_lock_and_preserves_shared_dict_alias(self) -> None:
        fs = _ThreadSafeFakeFs()
        views_mod, _ = _load_views_module(fs)
        shared_views = {"293396": ["Movies", "movies", OLD_ICON]}
        views_holder: list[object] = []
        lock_free_during_api: list[bool] = []

        def _fake_get_views():
            v = views_holder[0]
            res: list[bool] = []

            def _probe() -> None:
                acquired = v._lock.acquire(blocking=False)
                if acquired:
                    v._lock.release()
                res.append(acquired)

            t = threading.Thread(target=_probe)
            t.start()
            t.join(timeout=2.0)
            lock_free_during_api.append(bool(res and res[0]))
            return {
                "Items": [
                    {"Id": "293396", "Name": "Movies", "Type": "CollectionFolder", "CollectionType": "movies", "ImageTags": {"Primary": "tagNEW"}},
                    {"Id": "999001", "Name": "Anime", "Type": "CollectionFolder", "CollectionType": "tvshows", "ImageTags": {"Primary": "tagANIME"}},
                ]
            }

        api = types.SimpleNamespace(get_views=_fake_get_views)
        views = views_mod.Views({"ServerId": "srv1"}, shared_views, [], api)
        views_holder.append(views)

        views.update_views()

        # Shared dict identity MUST be preserved so EmbyServer.ViewItems and API.ViewItems stay in sync
        self.assertIs(views.ViewItems, shared_views)
        self.assertEqual(lock_free_during_api, [True])
        self.assertIn("293396", shared_views)
        self.assertIn("999001", shared_views)
        self.assertIn("tagNEW", shared_views["293396"][2])
        self.assertEqual(shared_views["999001"][0], "Anime")

    def test_concurrent_view_addition_during_iteration_has_no_runtime_error(self) -> None:
        fs = _ThreadSafeFakeFs()
        views_mod, _ = _load_views_module(fs)
        shared_views = {"base_0": ["Base", "movies", OLD_ICON]}
        counter = 0

        def _growing_get_views():
            nonlocal counter
            counter += 1
            return {
                "Items": [
                    {
                        "Id": f"new_{counter}_{j}",
                        "Name": f"Lib{counter}_{j}",
                        "Type": "CollectionFolder",
                        "CollectionType": "movies",
                        "ImageTags": {},
                    }
                    for j in range(5)
                ]
            }

        views = views_mod.Views({"ServerId": "srv-grow"}, shared_views, [], types.SimpleNamespace(get_views=_growing_get_views))
        barrier = threading.Barrier(2)
        stop = threading.Event()
        read_rounds = 0
        errors: list[Exception] = []

        def _mutator() -> None:
            barrier.wait(timeout=2.0)
            try:
                for _ in range(30):
                    views.update_views()
                    time.sleep(0.001)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)
            finally:
                stop.set()

        def _reader() -> None:
            nonlocal read_rounds
            barrier.wait(timeout=2.0)
            try:
                while not stop.is_set():
                    artwork.maybe_refresh_changed_view_nodes(
                        views,
                        {"ItemsUpdated": ["non_matching_item"]},
                        start_thread_fn=lambda _fn, _args: None,
                    )
                    _ = views.get_view_items_snapshot()
                    read_rounds += 1
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        t_w = threading.Thread(target=_mutator)
        t_r = threading.Thread(target=_reader)
        t_w.start()
        t_r.start()
        t_w.join(timeout=5.0)
        t_r.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertGreater(read_rounds, 5)
        self.assertGreaterEqual(len(shared_views), 150)

        # Verify pluginmenu.py & library.py use the locked snapshot helper
        pluginmenu_src = (ADDON_ROOT / "helper" / "pluginmenu.py").read_text(encoding="utf-8")
        self.assertIn("for LibraryId in utils.EmbyServers[ServerIds[Selection]].Views.get_view_items_snapshot():", pluginmenu_src)
        library_src = (ADDON_ROOT / "database" / "library.py").read_text(encoding="utf-8")
        self.assertIn("AvailableLibs = self.Views.get_view_items_snapshot()", library_src)

    def test_player_skips_native_db_lookup_for_unscraped_non_library_files(self) -> None:
        """Execute real helper/player.py PlayerCommands avstart path across playback scenarios."""
        db_opens: list[tuple[str, str]] = []
        native_lookups: list[tuple[object, object]] = []
        bluray_lookups: list[str] = []

        class _FakeEmbyDb:
            def get_nativemode_data(self, kodi_id, kodi_type):
                native_lookups.append((kodi_id, kodi_type))
                return None, None, None, None, None

            def get_mediasource_EmbyID_by_path_like(self, path):
                bluray_lookups.append(path)
                return "emby-iso-1" if "TestBD" in path else None

            def get_mediasourceid_by_path(self, _path):
                return "ms-1"

            def get_mediasource(self, _emby_id):
                return []

            def get_videostreams(self, _emby_id):
                return []

        fake_xbmc = types.ModuleType("xbmc")
        fake_xbmc.log = lambda *_a, **_kw: None

        fake_utils = types.ModuleType("helper.utils")
        fake_utils.DebugLog = False
        fake_utils.SystemShutdown = False
        fake_utils.sleep = lambda _s: None
        fake_utils.RemoteMode = False
        fake_utils.enableCinemaMovies = False
        fake_utils.enableCinemaEpisodes = False
        fake_utils.SelectDefaultVideoversion = True
        fake_utils.SendJson = lambda *_a, **_kw: {}
        fake_utils.get_EmbyId_ServerId_by_Fake_KodiId = lambda _kid: (None, None)
        fake_utils.currenttime = lambda: 0
        fake_utils.EmbyServers = {"srv1": types.SimpleNamespace(ServerData={"ServerId": "srv1"}, EmbySession=[])}
        fake_utils.SafeLock = lambda lock: lock
        fake_utils.start_thread = lambda *_a, **_kw: None
        fake_utils.addon_path = ""
        fake_utils.ItemSkipUpdate = []

        class _FakeQueue:
            def __init__(self):
                self._q: stdlib_queue.Queue = stdlib_queue.Queue()

            def put(self, item):
                self._q.put(item)

            def get(self):
                return self._q.get(timeout=2.0)

        fake_queue_mod = types.ModuleType("helper.queue")
        fake_queue_mod.Queue = _FakeQueue

        current_filepath = ["/storage/videos/yoplayer-selftest-sdr.avi"]
        fake_playerops = types.ModuleType("helper.playerops")
        fake_playerops.PlayerId = 1
        fake_playerops.AVStart = False
        fake_playerops.AVChange = False
        fake_playerops.GetPlayerFilepath = lambda: current_filepath[0]
        fake_playerops.GetPlaylistPosition = lambda _pid: 0
        fake_playerops.RemoteCommand = lambda *_a, **_kw: None

        fake_cache = types.ModuleType("helper.cache")
        fake_cache.update_querycache_userdata = lambda *_a, **_kw: None

        fake_helper_pkg = types.ModuleType("helper")
        fake_helper_pkg.utils = fake_utils
        fake_helper_pkg.playerops = fake_playerops
        fake_helper_pkg.queue = fake_queue_mod
        fake_helper_pkg.cache = fake_cache

        fake_dbio = types.ModuleType("database.dbio")
        fake_dbio.DBOpenRO = lambda sid, tag: (db_opens.append((sid, tag)), _FakeEmbyDb())[1]
        fake_dbio.DBCloseRO = lambda *_a, **_kw: None
        fake_db_pkg = types.ModuleType("database")
        fake_db_pkg.dbio = fake_dbio

        fake_listitem = types.ModuleType("emby.listitem")
        fake_emby_pkg = types.ModuleType("emby")
        fake_emby_pkg.listitem = fake_listitem

        fake_skip = types.ModuleType("dialogs.skipintrocredits")
        fake_dialogs_pkg = types.ModuleType("dialogs")
        fake_dialogs_pkg.skipintrocredits = fake_skip

        player_path = ADDON_ROOT / "helper" / "player.py"
        spec = importlib.util.spec_from_file_location("_ce_test_player_mod", str(player_path))
        assert spec is not None and spec.loader is not None
        player_mod = importlib.util.module_from_spec(spec)
        stubs = {
            "xbmc": fake_xbmc,
            "helper": fake_helper_pkg,
            "helper.utils": fake_utils,
            "helper.playerops": fake_playerops,
            "helper.queue": fake_queue_mod,
            "helper.cache": fake_cache,
            "database": fake_db_pkg,
            "database.dbio": fake_dbio,
            "emby": fake_emby_pkg,
            "emby.listitem": fake_listitem,
            "dialogs": fake_dialogs_pkg,
            "dialogs.skipintrocredits": fake_skip,
        }
        with mock.patch.dict(sys.modules, stubs):
            spec.loader.exec_module(player_mod)
            player_mod.set_PlayerId = lambda _ev: None
            player_mod.GetPlaylistPosition = lambda _pid: 0
            player_mod.close_SkipIntroDialog = lambda: None
            player_mod.close_SkipCreditsDialog = lambda: None
            player_mod.load_from_cache = lambda *_a, **_kw: True
            player_mod.load_queuePlayingItem = lambda: None
            player_mod.init_EmbyPlayback = lambda: None
            player_mod.ce_play_bridge = types.SimpleNamespace(publish_from_native=lambda *_a, **_kw: {})

            # 1. Unscraped local file (no item.id -> KodiId=0, KodiType=0): must NOT open DB or call get_nativemode_data
            current_filepath[0] = "/storage/videos/yoplayer-selftest-sdr.avi"
            player_mod.PlayerEventsQueue.put(("avstart", json.dumps({"item": {"title": "yoplayer-selftest-sdr.avi", "type": "movie"}, "player": {"playerid": 1}})))
            player_mod.PlayerEventsQueue.put("QUIT")
            player_mod._PlayerCommands_loop()
            self.assertEqual(db_opens, [])
            self.assertEqual(native_lookups, [])

            # 2. Valid native library movie (KodiId=42, KodiType="movie"): MUST call get_nativemode_data(42, "movie")
            current_filepath[0] = "smb://nas.lan/Movies/Demo.mkv"
            player_mod.PlayerEventsQueue.put(("avstart", json.dumps({"item": {"id": 42, "type": "movie"}, "player": {"playerid": 1}})))
            player_mod.PlayerEventsQueue.put("QUIT")
            player_mod._PlayerCommands_loop()
            self.assertEqual(native_lookups, [(42, "movie")])

            # 3. Bluray ISO without KodiId (path lookup yields EmbyId): MUST still enter native path without calling get_nativemode_data(0, 0)
            native_lookups.clear()
            current_filepath[0] = "bluray://udf%3A%2F%2F%2Fmedia%2FTestBD.iso//BDMV/index.bdmv"
            player_mod.PlayerEventsQueue.put(("avstart", json.dumps({"item": {"title": "TestBD.iso", "type": "movie"}, "player": {"playerid": 1}})))
            player_mod.PlayerEventsQueue.put("QUIT")
            player_mod._PlayerCommands_loop()
            self.assertEqual(native_lookups, [])
            self.assertEqual(bluray_lookups, ["/media/TestBD.iso"])
            self.assertEqual(player_mod.PlayingItem[0]["ItemId"], "emby-iso-1")


if __name__ == "__main__":
    unittest.main()
