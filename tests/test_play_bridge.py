"""Unit tests for ce_opt.play_bridge (YoPlayer metadata bridge & lazy skip dialogs)."""

from __future__ import annotations

import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
ADDON = ROOT / "plugin.service.emby-next-gen"
if str(ADDON) not in sys.path:
    sys.path.insert(0, str(ADDON))

from ce_opt import config as ce_config, play_bridge


class _FakeWindow:
    def __init__(self):
        self.props: dict[str, str] = {}

    def getProperty(self, key: str) -> str:
        return self.props.get(key, "")

    def setProperty(self, key: str, val: str) -> None:
        self.props[key] = val

    def clearProperty(self, key: str) -> None:
        self.props.pop(key, None)


class _FakeCursor:
    def __init__(self, row):
        self._row = row
        self.queries = []

    def execute(self, sql, params):
        self.queries.append((sql, params))

    def fetchone(self):
        return self._row


class _FakeDbio:
    def __init__(self, folder_row):
        self.cursor = _FakeCursor(folder_row)
        self.opened = 0
        self.closed = 0

    def DBOpenRO(self, server_id, tag):
        self.opened += 1
        return types.SimpleNamespace(cursor=self.cursor)

    def DBCloseRO(self, server_id, tag):
        self.closed += 1


class PlayBridgeTests(unittest.TestCase):
    def setUp(self):
        ce_config._STATE["ce_enabled"] = True
        ce_config._STATE["ce_play_bridge"] = True

    def test_lan_host_and_url_detection(self):
        self.assertTrue(play_bridge.is_lan_host("192.168.1.20"))
        self.assertTrue(play_bridge.is_lan_host("10.0.0.5"))
        self.assertTrue(play_bridge.is_lan_host("172.16.0.10"))
        self.assertTrue(play_bridge.is_lan_host("100.64.0.2"))
        self.assertTrue(play_bridge.is_lan_host("nas.local"))
        self.assertTrue(play_bridge.is_lan_host("localhost"))
        self.assertFalse(play_bridge.is_lan_host("emby.example.com"))
        self.assertFalse(play_bridge.is_lan_host("198.51.100.12"))
        self.assertTrue(play_bridge.is_lan_server_url("http://192.168.1.50:8096"))
        self.assertFalse(play_bridge.is_lan_server_url("https://emby.example.com:443"))

    def test_sanitize_strips_tokens_and_credentials(self):
        self.assertEqual(
            play_bridge.sanitize_real_path("http://192.0.2.10:8796/s/abc/Demo.mkv?k=secret123#t=1"),
            "http://192.0.2.10:8796/s/abc/Demo.mkv",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("davs://demo_user:pass@cloud.example.test/dav/A.mkv?x=1"),
            "davs://cloud.example.test/dav/A.mkv",
        )

    def test_sanitize_handles_at_sign_in_password_and_preserves_path_at(self):
        self.assertEqual(
            play_bridge.sanitize_real_path("smb://demo_user:p@ss@nas.lan/Movies/Film.mkv"),
            "smb://nas.lan/Movies/Film.mkv",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("smb://demo_user:p@ss@word@nas.lan:445/Movies/film@2026.mkv"),
            "smb://nas.lan:445/Movies/film@2026.mkv",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("dav://demo_user:a@b@cloud.example.test/dav/A@1.mkv?token=secret#frag"),
            "dav://cloud.example.test/dav/A@1.mkv",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("https://demo_user:p@ss@emby.example.com:8920/emby/Videos/1/stream?api_key=xyz#t=5"),
            "https://emby.example.com:8920/emby/Videos/1/stream",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("smb://demo_user:p@ss@nas.lan"),
            "smb://nas.lan",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("smb://nas.lan/Movies/film@2026.mkv"),
            "smb://nas.lan/Movies/film@2026.mkv",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path(r"\\192.168.1.10\Movies\film@2026.mkv"),
            r"\\192.168.1.10\Movies\film@2026.mkv",
        )
        # Mixed-case schemes, bracketed IPv6 hosts with ports, malformed/empty userinfo, and Kodi pipe options
        self.assertEqual(
            play_bridge.sanitize_real_path("SMB://demo_user:p@ss@[2001:db8::1]:445/Movies/Demo.mkv"),
            "SMB://[2001:db8::1]:445/Movies/Demo.mkv",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("HTTPS://demo_user:p@ss@[::ffff:192.168.1.2]:8920/emby/stream?api_key=x|User-Agent=Kodi"),
            "HTTPS://[::ffff:192.168.1.2]:8920/emby/stream",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("DAVS://:p@ss@cloud.example.test/dav/A.mkv?k=1"),
            "DAVS://cloud.example.test/dav/A.mkv",
        )
        self.assertEqual(
            play_bridge.sanitize_real_path("smb://@nas.lan/Movies/A.mkv"),
            "smb://nas.lan/Movies/A.mkv",
        )

    def test_classify_source_matrix(self):
        self.assertEqual(
            play_bridge.classify_source(
                "http://192.0.2.10:8796/s/abc/Demo.mkv?k=secret",
                emby_folder="/Cloud/Strm/Movies/Demo.strm",
                server_url="http://192.168.1.10:8096",
            ),
            ("cloud", True),
        )
        self.assertEqual(
            play_bridge.classify_source(
                "davs://cloud.example.test/Movies/Demo.mkv",
                server_url="http://192.168.1.10:8096",
            ),
            ("cloud", True),
        )
        self.assertEqual(
            play_bridge.classify_source(
                r"\\192.0.2.10\disk1\Movies\Demo.mkv",
                server_url="https://emby.example.com",
            ),
            ("local", False),
        )
        self.assertEqual(
            play_bridge.classify_source(
                "/media/Movies/PublicFilm.mkv",
                emby_folder="/media/Movies/PublicFilm.mkv",
                server_url="https://emby.example.com",
            ),
            ("online", False),
        )
        self.assertEqual(
            play_bridge.classify_source(
                "/volume1/Movies/LocalFilm.mkv",
                emby_folder="/volume1/Movies/LocalFilm.mkv",
                server_url="http://192.168.1.10:8096",
            ),
            ("local", True),
        )

    def test_publish_and_clear_roundtrip(self):
        win = _FakeWindow()
        dbio = _FakeDbio(("/Cloud/Strm/Shows/Demo/Season 1/Demo.strm",))
        servers = {
            "srv1": types.SimpleNamespace(ServerData={"ServerUrl": "http://192.168.1.10:8096"})
        }
        meta = {
            "ServerId": "srv1",
            "EmbyId": "885371",
            "KodiId": 408,
            "Type": "episode",
            "SelectionIndexMediaSource": 0,
            "MediaSources": [
                [{"Path": "http://192.0.2.10:8796/s/id/Demo_S01E01.mkv?k=topsecret", "Size": 4037269258}]
            ],
        }
        props = play_bridge.publish_from_metadata(meta, servers, dbio=dbio, window=win)
        self.assertEqual(props["SourceKind"], "cloud")
        self.assertEqual(win.props["YoEmby.Play.Schema"], "1")
        self.assertEqual(win.props["YoEmby.Play.KodiId"], "408")
        self.assertEqual(win.props["YoEmby.Play.SizeBytes"], "4037269258")
        self.assertNotIn("topsecret", win.props["YoEmby.Play.RealPath"])
        self.assertEqual(win.props["YoEmby.Play.Folder"], "/Cloud/Strm/Shows/Demo/Season 1/Demo.strm")
        self.assertEqual((dbio.opened, dbio.closed), (1, 1))
        snap = __import__("json").loads(win.props["YoEmby.Play.Snapshot"])
        self.assertEqual(snap["KodiId"], "408")
        self.assertEqual(snap["Type"], "episode")
        self.assertEqual(snap["SizeBytes"], "4037269258")
        self.assertTrue(snap["Gen"].isdigit())

        # Seamless switch: Item A stopping must NOT wipe Item B's already-published properties
        self.assertFalse(play_bridge.clear(window=win, expected_item_id="999999"))
        self.assertEqual(win.props["YoEmby.Play.ItemId"], "885371")
        self.assertTrue(play_bridge.clear(window=win, expected_item_id="885371"))
        self.assertEqual(win.props, {})

    def test_ipv6_public_vs_lan_classification(self):
        self.assertFalse(play_bridge.is_lan_host("2001:db8::1"))
        self.assertFalse(play_bridge.is_lan_server_url("https://[2001:db8::42]:8920"))
        self.assertTrue(play_bridge.is_lan_host("::1"))
        self.assertTrue(play_bridge.is_lan_host("fd12:3456:789a::1"))
        self.assertTrue(play_bridge.is_lan_host("fe80::1"))
        self.assertTrue(play_bridge.is_lan_host("nas"))

    def test_ipv4_mapped_ipv6_lan_classification(self):
        self.assertTrue(play_bridge.is_lan_host("::ffff:192.168.1.2"))
        self.assertTrue(play_bridge.is_lan_host("[::ffff:10.0.0.5]"))
        self.assertTrue(play_bridge.is_lan_host("::ffff:127.0.0.1"))
        self.assertTrue(play_bridge.is_lan_host("::ffff:100.64.0.2"))
        self.assertTrue(play_bridge.is_lan_host("::ffff:c0a8:0102"))
        self.assertFalse(play_bridge.is_lan_host("::ffff:198.51.100.12"))
        self.assertTrue(play_bridge.is_lan_server_url("http://[::ffff:192.168.1.2]:8096"))
        self.assertFalse(play_bridge.is_lan_server_url("https://[::ffff:198.51.100.12]:8920"))

    def test_publish_respects_kill_switch(self):
        ce_config._STATE["ce_play_bridge"] = False
        win = _FakeWindow()
        props = play_bridge.publish_from_metadata({"EmbyId": "1"}, {}, window=win)
        self.assertEqual(props, {})
        self.assertEqual(win.props, {})

    def test_lazy_skip_dialog_proxy(self):
        created = []

        class _FakeDlg:
            def __init__(self):
                self.dialog_open = False
                self.jump_fn = None
                self.shown = 0
                self.closed = 0
                created.append(self)

            def set_JumpFunction(self, fn):
                self.jump_fn = fn

            def show(self):
                self.dialog_open = True
                self.shown += 1

            def close(self):
                self.dialog_open = False
                self.closed += 1

        proxy = play_bridge.LazySkipDialogProxy(_FakeDlg)
        fn = lambda: None
        proxy.set_JumpFunction(fn)
        self.assertEqual(len(created), 0)
        self.assertFalse(proxy.dialog_open)
        proxy.close()
        self.assertEqual(len(created), 0)

        proxy.show()
        self.assertEqual(len(created), 1)
        self.assertIs(created[0].jump_fn, fn)
        self.assertTrue(proxy.dialog_open)
        proxy.close()
        self.assertFalse(proxy.dialog_open)
        self.assertEqual(created[0].closed, 1)

    def test_webservice_has_duplicate_bind_guard(self):
        ws = (ADDON / "hooks/webservice.py").read_text(encoding="utf-8")
        self.assertIn("if Running and Socket is not None:", ws)
        self.assertIn("ce_play_bridge.publish_from_metadata", ws)


if __name__ == "__main__":
    unittest.main()
