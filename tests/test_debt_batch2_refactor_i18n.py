"""Unit tests for Tech-Debt Batch 2 & 3: modularization, i18n, multi-server health, packaging & guardrails."""

from __future__ import annotations

import os
import re
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
ADDON_ROOT = REPO_ROOT / "plugin.service.emby-next-gen"
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for p in (str(ADDON_ROOT), str(SCRIPTS_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from ce_opt import (
    config,
    db_opt,
    health_collect,
    health_storage,
    health_views,
    i18n,
    lite,
    maintenance,
    play_bridge,
    stream_heal,
    sync_debounce,
    sync_fast,
    sync_fingerprints,
)
import package_release
import verify_guardrails

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class TestModularRefactorAndDeduplication(unittest.TestCase):
    def tearDown(self) -> None:
        config.reset_defaults()
        i18n.reset_state()

    def test_facades_export_split_modules_and_dead_functions_removed(self) -> None:
        self.assertIs(maintenance.collect_health_report, health_collect.collect_health_report)
        self.assertIs(maintenance.build_dashboard_data, health_views.build_dashboard_data)
        self.assertIs(maintenance.find_orphan_thumbnails, health_storage.find_orphan_thumbnails)
        self.assertFalse(hasattr(maintenance, "build_menu_entries"))

        self.assertIs(sync_fast.check_or_prepare_fingerprint, sync_fingerprints.check_or_prepare_fingerprint)
        self.assertIs(sync_fast.WidgetRefreshDebouncer, sync_debounce.WidgetRefreshDebouncer)
        self.assertFalse(hasattr(sync_fast, "should_skip_unchanged"))
        self.assertFalse(hasattr(sync_fast, "record_item_fingerprint"))

        # LazySkipDialogProxy moved to lite.py and re-exported by play_bridge for compatibility
        self.assertIs(play_bridge.LazySkipDialogProxy, lite.LazySkipDialogProxy)

    def test_orphan_cleanup_reads_textures_db_only_once_when_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tex_db = root / "Textures13.db"
            thumbs = root / "Thumbnails"
            (thumbs / "a").mkdir(parents=True)
            con = sqlite3.connect(tex_db)
            con.execute("CREATE TABLE texture (id INTEGER PRIMARY KEY, cachedurl TEXT)")
            con.execute("INSERT INTO texture VALUES (1, 'a/keep.jpg')")
            con.commit()
            con.close()

            keep = thumbs / "a" / "keep.jpg"
            orphan = thumbs / "a" / "orphan.jpg"
            keep.write_bytes(b"keep")
            orphan.write_bytes(b"orphan-bytes")
            old_ts = 1000000.0
            os.utime(orphan, (old_ts, old_ts))

            orig_load = health_storage._load_referenced_textures
            with mock.patch("ce_opt.health_storage._load_referenced_textures", wraps=orig_load) as spy:
                ok, deleted, freed = health_storage.safe_clear_orphan_thumbnails(tex_db, thumbs, min_age_sec=60.0)
            self.assertTrue(ok)
            self.assertEqual(deleted, 1)
            self.assertEqual(freed, len(b"orphan-bytes"))
            self.assertEqual(spy.call_count, 1)
            self.assertTrue(keep.exists())
            self.assertFalse(orphan.exists())

    def test_stream_heal_rw_recheck_skips_if_concurrent_writer_populated_streams(self) -> None:
        emby_con = sqlite3.connect(":memory:")
        emby_con.execute("CREATE TABLE Movie (EmbyId INTEGER PRIMARY KEY, KodiFileId INTEGER)")
        emby_con.execute("CREATE TABLE VideoStreams (EmbyId INTEGER, StreamIndex INTEGER, Codec TEXT, BitRate INTEGER, Width INTEGER, PRIMARY KEY(EmbyId, StreamIndex))")
        emby_con.execute("CREATE TABLE AudioStreams (EmbyId INTEGER, StreamIndex INTEGER, DisplayTitle TEXT, Codec TEXT, BitRate INTEGER, PRIMARY KEY(EmbyId, StreamIndex))")
        emby_con.execute("CREATE TABLE Subtitles (EmbyId INTEGER, StreamIndex INTEGER, Codec TEXT, Language TEXT, DisplayTitle TEXT, External INTEGER, PRIMARY KEY(EmbyId, StreamIndex))")
        emby_con.execute("INSERT INTO Movie VALUES (42, 7)")

        vid_con = sqlite3.connect(":memory:")
        vid_con.execute(
            "CREATE TABLE streamdetails (idFile INTEGER, iStreamType INTEGER, strVideoCodec TEXT, "
            "iVideoWidth INTEGER, strAudioCodec TEXT, iAudioChannels INTEGER, strAudioLanguage TEXT, strSubtitleLanguage TEXT)"
        )
        vid_con.execute("INSERT INTO streamdetails VALUES (7, 0, 'hevc', 3840, NULL, NULL, NULL, NULL)")

        class _RacingDbio:
            def DBOpenRO(self, dbid, _tag):
                return types.SimpleNamespace(cursor=vid_con.cursor() if dbid == "video" else emby_con.cursor())

            def DBCloseRO(self, _dbid, _tag):
                pass

            def DBOpenRW(self, _dbid, _tag, sqls):
                # Simulate another sync thread inserting VideoStreams between RO check and RW lock
                emby_con.execute("INSERT INTO VideoStreams VALUES (42, 0, 'h264', 0, 1920)")
                sqls["emby"] = types.SimpleNamespace(cursor=emby_con.cursor())

            def DBCloseRW(self, _dbid, _tag, _sqls):
                pass

        self.assertFalse(stream_heal.heal_after_playback("srv1", 42, "movie", _RacingDbio()))
        # Original concurrent row preserved (not overwritten with hevc/3840)
        row = emby_con.execute("SELECT Codec, Width FROM VideoStreams WHERE EmbyId=42").fetchone()
        self.assertEqual(row, ("h264", 1920))
        emby_con.close()
        vid_con.close()


class TestBilingualI18nAndMultiServerHealth(unittest.TestCase):
    def tearDown(self) -> None:
        i18n.reset_state()
        config.reset_defaults()

    def _create_emby_db(self, path: Path, sources: list[tuple[int, str, str]], create_indexes: bool) -> None:
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE MediaSources (EmbyId INTEGER, MediaSourceId TEXT, Path TEXT)")
        con.execute("CREATE TABLE VideoStreams (EmbyId INTEGER, StreamIndex INTEGER)")
        con.execute("CREATE TABLE Movie (EmbyId INTEGER PRIMARY KEY, KodiFileId INTEGER, EmbyPresentationKey TEXT)")
        con.execute("CREATE TABLE Episode (EmbyId INTEGER PRIMARY KEY, KodiFileId INTEGER, KodiParentId INTEGER, EmbyPresentationKey TEXT)")
        con.execute("CREATE TABLE Series (EmbyId INTEGER PRIMARY KEY, EmbyPresentationKey TEXT)")
        con.execute("CREATE TABLE Season (EmbyId INTEGER PRIMARY KEY, KodiParentId INTEGER, EmbyPresentationKey TEXT)")
        con.execute("CREATE TABLE Video (EmbyId INTEGER PRIMARY KEY, KodiId INTEGER, KodiFileId INTEGER)")
        con.execute("CREATE TABLE UpdateItems (EmbyId INTEGER, EmbyLibraryId TEXT)")
        con.executemany("INSERT INTO MediaSources VALUES (?, ?, ?)", sources)
        if create_indexes:
            db_opt.ensure_emby_indexes(con.cursor(), commit_transaction=False)
        con.commit()
        con.close()

    def test_multi_server_health_collection_aggregates_all_servers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db1 = root / "emby_s1.db"
            db2 = root / "emby_s2.db"
            self._create_emby_db(db1, [(1, "m1", "smb://nas/a.mkv")], create_indexes=True)
            self._create_emby_db(db2, [(2, "m2", "http://cdn.example/b.strm")], create_indexes=False)

            report = maintenance.collect_health_report(emby_db_paths=[db1, db2])
            edb = report["emby_db"]
            self.assertEqual(edb["servers_count"], 2)
            self.assertEqual(edb["ce_indexes_present"], len(db_opt.EMBY_ADDITIVE_INDEXES))
            self.assertEqual(edb["ce_indexes_expected"], 2 * len(db_opt.EMBY_ADDITIVE_INDEXES))
            self.assertFalse(edb["ce_indexes_all_complete"])
            self.assertEqual(edb["mediasources_total"], 2)
            self.assertEqual(edb["mediasources_smb"], 1)
            self.assertEqual(edb["mediasources_http"], 1)

    def test_extra_prefixed_index_on_one_server_cannot_mask_missing_index_on_another(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db1 = root / "emby_s1.db"
            db2 = root / "emby_s2.db"
            self._create_emby_db(db1, [(1, "m1", "smb://nas/a.mkv")], create_indexes=True)
            self._create_emby_db(db2, [(2, "m2", "smb://nas/b.mkv")], create_indexes=True)

            # Add an extra unrelated idx_ce_* index on server 1, drop one expected index on server 2
            c1 = sqlite3.connect(db1)
            c1.execute("CREATE INDEX idx_ce_legacy_extra ON Movie (KodiFileId)")
            c1.commit()
            c1.close()
            c2 = sqlite3.connect(db2)
            c2.execute("DROP INDEX idx_ce_Video_KodiId")
            c2.commit()
            c2.close()

            report = maintenance.collect_health_report(emby_db_paths=[db1, db2])
            edb = report["emby_db"]
            expected_total = 2 * len(db_opt.EMBY_ADDITIVE_INDEXES)
            self.assertEqual(edb["ce_indexes_present"], expected_total - 1)
            self.assertEqual(edb["ce_indexes_expected"], expected_total)
            self.assertFalse(edb["ce_indexes_all_complete"])

            data = maintenance.build_dashboard_data(report)
            idx_card = data["pages"][1]["cards"][0]
            self.assertEqual(idx_card["tone"], "warn")

    def test_english_locale_has_zero_chinese_in_dashboard_report_and_tuning(self) -> None:
        i18n.set_locale_override("en")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adv = root / "advancedsettings.xml"
            gui = root / "guisettings.xml"
            adv.write_text("<advancedsettings><network><curlclienttimeout>5</curlclienttimeout></network><cache/></advancedsettings>", encoding="utf-8")
            gui.write_text("<settings><setting id='filecache.buffermode'>4</setting><setting id='filecache.memorysize'>64</setting></settings>", encoding="utf-8")
            report = maintenance.collect_health_report(advancedsettings_path=adv, guisettings_path=gui)
            report["emby_db"] = {
                "servers_count": 2,
                "ce_indexes_present": 8,
                "ce_indexes_expected": 16,
                "mediasources_total": 100,
                "mediasources_http": 70,
                "mediasources_smb": 30,
                "items_missing_videostreams": 5,
                "items_healable_local": 2,
            }
            report["storage"]["rollback_bytes"] = 10 * 1024 * 1024
            report["storage"]["rollback_files"] = 3

            txt = maintenance.format_health_report(report)
            self.assertIsNone(_CJK_RE.search(txt), f"Unexpected CJK in English report:\n{txt}")

            data = maintenance.build_dashboard_data(report)
            self.assertIsNone(_CJK_RE.search(data["title"]))
            self.assertIsNone(_CJK_RE.search(data["summary"]))
            for page in data["pages"]:
                self.assertIsNone(_CJK_RE.search(page["title"]))
                for card in page["cards"]:
                    for field in ("title", "value", "detail", "badge", "action_label"):
                        val = str(card.get(field, ""))
                        self.assertIsNone(_CJK_RE.search(val), f"Unexpected CJK in EN card {field}: {val}")


class TestGuardrailsAndPackager(unittest.TestCase):
    def test_schema_contract_includes_all_11_yoplayer_tables(self) -> None:
        self.assertEqual(len(verify_guardrails.REQUIRED_EMBY_SCHEMA), 11)
        self.assertIn("VideoStreams", verify_guardrails.REQUIRED_EMBY_SCHEMA)

    def test_packager_builds_clean_verified_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_zip = Path(tmp) / "test-addon.zip"
            count, sha = package_release.build_addon_zip(ADDON_ROOT, out_zip, compresslevel=1)
            self.assertGreater(count, 200)
            self.assertEqual(len(sha), 64)

            errors: list[str] = []
            verify_guardrails.check_retired_runtime(REPO_ROOT, ADDON_ROOT, out_zip, errors)
            self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
