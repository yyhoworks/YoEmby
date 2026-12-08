"""Unit tests for Batch 11: persistent sync fingerprints and safe orphan thumbnail cleanup."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ADDON_ROOT = Path(__file__).resolve().parent.parent / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import config, maintenance, sync_fast


class _FakeEmbySQL:
    def __init__(self, existing: set[tuple[str, str]]):
        self.existing = existing

    def get_item_by_id(self, item_id, item_type):
        return (item_id,) if (str(item_id), str(item_type)) in self.existing else None


class TestFingerprintPersistence(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def tearDown(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()

    def _sample_movie(self, name: str = "Dune") -> dict:
        return {
            "Id": "1001",
            "Type": "Movie",
            "LibraryId": "lib1",
            "Name": name,
            "MediaSources": [
                {
                    "Id": "ms1",
                    "Path": "smb://nas/movies/dune.mkv",
                    "MediaStreams": [{"Type": "Video", "Index": 0, "Codec": "hevc", "Width": 3840}],
                }
            ],
            "UserData": {"Played": False, "PlayCount": 0, "PlaybackPositionTicks": 0, "IsFavorite": False},
        }

    def test_persist_and_reload_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "ce_fingerprints.json.gz"
            sync_fast.configure_fingerprint_store(store)
            sqls = {"emby": _FakeEmbySQL({("1001", "Movie")})}

            # First write + save
            skip, digest = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            self.assertFalse(skip)
            sync_fast.commit_fingerprint("srv1", "1001", digest)
            self.assertTrue(sync_fast.save_fingerprints())
            self.assertTrue(store.is_file())
            # Not dirty anymore -> no redundant disk write
            self.assertFalse(sync_fast.save_fingerprints())

            # Simulate Kodi restart (clear RAM state, point to same store file)
            sync_fast.reset_state()
            sync_fast.configure_fingerprint_store(store)

            # Lazy load hits cached fingerprint and skips rewrite
            skip2, _ = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            self.assertTrue(skip2)
            self.assertEqual(sync_fast.get_stats()["fingerprint_loaded"], 1)
            self.assertEqual(sync_fast.get_stats()["fingerprint_skipped"], 1)

            # Toggling avdvplus badges changes fingerprint so item is not wrongly skipped
            config.set_override(ce_avdvplus_badges=False)
            skip3, _ = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            self.assertFalse(skip3)

    def test_corrupt_store_and_disabled_flag_fail_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "ce_fingerprints.json.gz"
            store.write_bytes(b"not-valid-gzip")
            sync_fast.configure_fingerprint_store(store)
            self.assertEqual(sync_fast.load_fingerprints(), 0)

            config.set_override(ce_sync_fingerprint=False)
            self.assertFalse(sync_fast.save_fingerprints(force=True))


class TestOrphanThumbnailCleanup(unittest.TestCase):
    def _create_textures_db(self, db_path: Path, cached_urls: list[str]) -> None:
        con = sqlite3.connect(str(db_path))
        try:
            con.execute("CREATE TABLE texture (id INTEGER PRIMARY KEY, url TEXT, cachedurl TEXT)")
            for idx, cu in enumerate(cached_urls, start=1):
                con.execute("INSERT INTO texture (id, url, cachedurl) VALUES (?, ?, ?)", (idx, f"img://{idx}", cu))
            con.commit()
        finally:
            con.close()

    def _touch_age(self, path: Path, data: bytes, age_sec: float) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        ts = time.time() - age_sec
        os.utime(path, (ts, ts))

    def test_only_old_unreferenced_hex_files_are_flagged_and_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tex_db = root / "Textures13.db"
            thumbs = root / "Thumbnails"
            self._create_textures_db(tex_db, ["a/kept_poster.jpg", "0/Kept_Upper.PNG"])

            kept = thumbs / "a" / "kept_poster.jpg"
            kept_upper = thumbs / "0" / "kept_upper.png"
            orphan_old = thumbs / "b" / "dead_old.jpg"
            orphan_recent = thumbs / "c" / "fresh_pending.jpg"
            video_dir_file = thumbs / "Video" / "frame001.jpg"
            custom_dir_file = thumbs / "custom" / "ignore.jpg"

            self._touch_age(kept, b"A" * 1000, age_sec=7200)
            self._touch_age(kept_upper, b"B" * 1000, age_sec=7200)
            self._touch_age(orphan_old, b"C" * 4096, age_sec=7200)
            self._touch_age(orphan_recent, b"D" * 2048, age_sec=60)  # < 1 hour grace period
            self._touch_age(video_dir_file, b"E" * 3000, age_sec=7200)
            self._touch_age(custom_dir_file, b"F" * 3000, age_sec=7200)

            scan_ok, orphans, orphan_bytes = maintenance.find_orphan_thumbnails(tex_db, thumbs)
            self.assertTrue(scan_ok)
            self.assertEqual([p.name for p in orphans], ["dead_old.jpg"])
            self.assertEqual(orphan_bytes, 4096)

            ok, deleted, freed = maintenance.safe_clear_orphan_thumbnails(tex_db, thumbs)
            self.assertTrue(ok)
            self.assertEqual(deleted, 1)
            self.assertEqual(freed, 4096)
            self.assertFalse(orphan_old.exists())
            self.assertTrue(kept.exists())
            self.assertTrue(kept_upper.exists())
            self.assertTrue(orphan_recent.exists())
            self.assertTrue(video_dir_file.exists())
            self.assertTrue(custom_dir_file.exists())

    def test_empty_or_missing_textures_db_refuses_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tex_db = root / "Textures13.db"
            thumbs = root / "Thumbnails"
            self._create_textures_db(tex_db, [])
            orphan = thumbs / "a" / "anything.jpg"
            self._touch_age(orphan, b"X" * 512, age_sec=7200)

            scan_ok, orphans, orphan_bytes = maintenance.find_orphan_thumbnails(tex_db, thumbs)
            self.assertFalse(scan_ok)
            self.assertEqual(orphans, [])
            self.assertEqual(orphan_bytes, 0)

            ok, deleted, freed = maintenance.safe_clear_orphan_thumbnails(tex_db, thumbs)
            self.assertFalse(ok)
            self.assertEqual(deleted, 0)
            self.assertEqual(freed, 0)
            self.assertTrue(orphan.exists())

    def test_dashboard_surfaces_orphan_thumbnail_action(self) -> None:
        report = {
            "config": {"ce_enabled": True, "ce_multiversion_policy": "prefer_local"},
            "runtime_stats": {"fingerprint_loaded": 500, "fingerprint_skipped": 42},
            "storage": {
                "video_db_bytes": 100 * 1024 * 1024,
                "emby_db_bytes": 25 * 1024 * 1024,
                "textures_db_bytes": 5 * 1024 * 1024,
                "thumbnails_bytes": 800 * 1024 * 1024,
                "thumbnails_files": 5000,
                "orphan_thumbs_scan_ok": True,
                "orphan_thumbs_files": 120,
                "orphan_thumbs_bytes": 64 * 1024 * 1024,
                "temp_bytes": 10 * 1024 * 1024,
                "temp_files": 50,
                "rollback_bytes": 0,
                "rollback_files": 0,
            },
            "emby_db": {"ce_indexes_present": 8, "ce_indexes_expected": 8, "items_healable_local": 0},
            "video_db": {},
        }
        data = maintenance.build_dashboard_data(report)
        thumb_card = data["pages"][0]["cards"][0]
        self.assertEqual(thumb_card["action_id"], "clean_orphan_thumbs")
        self.assertEqual(thumb_card["tone"], "warn")
        # With rollback already empty, maintenance slot 2 promotes orphan thumbnail cleanup
        maint_card_2 = data["pages"][2]["cards"][1]
        self.assertEqual(maint_card_2["action_id"], "clean_orphan_thumbs")
        self.assertIn("1 项可优化", data["summary"])

        text = maintenance.format_health_report(report)
        self.assertIn("孤儿图 120 个", text)
        self.assertIn("跨重启加载 500 条", text)


if __name__ == "__main__":
    unittest.main()
