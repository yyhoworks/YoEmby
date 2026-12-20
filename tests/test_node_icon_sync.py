"""Unit tests for Emby library node index.xml icon sync and WebSocket refresh."""

from __future__ import annotations

from pathlib import Path
import sys
import threading
import unittest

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


if __name__ == "__main__":
    unittest.main()
