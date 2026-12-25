"""Regression unit tests for v12.4.24-ce.14 selective upstream fixes & update guard."""

from __future__ import annotations

import importlib
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ADDON_ROOT = Path(__file__).resolve().parent.parent / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import (  # noqa: E402
    config,
    db_opt,
    health_collect,
    health_storage,
    health_views,
    i18n,
    stream_meta,
)


def _install_kodi_stubs() -> dict[str, types.ModuleType | None]:
    """Install minimal Kodi stubs so upstream modules can be imported in pure Python."""
    saved: dict[str, types.ModuleType | None] = {}
    names = ("xbmc", "xbmcgui", "xbmcvfs", "xbmcaddon", "xbmcplugin")
    for name in names:
        saved[name] = sys.modules.get(name)

    xbmc_mod = types.ModuleType("xbmc")
    xbmc_mod.log = lambda *_a, **_kw: None
    xbmc_mod.sleep = lambda *_a, **_kw: None
    xbmc_mod.getCondVisibility = lambda *_a, **_kw: False
    xbmc_mod.getInfoLabel = lambda *_a, **_kw: ""
    xbmc_mod.executebuiltin = lambda *_a, **_kw: None
    xbmc_mod.executeJSONRPC = lambda *_a, **_kw: '{"result":{}}'
    xbmc_mod.getLanguage = lambda *_a, **_kw: "Chinese"

    class _FakeMonitor:
        def waitForAbort(self, _t=0):
            return False

        def abortRequested(self):
            return False

    class _FakePlayer:
        pass

    xbmc_mod.Monitor = _FakeMonitor
    xbmc_mod.Player = _FakePlayer

    xbmcgui_mod = types.ModuleType("xbmcgui")
    xbmcgui_mod.Dialog = lambda: types.SimpleNamespace(
        ok=lambda *_a, **_kw: None,
        yesno=lambda *_a, **_kw: False,
        notification=lambda *_a, **_kw: None,
    )
    xbmcgui_mod.Window = lambda *_a, **_kw: types.SimpleNamespace(
        getProperty=lambda *_a: "",
        setProperty=lambda *_a: None,
        clearProperty=lambda *_a: None,
    )
    xbmcgui_mod.getCurrentWindowId = lambda: 10000

    xbmcvfs_mod = types.ModuleType("xbmcvfs")
    xbmcvfs_mod.translatePath = lambda p: str(p)
    xbmcvfs_mod.exists = lambda *_a, **_kw: False
    xbmcvfs_mod.mkdirs = lambda *_a, **_kw: True
    xbmcvfs_mod.listdir = lambda *_a, **_kw: ([], [])

    xbmcaddon_mod = types.ModuleType("xbmcaddon")

    class _FakeAddon:
        def __init__(self, *_a, **_kw):
            self._settings: dict[str, str] = {}

        def getSetting(self, key: str) -> str:
            return self._settings.get(key, "")

        def setSetting(self, key: str, value: str) -> None:
            self._settings[key] = str(value)

        def getAddonInfo(self, key: str) -> str:
            if key == "path":
                return str(ADDON_ROOT)
            if key == "profile":
                return tempfile.gettempdir()
            if key == "version":
                return "12.4.24"
            return "YoEmby"

        def getLocalizedString(self, sid: int) -> str:
            return str(sid)

    xbmcaddon_mod.Addon = _FakeAddon

    xbmcplugin_mod = types.ModuleType("xbmcplugin")

    sys.modules["xbmc"] = xbmc_mod
    sys.modules["xbmcgui"] = xbmcgui_mod
    sys.modules["xbmcvfs"] = xbmcvfs_mod
    sys.modules["xbmcaddon"] = xbmcaddon_mod
    sys.modules["xbmcplugin"] = xbmcplugin_mod
    return saved


def _restore_kodi_stubs(saved: dict[str, types.ModuleType | None]) -> None:
    for name, mod in saved.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


