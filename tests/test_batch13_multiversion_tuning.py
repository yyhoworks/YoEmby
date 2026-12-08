"""Unit tests for Batch 13: avdvplus HDR/REMUX multiversion scoring and Kodi buffer/timeout diagnostics."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ADDON_ROOT = Path(__file__).resolve().parent.parent / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import config, maintenance, strm


class TestAvdvplusMultiversionScoring(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()

    def tearDown(self) -> None:
        config.reset_defaults()

    def test_hdr_rank_hierarchy_and_no_dvd_false_positive(self) -> None:
        self.assertEqual(strm.infer_hdr_rank("Movie.2160p.DV.REMUX.mkv"), 4)
        self.assertEqual(strm.infer_hdr_rank("Movie.2160p.DoVi.mkv"), 4)
        self.assertEqual(strm.infer_hdr_rank("Movie.2160p.HDR10+.mkv"), 3)
        self.assertEqual(strm.infer_hdr_rank("Movie.2160p.HDR10.mkv"), 2)
        self.assertEqual(strm.infer_hdr_rank("Movie.2160p.HLG.mkv"), 2)
        self.assertEqual(strm.infer_hdr_rank("Movie.DVD.Rip.mkv"), 0)
        self.assertEqual(
            strm.infer_hdr_rank("plain.mkv", {"VideoRangeType": "DOVIWithHDR10"}),
            4,
        )

    def test_same_tier_4k_prefers_dv_over_hdr10_and_remux_tiebreaker(self) -> None:
        config.set_override(ce_multiversion_policy="prefer_local", ce_avdvplus_badges=True)
        sources = [
            [
                {"Name": "4K HDR10 WebDL", "Path": "http://cdn.example/m_2160p_hdr10.mkv", "Size": 18_000_000_000},
                [{"Width": 3840, "BitRate": 25_000_000, "VideoRangeType": "HDR10"}],
            ],
            [
                {"Name": "4K DV WebDL", "Path": "http://cdn.example/m_2160p_dv.mkv", "Size": 16_000_000_000},
                [{"Width": 3840, "BitRate": 22_000_000, "VideoRangeType": "DOVI"}],
            ],
            [
                {"Name": "4K DV REMUX", "Path": "http://cdn.example/m_2160p_dv_remux.mkv", "Size": 60_000_000_000},
                [{"Width": 3840, "BitRate": 70_000_000, "VideoRangeType": "DOVIWithHDR10"}],
            ],
        ]
        # Picks 4K DV REMUX over 4K DV WebDL and 4K HDR10
        self.assertEqual(strm.select_best_mediasource_webservice(sources), 2)
        # Between 4K HDR10 (higher bitrate) and 4K DV WebDL, prefers DV for avdvplus
        self.assertEqual(strm.select_best_mediasource_webservice(sources[:2]), 1)

        # Turning off ce_avdvplus_badges falls back to pure bitrate/size ordering
        config.set_override(ce_avdvplus_badges=False)
        self.assertEqual(strm.select_best_mediasource_webservice(sources[:2]), 0)

    def test_prefer_local_still_beats_cloud_dv(self) -> None:
        config.set_override(ce_multiversion_policy="prefer_local", ce_avdvplus_badges=True)
        self.assertTrue(
            strm.should_prefer_movie_version(
                "smb://nas/movies/dune_2160p_hdr10.mkv",
                3840,
                "http://cdn.example/dune_2160p_dv_remux.mkv",
                3840,
            )
        )
        # Same local tier -> DV beats HDR10
        self.assertTrue(
            strm.should_prefer_movie_version(
                "smb://nas/movies/dune_2160p_dv.mkv",
                3840,
                "smb://nas/movies/dune_2160p_hdr10.mkv",
                3840,
            )
        )

    def test_format_version_label_adds_hdr_tag_cleanly(self) -> None:
        lbl = strm.format_version_label("4K DV REMUX", "55 GB", "smb://nas/movie.mkv")
        self.assertTrue(lbl.startswith("[SMB] [DV] "))
        lbl_strm = strm.format_version_label("4K HDR10+", "20 GB", "http://cdn.example/movie.mkv")
        self.assertTrue(lbl_strm.startswith("[STRM] [HDR10+] "))


class TestKodiPlaybackTuningDiagnostics(unittest.TestCase):
    def test_detects_low_timeout_and_conservative_filecache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adv = root / "advancedsettings.xml"
            gui = root / "guisettings.xml"
            adv.write_text(
                "<advancedsettings><network><curlclienttimeout>5</curlclienttimeout></network></advancedsettings>",
                encoding="utf-8",
            )
            gui.write_text(
                "<settings version='2'>"
                "<setting id='filecache.buffermode'>4</setting>"
                "<setting id='filecache.memorysize'>64</setting>"
                "<setting id='filecache.readfactor'>4</setting>"
                "</settings>",
                encoding="utf-8",
            )
            res = maintenance.inspect_kodi_playback_tuning(adv, gui)
            self.assertTrue(res["detected"])
            self.assertEqual(res["curl_timeout"], 5)
            self.assertEqual(res["cache_mb"], 64)
            self.assertEqual(res["buffer_mode"], 4)
            self.assertEqual(len(res["warnings"]), 2)
            self.assertEqual(len(res["recommendations"]), 2)

            report = maintenance.collect_health_report(advancedsettings_path=adv, guisettings_path=gui)
            data = maintenance.build_dashboard_data(report)
            ms_card = data["pages"][1]["cards"][1]
            self.assertEqual(ms_card["badge"], "缓冲可调优")
            self.assertEqual(ms_card["tone"], "warn")
            txt = maintenance.format_health_report(report)
            self.assertIn("curlclienttimeout : 5s", txt)
            self.assertIn("filecache: 64 MB", txt)

    def test_healthy_tuning_and_malformed_xml_produce_no_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adv = root / "advancedsettings.xml"
            gui = root / "guisettings.xml"
            adv.write_text(
                "<advancedsettings><network><curlclienttimeout>20</curlclienttimeout></network></advancedsettings>",
                encoding="utf-8",
            )
            gui.write_text(
                "<settings><setting id='filecache.buffermode'>1</setting><setting id='filecache.memorysize'>256</setting></settings>",
                encoding="utf-8",
            )
            res = maintenance.inspect_kodi_playback_tuning(adv, gui)
            self.assertTrue(res["detected"])
            self.assertEqual(res["warnings"], [])

            bad = root / "bad.xml"
            bad.write_text("<not-closed", encoding="utf-8")
            res_bad = maintenance.inspect_kodi_playback_tuning(bad, bad)
            self.assertFalse(res_bad["detected"])
            self.assertEqual(res_bad["warnings"], [])


if __name__ == "__main__":
    unittest.main()
