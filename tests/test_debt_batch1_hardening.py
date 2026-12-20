"""Regression tests for Tech-Debt Batch 1: P0/P1 runtime, concurrency & rollback hardening."""

from __future__ import annotations

import gc
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ADDON_ROOT = Path(__file__).resolve().parent.parent / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import config, db_opt, lite, maintenance, safety, stream_meta, sync_fast


class TestStreamMetaWeakCache(unittest.TestCase):
    def setUp(self) -> None:
        stream_meta.clear_schema_cache()

    def tearDown(self) -> None:
        stream_meta.clear_schema_cache()

    def test_bounded_conn_schema_cache_hits_and_never_collides_after_close(self) -> None:
        # 1. Plain connection without avdvplus columns caches False on real sqlite3.Connection
        c1 = sqlite3.connect(":memory:")
        c1.execute("CREATE TABLE streamdetails (idFile INTEGER, iStreamType INTEGER, strHdrType TEXT)")
        self.assertFalse(stream_meta.has_avdvplus_streamdetails_columns(c1.cursor()))
        self.assertIn(c1, stream_meta._SCHEMA_CACHE)
        # Second call hits cache even if schema were mutated in-memory
        c1.execute("ALTER TABLE streamdetails ADD COLUMN strHdrTypeAlt TEXT")
        c1.execute("ALTER TABLE streamdetails ADD COLUMN strDvProfile TEXT")
        c1.execute("ALTER TABLE streamdetails ADD COLUMN strAudioProfile TEXT")
        self.assertFalse(stream_meta.has_avdvplus_streamdetails_columns(c1.cursor()))
        c1.close()

        # 2. New connection with avdvplus columns must never inherit stale cached False
        c2 = sqlite3.connect(":memory:")
        c2.execute(
            "CREATE TABLE streamdetails ("
            "idFile INTEGER, iStreamType INTEGER, strHdrType TEXT, "
            "strHdrTypeAlt TEXT, strDvProfile TEXT, strAudioProfile TEXT)"
        )
        self.assertTrue(stream_meta.has_avdvplus_streamdetails_columns(c2.cursor()))
        self.assertIn(c2, stream_meta._SCHEMA_CACHE)
        c2.close()

        # 3. Cache size stays strictly bounded at _SCHEMA_CACHE_MAX
        for _ in range(stream_meta._SCHEMA_CACHE_MAX + 5):
            cx = sqlite3.connect(":memory:")
            cx.execute("CREATE TABLE streamdetails (idFile INTEGER)")
            stream_meta.has_avdvplus_streamdetails_columns(cx.cursor())
            cx.close()
        self.assertLessEqual(len(stream_meta._SCHEMA_CACHE), stream_meta._SCHEMA_CACHE_MAX)

    def test_non_weakrefable_cursor_falls_back_cleanly(self) -> None:
        class _SlotsCursor:
            __slots__ = ("_cols",)

            def __init__(self, cols: list[tuple[int, str]]) -> None:
                self._cols = cols

            def execute(self, _sql: str):
                return self

            def fetchall(self):
                return self._cols

        cur = _SlotsCursor([(0, "strHdrTypeAlt"), (1, "strDvProfile"), (2, "strAudioProfile")])
        self.assertTrue(stream_meta.has_avdvplus_streamdetails_columns(cur))


class TestDbOptPartialIndexRepair(unittest.TestCase):
    def tearDown(self) -> None:
        config.reset_defaults()

    def test_repairs_missing_indexes_even_when_sentinel_exists(self) -> None:
        conn = sqlite3.connect(":memory:")
        cur = conn.cursor()
        cur.execute("CREATE TABLE Movie (EmbyId INTEGER PRIMARY KEY, EmbyPresentationKey TEXT)")
        cur.execute("CREATE TABLE Episode (EmbyId INTEGER PRIMARY KEY, KodiParentId INTEGER, EmbyPresentationKey TEXT)")
        cur.execute("CREATE TABLE Series (EmbyId INTEGER PRIMARY KEY, EmbyPresentationKey TEXT)")
        cur.execute("CREATE TABLE Season (EmbyId INTEGER PRIMARY KEY, KodiParentId INTEGER, EmbyPresentationKey TEXT)")
        cur.execute("CREATE TABLE Video (EmbyId INTEGER PRIMARY KEY, KodiId INTEGER)")
        cur.execute("CREATE TABLE UpdateItems (EmbyId INTEGER, EmbyLibraryId TEXT)")

        # Create ONLY the legacy sentinel index; the other 7 are missing
        cur.execute("CREATE INDEX idx_ce_Episode_PresentationKey ON Episode (EmbyPresentationKey)")

        created = db_opt.ensure_emby_indexes(cur, commit_transaction=False)
        self.assertEqual(created, len(db_opt.EMBY_ADDITIVE_INDEXES) - 1)
        self.assertEqual(db_opt.ensure_emby_indexes(cur, commit_transaction=False), 0)
        conn.close()