def _make_emby_stream_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE MediaSources (EmbyId INTEGER, MediaSourceId TEXT COLLATE NOCASE, "
        "Path TEXT COLLATE NOCASE, Name TEXT COLLATE NOCASE, Size INTEGER, "
        "IntroStart INTEGER, IntroEnd INTEGER, CreditsStart INTEGER, PRIMARY KEY(EmbyId, MediaSourceId))"
    )
    con.execute(
        "CREATE TABLE VideoStreams (EmbyId INTEGER, StreamIndex INTEGER, Codec TEXT COLLATE NOCASE, "
        "BitRate INTEGER, Width INTEGER, PRIMARY KEY(EmbyId, StreamIndex))"
    )
    con.execute(
        "CREATE TABLE AudioStreams (EmbyId INTEGER, StreamIndex INTEGER, DisplayTitle TEXT COLLATE NOCASE, "
        "Codec TEXT COLLATE NOCASE, BitRate INTEGER, PRIMARY KEY(EmbyId, StreamIndex))"
    )
    con.execute(
        "CREATE TABLE Subtitles (EmbyId INTEGER, StreamIndex INTEGER, Codec TEXT COLLATE NOCASE, "
        "Language TEXT COLLATE NOCASE, DisplayTitle TEXT COLLATE NOCASE, External BOOL, "
        "PRIMARY KEY(EmbyId, StreamIndex))"
    )
    return con


