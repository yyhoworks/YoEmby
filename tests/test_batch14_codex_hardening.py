"""Regression tests covering all Codex P1/P2 review findings."""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ADDON_ROOT = Path(__file__).resolve().parent.parent / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import config, maintenance, stream_meta, strm, sync_fast, yoemby_health_dashboard


class _FakeEmbySQL:
    def __init__(self, existing: set[tuple[str, str]]):
        self.existing = existing

    def get_item_by_id(self, item_id, item_type):
        return (item_id,) if (str(item_id), str(item_type)) in self.existing else None


class TestCodexHardening(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()
        stream_meta.clear_schema_cache()

    def tearDown(self) -> None:
        config.reset_defaults()
        sync_fast.reset_state()
        stream_meta.clear_schema_cache()

    def _sample_movie(self, item_id: str = "1001", name: str = "Dune") -> dict:
        return {
            "Id": item_id,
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

    # P1-1: Shutdown flush must NEVER persist staged uncommitted fingerprints
    def test_p1_shutdown_does_not_persist_uncommitted_staged_fingerprints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "fp.json.gz"
            sync_fast.configure_fingerprint_store(store)
            sqls = {"emby": _FakeEmbySQL({("1001", "Movie")})}

            _, digest = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            sync_fast.commit_fingerprint("srv1", "1001", digest, staged=True)

            # Abrupt shutdown calls save_fingerprints(publish_staged=False) before DB commit
            sync_fast.save_fingerprints(force=True, publish_staged=False)

            # Simulate restart: DB rolled back, reload store -> item MUST NOT be skipped
            sync_fast.reset_state()
            sync_fast.configure_fingerprint_store(store)
            skip_after_restart, _ = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            self.assertFalse(skip_after_restart)

            # Normal DB commit calls save_fingerprints(publish_staged=True) -> now persisted
            _, digest2 = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            sync_fast.commit_fingerprint("srv1", "1001", digest2, staged=True)
            self.assertTrue(sync_fast.save_fingerprints(publish_staged=True, server_id="srv1"))

            sync_fast.reset_state()
            sync_fast.configure_fingerprint_store(store)
            skip_committed, _ = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            self.assertTrue(skip_committed)

    # P2-4 & P2-5: Invalidation before lazy load does not resurrect; multiversion policy changes digest
    def test_p2_invalidation_before_load_and_policy_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "fp.json.gz"
            sync_fast.configure_fingerprint_store(store)
            sqls = {"emby": _FakeEmbySQL({("1001", "Movie")})}

            _, digest = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            sync_fast.commit_fingerprint("srv1", "1001", digest)
            self.assertTrue(sync_fast.save_fingerprints())

            # Policy switch invalidates digest immediately
            config.set_override(ce_multiversion_policy="prefer_resolution")
            skip_policy, _ = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            self.assertFalse(skip_policy)

            # Restart, invalidate BEFORE first load -> loader must respect tombstone
            config.reset_defaults()
            sync_fast.reset_state()
            sync_fast.configure_fingerprint_store(store)
            sync_fast.invalidate_item_fingerprint("srv1", "1001")
            skip_invalidated, _ = sync_fast.check_or_prepare_fingerprint("srv1", self._sample_movie(), True, sqls)
            self.assertFalse(skip_invalidated)

    # P1-2 & P2-7: Multiversion matching, fill-missing-only, and Default+Audio alignment
    def test_p1_p2_backfill_multiversion_safety_and_audio_alignment(self) -> None:
        vcon = sqlite3.connect(":memory:")
        try:
            vcon.execute(
                "CREATE TABLE streamdetails ("
                "idFile INTEGER, iStreamType INTEGER, strVideoCodec TEXT, fVideoAspect REAL, "
                "iVideoWidth INTEGER, iVideoHeight INTEGER, iVideoDuration INTEGER, "
                "strStereoMode TEXT, strVideoLanguage TEXT, strHdrType TEXT, "
                "strHdrTypeAlt TEXT, strDvProfile TEXT, strAudioCodec TEXT, "
                "iAudioChannels INTEGER, strAudioLanguage TEXT, strAudioProfile TEXT, "
                "strSubtitleLanguage TEXT)"
            )
            # File 201 already has DV 8.1, missing audio profile on AAC and TrueHD
            vcon.execute(
                "INSERT INTO streamdetails VALUES (201, 0, 'hevc', 2.39, 3840, 2160, 7000, '', 'eng', 'dolbyvision', 'hdr10', '8.1', NULL, NULL, NULL, NULL, NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (201, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'aac', 2, 'eng', NULL, NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (201, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'truehd', 8, 'eng', NULL, NULL)"
            )

            multiversion_item = {
                "Id": "mv201",
                "MediaSources": [
                    {
                        "Name": "Version A",
                        "Path": "/movies/Movie.7.6.REMUX.mkv",
                        "MediaStreams": [
                            {"Type": "Video", "VideoRange": "DolbyVision", "ExtendedVideoSubType": "DoviProfile76"},
                            {"Type": "Audio", "Codec": "truehd", "Profile": "Dolby Atmos"},
                        ],
                    },
                    {
                        "Name": "Version B",
                        "Path": "/movies/Movie.8.1.WEB.mkv",
                        "MediaStreams": [
                            {"Type": "Video", "VideoRange": "DolbyVision", "ExtendedVideoSubType": "DoviProfile81"},
                            {"Type": "Default", "Codec": "aac", "Profile": "LC"},
                            {"Type": "Audio", "Codec": "truehd", "Profile": "Dolby TrueHD + Dolby Atmos"},
                        ],
                    },
                ],
            }

            # Ambiguous (no file_hint) -> must skip completely, preserving DV 8.1
            self.assertFalse(stream_meta.apply_avdvplus_badges_from_item(vcon.cursor(), 201, multiversion_item, file_hint=""))
            dv_after_skip = vcon.execute(
                "SELECT strDvProfile FROM streamdetails WHERE idFile=201 AND iStreamType=0"
            ).fetchone()[0]
            self.assertEqual(dv_after_skip, "8.1")

            # Explicit file_hint matches Version B -> preserves DV 8.1, maps Default/aac -> AAC-LC and Audio/truehd -> Dolby Atmos
            self.assertTrue(
                stream_meta.apply_avdvplus_badges_from_item(
                    vcon.cursor(), 201, multiversion_item, file_hint="Movie.8.1.WEB.mkv"
                )
            )
            dv_final = vcon.execute(
                "SELECT strDvProfile FROM streamdetails WHERE idFile=201 AND iStreamType=0"
            ).fetchone()[0]
            self.assertEqual(dv_final, "8.1")
            aud_rows = vcon.execute(
                "SELECT strAudioCodec, strAudioProfile FROM streamdetails WHERE idFile=201 AND iStreamType=1 ORDER BY rowid ASC"
            ).fetchall()
            self.assertEqual(aud_rows, [("aac", "AAC-LC"), ("truehd", "Dolby Atmos")])
        finally:
            vcon.close()

    # Local lossless audio fallback when Emby returns zero MediaStreams (real CE case)
    def test_lossless_audio_fallback_when_emby_has_empty_streams(self) -> None:
        vcon = sqlite3.connect(":memory:")
        try:
            vcon.execute(
                "CREATE TABLE streamdetails ("
                "idFile INTEGER, iStreamType INTEGER, strVideoCodec TEXT, fVideoAspect REAL, "
                "iVideoWidth INTEGER, iVideoHeight INTEGER, iVideoDuration INTEGER, "
                "strStereoMode TEXT, strVideoLanguage TEXT, strHdrType TEXT, "
                "strHdrTypeAlt TEXT, strDvProfile TEXT, strAudioCodec TEXT, "
                "iAudioChannels INTEGER, strAudioLanguage TEXT, strAudioProfile TEXT, "
                "strSubtitleLanguage TEXT)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (8733, 0, 'hevc', 2.39, 3840, 2160, 7200, '', 'fre', 'dolbyvision', '', '7.6 FEL', NULL, NULL, NULL, NULL, NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (8733, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'truehd', 8, 'fre', 'Dolby Atmos', NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (8733, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'dtshd_ma', 2, 'fre', '', NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (8733, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'dtshd_hra', 6, 'fre', '', NULL)"
            )
            emby_empty = {"Id": "927333", "MediaSources": [{"Name": "Movie", "MediaStreams": []}]}

            self.assertTrue(stream_meta.apply_avdvplus_badges_from_item(vcon.cursor(), 8733, emby_empty))
            rows = vcon.execute(
                "SELECT strAudioCodec, strAudioProfile FROM streamdetails WHERE idFile=8733 AND iStreamType=1 ORDER BY rowid ASC"
            ).fetchall()
            self.assertEqual(
                rows,
                [("truehd", "Dolby Atmos"), ("dtshd_ma", "DTS-HD MA"), ("dtshd_hra", "DTS-HD HRA")],
            )
            # Re-scanning strict candidates now cleanly returns 0!
            self.assertEqual(stream_meta.find_avdvplus_backfill_file_ids(vcon.cursor(), include_broad=False), [])
        finally:
            vcon.close()

    # P2-10: Failed / missing batch responses reported explicitly
    def test_p2_backfill_reports_failed_and_missing_items(self) -> None:
        res_fail = stream_meta.backfill_avdvplus_badges(
            [("1", 10, ""), ("2", 20, "")],
            fetch_items_fn=lambda ids: None,
            apply_batch_fn=lambda batch: 0,
            batch_size=2,
        )
        self.assertEqual(res_fail["failed"], 2)
        self.assertEqual(res_fail["fetched"], 0)

        res_miss = stream_meta.backfill_avdvplus_badges(
            [("1", 10, ""), ("2", 20, "")],
            fetch_items_fn=lambda ids: [{"Id": "1", "MediaStreams": []}],
            apply_batch_fn=lambda batch: 0,
            batch_size=2,
        )
        self.assertEqual(res_miss["fetched"], 1)
        self.assertEqual(res_miss["missing"], 1)
        self.assertEqual(res_miss["failed"], 0)

    # P2-8 & P2-9: HDR regex boundaries, HDR10%2B decoding, and add_multiversion source descriptors
    def test_p2_hdr_regex_boundaries_and_source_descriptor(self) -> None:
        self.assertEqual(strm.infer_hdr_rank("Endovis.2160p.mkv"), 0)
        self.assertEqual(strm.infer_hdr_rank("http://cdn.example/Movie.HDR10%2B.mkv?dovi=1"), 3)
        self.assertEqual(strm.infer_hdr_rank("plain.mkv", {"VideoRangeType": "DOVIWithHDR10"}), 4)
        self.assertEqual(strm.infer_hdr_rank("plain.mkv", {"hdrtype": "dolbyvision"}), 4)

        # Even when KodiPath is only the directory (native mode), cand_source/cur_source carry full info
        cand_src = {
            "Path": "smb://nas/movies/Dune/Dune.2160p.DV.REMUX.mkv",
            "Name": "Dune DV REMUX",
            "KodiStreams": {"Video": [{"width": 3840, "hdrtype": "dolbyvision", "ce_dv_profile": "7.6"}]},
        }
        cur_src = {
            "Path": "smb://nas/movies/Dune/Dune.2160p.HDR10.mkv",
            "Name": "Dune HDR10",
            "KodiStreams": {"Video": [{"width": 3840, "hdrtype": "hdr10"}]},
        }
        self.assertTrue(
            strm.should_prefer_movie_version(
                "smb://nas/movies/Dune/",
                3840,
                "smb://nas/movies/Dune/",
                3840,
                cand_source=cand_src,
                cur_source=cur_src,
            )
        )

    # P2-11: Kodi 21 ignores legacy <cache> in advancedsettings.xml
    def test_p2_kodi21_ignores_legacy_advancedsettings_cache_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adv = Path(tmp) / "advancedsettings.xml"
            adv.write_text(
                "<advancedsettings><cache><buffermode>3</buffermode><memorysize>20971520</memorysize></cache></advancedsettings>",
                encoding="utf-8",
            )
            res = maintenance.inspect_kodi_playback_tuning(adv, "")
            self.assertTrue(res["legacy_cache_ignored"])
            self.assertIsNone(res["buffer_mode"])
            self.assertIsNone(res["cache_mb"])
            self.assertEqual(res["warnings"], [])
            self.assertTrue(any("Kodi 21" in r for r in res["recommendations"]))

    # P2-12: Localized English title & tabs are preserved in build_dashboard_data
    def test_p2_dashboard_localization_not_overwritten(self) -> None:
        en_map = {
            33955: "YoEmby Health Checkup Dashboard",
            33956: "1. Storage",
            33957: "2. Library & Streams",
            33958: "3. Maintenance",
        }
        with mock.patch.object(yoemby_health_dashboard, "_tr", side_effect=lambda mid, fb: en_map.get(mid, fb)):
            data = maintenance.build_dashboard_data({"config": {}, "storage": {}, "emby_db": {}, "video_db": {}})
            self.assertEqual(data["title"], "YoEmby Health Checkup Dashboard")
            self.assertEqual([p["title"] for p in data["pages"]], ["1. Storage", "2. Library & Streams", "3. Maintenance"])


if __name__ == "__main__":
    unittest.main()