class TestSafetyBackoffAndLiteCache(unittest.TestCase):
    def tearDown(self) -> None:
        lite.clear_black_cache()

    def test_error_backoff_grows_caps_and_resets(self) -> None:
        now = [100.0]
        bo = safety.ErrorBackoff(initial_sec=0.05, max_sec=0.2, reset_after_sec=10.0, clock_fn=lambda: now[0])
        self.assertAlmostEqual(bo.next_delay(), 0.05)
        self.assertAlmostEqual(bo.next_delay(), 0.10)
        self.assertAlmostEqual(bo.next_delay(), 0.20)
        self.assertAlmostEqual(bo.next_delay(), 0.20)

        # After quiet period >= reset_after_sec, delay resets back to initial
        now[0] += 15.0
        self.assertAlmostEqual(bo.next_delay(), 0.05)

    def test_black_media_empty_read_is_not_cached_forever(self) -> None:
        lite.clear_black_cache()
        calls = [0]

        def flaky_reader(_path: str) -> bytes:
            calls[0] += 1
            return b"" if calls[0] == 1 else b"FAKE_MP4_DATA"

        resp1 = lite.get_black_media_response("/a/movie.mp4", flaky_reader)
        self.assertIn(b"Content-Length: 0", resp1)
        self.assertEqual(lite.get_black_cache_keys(), ())

        resp2 = lite.get_black_media_response("/a/movie.mp4", flaky_reader)
        self.assertTrue(resp2.endswith(b"FAKE_MP4_DATA"))
        self.assertEqual(lite.get_black_cache_keys(), ("black.mp4",))
        # Cached on third call
        lite.get_black_media_response("/a/movie.mp4", flaky_reader)
        self.assertEqual(calls[0], 2)