class TestIssue599EmptyStreamsPreservation(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        stream_meta.clear_schema_cache()

    def tearDown(self) -> None:
        config.reset_defaults()
        stream_meta.clear_schema_cache()

    def test_has_kodi_streamdetails_handles_empty_and_external_only_subs(self) -> None:
        empty_ms = {"KodiStreams": {"Video": [], "Audio": [], "Subtitle": []}}
        self.assertFalse(stream_meta.has_kodi_streamdetails(empty_ms, 131))
        self.assertFalse(stream_meta.has_kodi_streamdetails(None, 131))

        # External-only sidecar subtitle does NOT insert streamdetails rows on Kodi 21 (<149)
        ext_sub_only = {
            "KodiStreams": {
                "Video": [],
                "Audio": [],
                "Subtitle": [{"language": "chi", "external": "1"}],
            }
        }
        self.assertFalse(stream_meta.has_kodi_streamdetails(ext_sub_only, 131))
        self.assertTrue(stream_meta.has_kodi_streamdetails(ext_sub_only, 149))

        # Embedded subtitle or any video/audio stream counts as usable
        emb_sub = {
            "KodiStreams": {
                "Video": [],
                "Audio": [],
                "Subtitle": [{"language": "chi", "external": "0"}],
            }
        }
        self.assertTrue(stream_meta.has_kodi_streamdetails(emb_sub, 131))
        self.assertTrue(
            stream_meta.has_kodi_streamdetails(
                {"KodiStreams": {"Video": [{"codec": "hevc"}], "Audio": [], "Subtitle": []}},
                131,
            )
        )

    def test_write_avdvplus_streamdetails_preserves_probed_rows_on_empty_incoming(self) -> None:
        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE streamdetails ("
            "idFile INTEGER, iStreamType INTEGER, strVideoCodec TEXT, fVideoAspect FLOAT, "
            "iVideoWidth INTEGER, iVideoHeight INTEGER, iVideoDuration INTEGER, strStereoMode TEXT, "
            "strVideoLanguage TEXT, strHdrType TEXT, strHdrTypeAlt TEXT, strDvProfile TEXT, "
            "strAudioCodec TEXT, iAudioChannels INTEGER, strAudioLanguage TEXT, strAudioProfile TEXT, "
            "strSubtitleLanguage TEXT)"
        )
        # Seed Kodi playback-probed streamdetails
        con.execute(
            "INSERT INTO streamdetails (idFile, iStreamType, strVideoCodec, iVideoWidth, strHdrType, strDvProfile) "
            "VALUES (42, 0, 'hevc', 3840, 'dolbyvision', '8.1')"
        )
        con.execute(
            "INSERT INTO streamdetails (idFile, iStreamType, strAudioCodec, iAudioChannels, strAudioProfile) "
            "VALUES (42, 1, 'truehd', 8, 'Dolby Atmos')"
        )

        # Empty incoming (and external-only subtitle) must NOT erase existing rows
        self.assertTrue(
            stream_meta.write_avdvplus_streamdetails(
                con.cursor(), 42, [], [], [{"language": "chi", "external": "1"}], 7200, 131
            )
        )
        rows = con.execute(
            "SELECT iStreamType, strVideoCodec, strDvProfile, strAudioProfile FROM streamdetails WHERE idFile = 42 ORDER BY iStreamType"
        ).fetchall()
        self.assertEqual(
            rows,
            [(0, "hevc", "8.1", None), (1, None, None, "Dolby Atmos")],
        )

        # Authoritative non-empty incoming replaces cleanly
        self.assertTrue(
            stream_meta.write_avdvplus_streamdetails(
                con.cursor(),
                42,
                [{"codec": "av1", "width": 3840, "height": 2160, "hdrtype": "hdr10", "ce_dv_profile": ""}],
                [{"codec": "eac3", "channels": 6, "language": "eng", "ce_audio_profile": ""}],
                [],
                7200,
                131,
            )
        )
        rows_after = con.execute(
            "SELECT iStreamType, strVideoCodec, strAudioCodec FROM streamdetails WHERE idFile = 42 ORDER BY iStreamType"
        ).fetchall()
        self.assertEqual(rows_after, [(0, "av1", None), (1, None, "eac3")])
        con.close()

    def test_replace_streamdata_rows_preserves_healed_emby_streams_on_empty_sync(self) -> None:
        con = _make_emby_stream_db()
        cur = con.cursor()
        # Simulate a STRM item previously healed after playback
        cur.execute(
            "INSERT INTO MediaSources VALUES (100, 'ms1', 'http://example.test/old.strm', 'Old', 10, 0, 0, 0)"
        )
        cur.execute("INSERT INTO VideoStreams VALUES (100, 0, 'hevc', 0, 3840)")
        cur.execute("INSERT INTO AudioStreams VALUES (100, 1, 'TrueHD 7.1', 'truehd', 0)")
        cur.execute("INSERT INTO Subtitles VALUES (100, 2, 'sub', 'chi', 'Chinese', 0)")

        # Incremental sync updates MediaSources metadata, but Emby still has empty MediaStreams
        handled = db_opt.replace_streamdata_rows(
            cur,
            100,
            [(100, "ms1", "http://example.test/new.strm", "New", 20, 10, 20, 30)],
            [],
            [],
            [(100, 0, "srt", "chi", "External SRT", 1)],
        )
        self.assertTrue(handled)
        # MediaSources refreshed
        self.assertEqual(
            cur.execute("SELECT Path, Name FROM MediaSources WHERE EmbyId = 100").fetchall(),
            [("http://example.test/new.strm", "New")],
        )
        # Healed VideoStreams, AudioStreams, and embedded Subtitles all survive
        self.assertEqual(
            cur.execute("SELECT Codec, Width FROM VideoStreams WHERE EmbyId = 100").fetchall(),
            [("hevc", 3840)],
        )
        self.assertEqual(
            cur.execute("SELECT Codec FROM AudioStreams WHERE EmbyId = 100").fetchall(),
            [("truehd",)],
        )
        self.assertEqual(
            cur.execute("SELECT StreamIndex, Codec, External FROM Subtitles WHERE EmbyId = 100").fetchall(),
            [(2, "sub", 0)],
        )

        # When Emby later supplies real authoritative streams, replace cleanly
        db_opt.replace_streamdata_rows(
            cur,
            100,
            [(100, "ms1", "http://example.test/new.strm", "New", 20, 10, 20, 30)],
            [(100, 0, "hevc", 25000000, 3840)],
            [(100, 1, "Atmos", "truehd", 5000000)],
            [(100, 3, "pgssub", "chi", "PGS", 0)],
        )
        self.assertEqual(
            cur.execute("SELECT BitRate FROM VideoStreams WHERE EmbyId = 100").fetchall(),
            [(25000000,)],
        )
        self.assertEqual(
            cur.execute("SELECT StreamIndex, Codec FROM Subtitles WHERE EmbyId = 100").fetchall(),
            [(3, "pgssub")],
        )

        # When ce_enabled is disabled, returns False so upstream fallback runs
        config.set_override(ce_enabled=False)
        self.assertFalse(db_opt.replace_streamdata_rows(cur, 100, [], [], [], []))
        con.close()

    def test_replace_streamdata_rows_updates_subtitles_for_unhealed_or_subless_items(self) -> None:
        con = _make_emby_stream_db()
        cur = con.cursor()
        # Unhealed item (no VideoStreams): external subtitles refresh normally
        db_opt.replace_streamdata_rows(
            cur,
            200,
            [(200, "ms2", "http://example.test/a.strm", "A", 0, 0, 0, 0)],
            [],
            [],
            [(200, 0, "srt", "eng", "English", 1)],
        )
        self.assertEqual(
            cur.execute("SELECT Language FROM Subtitles WHERE EmbyId = 200").fetchall(),
            [("eng",)],
        )

        # Healed item with VideoStreams but zero existing Subtitles: external subtitle can be added
        cur.execute("INSERT INTO VideoStreams VALUES (201, 0, 'h264', 0, 1920)")
        db_opt.replace_streamdata_rows(
            cur,
            201,
            [(201, "ms3", "http://example.test/b.strm", "B", 0, 0, 0, 0)],
            [],
            [],
            [(201, 0, "srt", "chi", "Chinese", 1)],
        )
        self.assertEqual(
            cur.execute("SELECT Language, External FROM Subtitles WHERE EmbyId = 201").fetchall(),
            [("chi", 1)],
        )

        # Item with existing AudioStreams + Subtitles (no VideoStreams): empty sync preserves subtitles
        cur.execute("INSERT INTO AudioStreams VALUES (202, 0, 'FLAC', 'flac', 0)")
        cur.execute("INSERT INTO Subtitles VALUES (202, 1, 'sub', 'chi', 'Chinese', 0)")
        db_opt.replace_streamdata_rows(
            cur,
            202,
            [(202, "ms4", "http://example.test/c.strm", "C", 0, 0, 0, 0)],
            [],
            [],
            [],
        )
        self.assertEqual(
            cur.execute("SELECT StreamIndex, Codec FROM Subtitles WHERE EmbyId = 202").fetchall(),
            [(1, "sub")],
        )
        con.close()


class TestSqliteLikeEscapeAndCoveringIndex(unittest.TestCase):
    def test_escape_like_prefix_escapes_backslash_underscore_percent(self) -> None:
        self.assertEqual(
            db_opt.escape_like_prefix(r"\\nas\100%_movies\Action_1"),
            r"\\\\nas\\100\%\_movies\\Action\_1%",
        )

    def test_presentation_prefix_keeps_covering_index_and_matches_wildcards_literally(self) -> None:
        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE Episode (EmbyId INTEGER PRIMARY KEY, EmbyPresentationKey TEXT COLLATE NOCASE)"
        )
        con.execute(
            "CREATE INDEX idx_ce_Episode_PresentationKey ON Episode (EmbyPresentationKey)"
        )
        con.executemany(
            "INSERT INTO Episode VALUES (?, ?)",
            [
                (1, "100_01_01"),
                (2, "100X01_01"),
                (3, "100_02_01"),
                (4, "abc%def_1"),
                (5, "abcZZZdef_1"),
                (6, "ABC_01_02"),
            ],
        )

        # Verify SQLite planner still uses covering index idx_ce_Episode_PresentationKey
        plan_rows = con.execute(
            "EXPLAIN QUERY PLAN SELECT EmbyId FROM Episode "
            "WHERE EmbyPresentationKey LIKE ? AND EmbyPresentationKey LIKE ? ESCAPE '\\'",
            ("100_01%", db_opt.escape_like_prefix("100_01")),
        ).fetchall()
        plan_text = " ".join(str(r) for r in plan_rows)
        self.assertIn("USING COVERING INDEX idx_ce_Episode_PresentationKey", plan_text)

        # Exact prefix match with literal '_' and '%' under NOCASE
        self.assertEqual(
            db_opt.select_episode_ids_by_presentation_prefix(con.cursor(), "100_01"),
            [(1,)],
        )
        self.assertEqual(
            db_opt.select_episode_ids_by_presentation_prefix(con.cursor(), "abc%def"),
            [(4,)],
        )
        self.assertEqual(
            db_opt.select_episode_ids_by_presentation_prefix(con.cursor(), "abc_01"),
            [(6,)],
        )
        self.assertEqual(
            db_opt.select_episode_ids_by_presentation_prefix(con.cursor(), ""),
            [],
        )
        con.close()


class TestUpstreamModuleFixes(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        stream_meta.clear_schema_cache()
        self._saved = _install_kodi_stubs()

    def tearDown(self) -> None:
        for mod_name in (
            "database.emby_db",
            "database.video_db",
            "core.common",
            "emby.api",
            "helper.utils",
        ):
            sys.modules.pop(mod_name, None)
        _restore_kodi_stubs(self._saved)
        config.reset_defaults()
        stream_meta.clear_schema_cache()

    def test_video_db_get_favorite_data_multiversion_and_other_types(self) -> None:
        utils_mod = importlib.import_module("helper.utils")
        utils_mod.DatabaseFiles["video-version"] = 131
        video_db_mod = importlib.import_module("database.video_db")

        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE files (idFile INTEGER PRIMARY KEY, idPath INTEGER, strFilename TEXT)")
        con.execute("CREATE TABLE path (idPath INTEGER PRIMARY KEY, strPath TEXT)")
        con.execute("CREATE TABLE movie (idMovie INTEGER PRIMARY KEY, idFile INTEGER, c00 TEXT, idSet INTEGER)")
        con.execute("CREATE TABLE episode (idEpisode INTEGER PRIMARY KEY, idFile INTEGER, c00 TEXT)")
        con.execute("CREATE TABLE musicvideo (idMVideo INTEGER PRIMARY KEY, idFile INTEGER, c00 TEXT)")
        con.execute("CREATE TABLE videoversion (idFile INTEGER, idMedia INTEGER, media_type TEXT)")
        con.execute("CREATE TABLE art (media_id INTEGER, media_type TEXT, type TEXT, url TEXT)")

        con.execute("INSERT INTO path VALUES (1, 'smb://nas/movies/')")
        con.execute("INSERT INTO files VALUES (100, 1, 'Dune.4K.mkv')")
        con.execute("INSERT INTO files VALUES (101, 1, 'Dune.1080p.mkv')")
        con.execute("INSERT INTO files VALUES (200, 1, 'Show.S01E01.mkv')")
        con.execute("INSERT INTO files VALUES (300, 1, 'Clip.mkv')")
        con.execute("INSERT INTO files VALUES (400, 1, 'Legacy.mkv')")
        con.execute("INSERT INTO movie VALUES (10, 100, 'Dune', 7)")
        con.execute("INSERT INTO movie VALUES (11, 400, 'Legacy Movie', NULL)")
        con.execute("INSERT INTO episode VALUES (20, 200, 'Pilot')")
        con.execute("INSERT INTO musicvideo VALUES (30, 300, 'Song Clip')")
        con.execute("INSERT INTO videoversion VALUES (100, 10, 'movie')")
        con.execute("INSERT INTO videoversion VALUES (101, 10, 'movie')")
        con.execute("INSERT INTO art VALUES (10, 'movie', 'poster', 'http://img/dune.jpg')")
        con.execute("INSERT INTO art VALUES (11, 'movie', 'poster', 'http://img/legacy.jpg')")
        con.execute("INSERT INTO art VALUES (20, 'episode', 'thumb', 'http://img/ep.jpg')")
        con.execute("INSERT INTO art VALUES (30, 'musicvideo', 'poster', 'http://img/mv.jpg')")

        vdb = video_db_mod.VideoDatabase(con.cursor())
        # Both parent and child multiversion resolve to identical parent movie favorite (#596)
        parent_fav = vdb.get_favoriteData(100, 10, "movie")
        child_fav = vdb.get_favoriteData(101, None, "movie")
        self.assertEqual(parent_fav, ("smb://nas/movies/Dune.4K.mkv", "http://img/dune.jpg", "Dune"))
        self.assertEqual(child_fav, parent_fav)

        # Episode and musicvideo must NOT be broken (unlike upstream 12.5.1 regression)
        self.assertEqual(
            vdb.get_favoriteData(200, 20, "episode"),
            ("smb://nas/movies/Show.S01E01.mkv", "http://img/ep.jpg", "Pilot"),
        )
        self.assertEqual(
            vdb.get_favoriteData(300, 30, "musicvideo"),
            ("smb://nas/movies/Clip.mkv", "http://img/mv.jpg", "Song Clip"),
        )
        # Legacy single-version movie without videoversion row still resolves
        self.assertEqual(
            vdb.get_favoriteData(400, 11, "movie"),
            ("smb://nas/movies/Legacy.mkv", "http://img/legacy.jpg", "Legacy Movie"),
        )
        # get_setId preserves boxset id and returns None when unset
        self.assertEqual(vdb.get_setId(10), 7)
        self.assertIsNone(vdb.get_setId(11))
        self.assertIsNone(vdb.get_setId(999))
        con.close()

    def test_video_db_add_streams_fallback_preserves_on_empty(self) -> None:
        config.set_override(ce_avdvplus_badges=False)
        utils_mod = importlib.import_module("helper.utils")
        utils_mod.DatabaseFiles["video-version"] = 131
        video_db_mod = importlib.import_module("database.video_db")

        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute(
            "CREATE TABLE streamdetails ("
            "idFile INTEGER, iStreamType INTEGER, strVideoCodec TEXT, fVideoAspect FLOAT, "
            "iVideoWidth INTEGER, iVideoHeight INTEGER, iVideoDuration INTEGER, strStereoMode TEXT, "
            "strVideoLanguage TEXT, strHdrType TEXT, strAudioCodec TEXT, iAudioChannels INTEGER, "
            "strAudioLanguage TEXT, strSubtitleLanguage TEXT)"
        )
        con.execute(
            "INSERT INTO streamdetails (idFile, iStreamType, strVideoCodec, iVideoWidth) VALUES (9, 0, 'hevc', 3840)"
        )
        vdb = video_db_mod.VideoDatabase(con.cursor())
        vdb.add_streams(9, [], [], [], 3600)
        self.assertEqual(
            con.execute("SELECT strVideoCodec FROM streamdetails WHERE idFile = 9").fetchall(),
            [("hevc",)],
        )
        con.close()

    def test_common_set_path_filename_preserves_duplicate_parent_dir_name(self) -> None:
        utils_mod = importlib.import_module("helper.utils")
        utils_mod.useDirectPaths = True
        common_mod = importlib.import_module("core.common")

        item = {
            "Id": "1",
            "Type": "Movie",
            "Name": "Avatar",
            "Path": "/media/Avatar/Avatar",
            "MediaSources": [{"Path": "/media/Avatar/Avatar"}],
        }
        common_mod.set_path_filename(item, "srv1", None)
        self.assertEqual(item["KodiPath"], "/media/Avatar/")
        self.assertEqual(item["KodiFilename"], "Avatar")

        series_item = {
            "Id": "2",
            "Type": "Series",
            "Name": "Show",
            "Path": "/media/Show/Show",
        }
        common_mod.set_path_filename(series_item, "srv1", None)
        self.assertEqual(series_item["KodiPathParent"], "/media/Show/")
        self.assertEqual(series_item["KodiPath"], "/media/Show/Show/")

    def test_common_delete_content_item_references_honors_delete_streams_flag(self) -> None:
        common_mod = importlib.import_module("core.common")
        video_sql = mock.MagicMock()
        emby_sql = mock.MagicMock()
        emby_sql.get_KodiSpecialTagIds.return_value = ()
        sqls = {"video": video_sql, "emby": emby_sql}

        common_mod.delete_ContentItemReferences(10, 100, "", sqls, "movie", False, False)
        video_sql.delete_streams.assert_not_called()

        common_mod.delete_ContentItemReferences(10, 100, "", sqls, "movie", False, True)
        video_sql.delete_streams.assert_called_once_with(100)

    def test_emby_db_folder_remove_escapes_wildcards_and_guards_empty(self) -> None:
        emby_db_mod = importlib.import_module("database.emby_db")
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        edb = emby_db_mod.EmbyDatabase(con.cursor())
        edb.init_EmbyDB()

        cur = con.cursor()
        cur.execute("INSERT INTO Folder (EmbyId, EmbyFolder, EmbyMetaData) VALUES (1, '/media/100%_test_dir/', '')")
        cur.execute("INSERT INTO Folder (EmbyId, EmbyFolder, EmbyMetaData) VALUES (2, '', '')")
        cur.execute(
            "INSERT INTO Movie (EmbyId, KodiId, KodiFileId, EmbyFavourite, EmbyPresentationKey, EmbyFolder, KodiPathId) "
            "VALUES (10, 100, 1000, 0, 'pk1', '/media/100%_test_dir/a.mkv', 1)"
        )
        cur.execute(
            "INSERT INTO Movie (EmbyId, KodiId, KodiFileId, EmbyFavourite, EmbyPresentationKey, EmbyFolder, KodiPathId) "
            "VALUES (11, 101, 1001, 0, 'pk2', '/media/100ZZZtestXdir/b.mkv', 2)"
        )

        removed = edb.get_remove_generator_items(1, None)
        removed_ids = {item["Id"] for item in removed}
        self.assertEqual(removed_ids, {1, 10})
        self.assertNotIn(11, removed_ids)

        # Empty EmbyFolder must remove only the Folder entry, never unrelated movies
        removed_empty = edb.get_remove_generator_items(2, None)
        self.assertEqual({item["Id"] for item in removed_empty}, {2})

        # End-to-end add_streamdata preserves healed streams when incoming MediaSources is empty
        cur.execute("INSERT INTO VideoStreams VALUES (50, 0, 'hevc', 0, 3840)")
        cur.execute("INSERT INTO AudioStreams VALUES (50, 1, 'Atmos', 'truehd', 0)")
        edb.add_streamdata(
            50,
            [
                {
                    "Id": "ms50",
                    "Path": "http://example.test/50.strm",
                    "Name": "50",
                    "Size": 0,
                    "IntroStartPositionTicks": 0,
                    "IntroEndPositionTicks": 0,
                    "CreditsPositionTicks": 0,
                    "KodiStreams": {"Video": [], "Audio": [], "Subtitle": []},
                }
            ],
        )
        self.assertEqual(
            cur.execute("SELECT Codec, Width FROM VideoStreams WHERE EmbyId = 50").fetchall(),
            [("hevc", 3840)],
        )
        self.assertEqual(
            cur.execute("SELECT Path FROM MediaSources WHERE EmbyId = 50").fetchall(),
            [("http://example.test/50.strm",)],
        )

    def test_open_livestream_sends_device_profile_for_emby_4_11(self) -> None:
        api_mod = importlib.import_module("emby.api")
        fake_http = mock.MagicMock()
        fake_http.request.return_value = (
            200,
            {},
            {"PlaySessionId": "ps1", "MediaSources": [{"Id": "ms1", "LiveStreamId": "ls1", "Container": "ts"}]},
        )
        api = api_mod.API({"UserId": "u1"}, {}, {}, {}, {}, {}, fake_http)
        res = api.open_livestream("chan1")
        self.assertEqual(res, ("ms1", "ls1", "ps1", "ts"))
        _, _, params = fake_http.request.call_args.args[:3]
        self.assertEqual(params.get("DeviceProfile"), {})

    def test_utils_syncdate_lock_protects_set_syncdate(self) -> None:
        utils_mod = importlib.import_module("helper.utils")
        self.assertTrue(hasattr(utils_mod, "SyncDateLock"))
        calls: list[tuple[str, str]] = []
        with mock.patch.object(utils_mod, "set_settings", side_effect=lambda k, v: calls.append((k, v))):
            utils_mod.set_syncdate("2026-12-25T10:15:00Z")
        self.assertEqual([k for k, _ in calls], ["syncdate", "synctime"])
        # Malformed date/time values must return "" rather than raising ValueError
        self.assertEqual(utils_mod.convert_to_gmt("2026-12-25 :00"), "")
        self.assertEqual(utils_mod.convert_to_gmt("2026-99-99 25:99:00"), "")
        self.assertTrue(utils_mod.convert_to_gmt("2026-12-25 10:15:00").endswith("Z"))


class TestAutoUpdateGuardHealthCheck(unittest.TestCase):
    def _create_addons_db(
        self,
        db_path: Path,
        *,
        repo_enabled: int = 1,
        repo_id: str = "repository.emby.kodi",
        addon_origin: str | None = None,
        auto_update_rule: int | None = None,
        link_addon: bool = True,
    ) -> None:
        effective_origin = repo_id if addon_origin is None else addon_origin
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE installed (id INTEGER PRIMARY KEY, addonID TEXT, enabled INTEGER, origin TEXT)")
        con.execute("CREATE TABLE update_rules (id INTEGER PRIMARY KEY, addonID TEXT, updateRule INTEGER)")
        con.execute("CREATE TABLE repo (id INTEGER PRIMARY KEY, addonID TEXT)")
        con.execute("CREATE TABLE addons (id INTEGER PRIMARY KEY, addonID TEXT, version TEXT)")
        con.execute("CREATE TABLE addonlinkrepo (idRepo INTEGER, idAddon INTEGER)")
        con.execute(
            "INSERT INTO installed VALUES (1, ?, ?, ?)",
            (repo_id, repo_enabled, repo_id),
        )
        con.execute(
            "INSERT INTO installed VALUES (2, 'plugin.service.emby-next-gen', 1, ?)",
            (effective_origin,),
        )
        if auto_update_rule is not None:
            con.execute(
                "INSERT INTO update_rules VALUES (1, 'plugin.service.emby-next-gen', ?)",
                (auto_update_rule,),
            )
        if link_addon:
            con.execute("INSERT INTO repo VALUES (1, ?)", (repo_id,))
            con.execute("INSERT INTO addons VALUES (10, 'plugin.service.emby-next-gen', '12.5.3')")
            con.execute("INSERT INTO addonlinkrepo VALUES (1, 10)")
        con.commit()
        con.close()

    def test_detects_risk_and_clears_when_locked_or_repo_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_risky = Path(td) / "Addons33_risky.db"
            self._create_addons_db(db_risky, repo_enabled=1, auto_update_rule=None)
            res = health_storage.inspect_addon_auto_update_risk(db_risky)
            self.assertTrue(res["detected"])
            self.assertTrue(res["risk"])
            self.assertEqual(res["upstream_repos"], ["repository.emby.kodi"])
            self.assertFalse(res["auto_update_disabled"])

            # Locked via update_rules=1 -> safe
            db_locked = Path(td) / "Addons33_locked.db"
            self._create_addons_db(db_locked, repo_enabled=1, auto_update_rule=1)
            res_locked = health_storage.inspect_addon_auto_update_risk(db_locked)
            self.assertTrue(res_locked["detected"])
            self.assertFalse(res_locked["risk"])
            self.assertTrue(res_locked["auto_update_disabled"])

            # Upstream repo disabled -> safe
            db_disabled = Path(td) / "Addons33_disabled.db"
            self._create_addons_db(db_disabled, repo_enabled=0, auto_update_rule=None)
            res_disabled = health_storage.inspect_addon_auto_update_risk(db_disabled)
            self.assertTrue(res_disabled["detected"])
            self.assertFalse(res_disabled["risk"])
            self.assertEqual(res_disabled["upstream_repos"], [])

            # Non-Emby-named third-party repo mirroring plugin.service.emby-next-gen as matching origin -> detected
            db_third_party = Path(td) / "Addons33_3p.db"
            self._create_addons_db(
                db_third_party,
                repo_enabled=1,
                repo_id="repository.custom.mirror",
                auto_update_rule=None,
                link_addon=True,
            )
            res_3p = health_storage.inspect_addon_auto_update_risk(db_third_party)
            self.assertTrue(res_3p["risk"])
            self.assertEqual(res_3p["upstream_repos"], ["repository.custom.mirror"])

            # Fresh ZIP install (empty origin) or mismatched origin -> no false alarm under Kodi origin pinning
            db_zip = Path(td) / "Addons33_zip.db"
            self._create_addons_db(db_zip, repo_enabled=1, addon_origin="", auto_update_rule=None)
            res_zip = health_storage.inspect_addon_auto_update_risk(db_zip)
            self.assertTrue(res_zip["detected"])
            self.assertFalse(res_zip["risk"])
            self.assertEqual(res_zip["upstream_repos"], ["repository.emby.kodi"])

            db_mismatch = Path(td) / "Addons33_mismatch.db"
            self._create_addons_db(
                db_mismatch,
                repo_enabled=1,
                addon_origin="repository.other.custom",
                auto_update_rule=None,
            )
            res_mismatch = health_storage.inspect_addon_auto_update_risk(db_mismatch)
            self.assertTrue(res_mismatch["detected"])
            self.assertFalse(res_mismatch["risk"])

    def test_health_views_surfaces_update_guard_in_zh_and_en(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_risky = Path(td) / "Addons33.db"
            self._create_addons_db(db_risky, repo_enabled=1, auto_update_rule=None)

            for lang, expected_summary, expected_badge in (
                ("zh", "1 项可优化", "防覆盖警告"),
                ("en", "1 optimizable", "Update Risk"),
            ):
                i18n.set_locale_override(lang)
                try:
                    snap = health_collect.collect_health_report(addon_db_path=db_risky)
                    dash = health_views.build_dashboard_data(snap)
                    raw = health_views.format_health_report(snap)
                    self.assertIn(expected_summary, dash["summary"])
                    self.assertEqual(dash["pages"][1]["cards"][3]["badge"], expected_badge)
                    self.assertEqual(dash["pages"][1]["cards"][3]["tone"], "warn")
                    self.assertEqual(dash["pages"][2]["cards"][3]["tone"], "warn")
                    self.assertIn("repository.emby.kodi", raw)
                finally:
                    i18n.reset_state()


if __name__ == "__main__":
    unittest.main()