class TestSyncFastHardening(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def tearDown(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def test_tombstones_bounded_after_load_and_purge_deletes_disk_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "ce_fingerprints.json.gz"
            sync_fast.configure_fingerprint_store(store)
            sync_fast.commit_fingerprint("srv1", "101", "dig1", staged=False)
            self.assertTrue(sync_fast.save_fingerprints(store))
            self.assertTrue(store.is_file())

            # Fresh session loads disk store and drains pre-load tombstones/clears
            sync_fast.reset_state()
            sync_fast.configure_fingerprint_store(store)
            sync_fast.invalidate_item_fingerprint("srv1", "999")
            self.assertIn(("srv1", "999"), sync_fast._FP_TOMBSTONES)
            self.assertEqual(sync_fast.load_fingerprints(store), 1)
            self.assertEqual(len(sync_fast._FP_TOMBSTONES), 0)
            self.assertEqual(len(sync_fast._FP_CLEARED_SERVERS), 0)

            # Post-load invalidations must NOT grow _FP_TOMBSTONES unboundedly
            for i in range(50):
                sync_fast.invalidate_item_fingerprint("srv1", str(i))
            self.assertEqual(len(sync_fast._FP_TOMBSTONES), 0)

            # Purge clears memory and removes persisted file
            self.assertTrue(sync_fast.purge_persisted_fingerprints(store))
            self.assertFalse(store.exists())
            self.assertEqual(len(sync_fast._FINGERPRINTS), 0)

    def test_discard_staged_prevents_publishing_rolled_back_item(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "ce_fingerprints.json.gz"
            sync_fast.configure_fingerprint_store(store)
            sync_fast.commit_fingerprint("srv1", "200", "dig_bad", staged=True)
            removed = sync_fast.discard_staged_fingerprints("srv1")
            self.assertEqual(removed, 1)
            self.assertFalse(sync_fast.save_fingerprints(store, publish_staged=True, server_id="srv1"))
            self.assertNotIn(("srv1", "200"), sync_fast._FINGERPRINTS)

    def test_check_fingerprint_does_not_hold_fp_lock_during_db_lookup(self) -> None:
        lock_was_free = []

        class _ProbeSQL:
            def get_item_by_id(self, _iid, _itype):
                acquired = sync_fast._FP_LOCK.acquire(blocking=False)
                if acquired:
                    sync_fast._FP_LOCK.release()
                lock_was_free.append(acquired)
                return ("1",)

        item = {"Id": "1", "Type": "Movie", "Name": "Matrix"}
        _, digest = sync_fast.check_or_prepare_fingerprint("srv1", item, True, None)
        sync_fast.commit_fingerprint("srv1", "1", digest)

        skip, _ = sync_fast.check_or_prepare_fingerprint("srv1", item, True, {"emby": _ProbeSQL()})
        self.assertTrue(skip)
        self.assertEqual(lock_was_free, [True])

    def test_coalescer_allows_recreate_update_after_earlier_remove_in_window(self) -> None:
        config.set_override(ce_sync_debounce=True, ce_sync_debounce_sec=0.08)
        emitted: list[tuple] = []
        coalescer = sync_fast.LibraryChangedCoalescer(emitted.append)

        # First event removes item 7; second event recreates/updates item 7 in same window
        coalescer.submit(["7"], [])
        coalescer.submit([], [("7", "unknown", "unknown")])
        time.sleep(0.2)

        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0][0], ("remove", ["7"]))
        self.assertEqual(emitted[0][1], ("update", [("7", "unknown", "unknown")]))


class TestMaintenanceHardening(unittest.TestCase):
    def test_wal_change_stamp_detects_wal_sidecar_growth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tex_db = root / "Textures13.db"
            tex_db.write_bytes(b"main-db")
            stamp1 = maintenance._db_change_stamp(tex_db)

            wal = root / "Textures13.db-wal"
            wal.write_bytes(b"new-wal-frame")
            stamp2 = maintenance._db_change_stamp(tex_db)
            self.assertNotEqual(stamp1, stamp2)

    def test_corrupt_dbs_do_not_crash_health_report_and_nfs_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_vid = root / "MyVideos131.db"
            bad_vid.write_bytes(b"not-a-sqlite-file")

            emby_db = root / "emby_test.db"
            con = sqlite3.connect(emby_db)
            con.execute("CREATE TABLE MediaSources (EmbyId INTEGER, MediaSourceId TEXT, Path TEXT)")
            con.execute("CREATE TABLE VideoStreams (EmbyId INTEGER, StreamIndex INTEGER)")
            con.execute("CREATE TABLE Movie (EmbyId INTEGER, KodiFileId INTEGER)")
            con.execute("CREATE TABLE Episode (EmbyId INTEGER, KodiFileId INTEGER)")
            con.execute("CREATE TABLE Video (EmbyId INTEGER, KodiFileId INTEGER)")
            con.executemany(
                "INSERT INTO MediaSources VALUES (?, ?, ?)",
                [
                    (1, "m1", "smb://nas/a.mkv"),
                    (2, "m2", "nfs://nas/b.mkv"),
                    (3, "m3", "/var/media/c.mkv"),
                    (4, "m4", "http://cdn.example/d.mkv"),
                ],
            )
            con.commit()
            con.close()

            report = maintenance.collect_health_report(emby_db_path=emby_db, video_db_path=bad_vid)
            self.assertEqual(report["emby_db"]["mediasources_smb"], 3)
            self.assertEqual(report["emby_db"]["mediasources_http"], 1)
            self.assertEqual(report["video_db"], {})

    def test_safe_clear_rollback_reports_failure_when_files_remain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rb = Path(tmp) / "rollback"
            rb.mkdir()
            (rb / "old.bin").write_bytes(b"x" * 1024)
            with mock.patch("ce_opt.health_storage.shutil.rmtree", return_value=None):
                ok, freed = maintenance.safe_clear_rollback(rb)
            self.assertFalse(ok)
            self.assertEqual(freed, 0)

    def test_httpcache_and_webservice_runtime_guards_present(self) -> None:
        hc = (ADDON_ROOT / "emby/httpcache.py").read_text(encoding="utf-8")
        self.assertIn("SettingsChangedCondition.wait()", hc)
        ws = (ADDON_ROOT / "hooks/webservice.py").read_text(encoding="utf-8")
        self.assertIn("_StartStopLock", ws)
        self.assertIn("ce_safety.ErrorBackoff()", ws)
        pl = (ADDON_ROOT / "helper/player.py").read_text(encoding="utf-8")
        self.assertIn("ce_safety.ErrorBackoff()", pl)
        lib = (ADDON_ROOT / "database/library.py").read_text(encoding="utf-8")
        self.assertIn("discard_staged_fingerprints", lib)
        pm = (ADDON_ROOT / "helper/pluginmenu.py").read_text(encoding="utf-8")
        self.assertIn("purge_persisted_fingerprints", pm)


if __name__ == "__main__":
    unittest.main()
