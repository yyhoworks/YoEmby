"""Unit tests for Batch 12: incremental avdvplus legacy badge backfill."""

from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path

ADDON_ROOT = Path(__file__).resolve().parent.parent / "plugin.service.emby-next-gen"
if str(ADDON_ROOT) not in sys.path:
    sys.path.insert(0, str(ADDON_ROOT))

from ce_opt import config, maintenance, stream_meta


def _build_avdv_dbs() -> tuple[sqlite3.Connection, sqlite3.Connection]:
    vcon = sqlite3.connect(":memory:")
    vcon.execute(
        "CREATE TABLE streamdetails ("
        "idFile INTEGER, iStreamType INTEGER, strVideoCodec TEXT, fVideoAspect REAL, "
        "iVideoWidth INTEGER, iVideoHeight INTEGER, iVideoDuration INTEGER, "
        "strStereoMode TEXT, strVideoLanguage TEXT, strHdrType TEXT, "
        "strHdrTypeAlt TEXT, strDvProfile TEXT, strAudioCodec TEXT, "
        "iAudioChannels INTEGER, strAudioLanguage TEXT, strAudioProfile TEXT, "
        "strSubtitleLanguage TEXT)"
    )
    econ = sqlite3.connect(":memory:")
    econ.execute("CREATE TABLE Movie (EmbyId TEXT, KodiFileId INTEGER)")
    econ.execute("CREATE TABLE Episode (EmbyId TEXT, KodiFileId INTEGER)")
    econ.execute("CREATE TABLE Video (EmbyId TEXT, KodiFileId INTEGER)")
    return econ, vcon


class TestAvdvplusBadgeBackfill(unittest.TestCase):
    def setUp(self) -> None:
        config.reset_defaults()
        stream_meta.clear_schema_cache()

    def tearDown(self) -> None:
        config.reset_defaults()
        stream_meta.clear_schema_cache()

    def test_strict_candidate_detection_and_inplace_backfill_zeroes_out(self) -> None:
        econ, vcon = _build_avdv_dbs()
        try:
            # File 101: Legacy DV movie missing strDvProfile + TrueHD missing Atmos + subtitle
            econ.execute("INSERT INTO Movie VALUES ('m101', 101)")
            vcon.execute(
                "INSERT INTO streamdetails VALUES (101, 0, 'hevc', 2.39, 3840, 2160, 7200, '', 'eng', 'dolbyvision', NULL, NULL, NULL, NULL, NULL, NULL, NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (101, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'truehd', 8, 'eng', NULL, NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (101, 2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'chi')"
            )

            # File 102: Plain HDR10 + EAC3 (should NOT trigger strict false positive, only broad)
            econ.execute("INSERT INTO Movie VALUES ('m102', 102)")
            vcon.execute(
                "INSERT INTO streamdetails VALUES (102, 0, 'hevc', 1.78, 3840, 2160, 5400, '', 'eng', 'hdr10', NULL, NULL, NULL, NULL, NULL, NULL, NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (102, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'eac3', 6, 'eng', NULL, NULL)"
            )

            # File 103: Already populated DV + Atmos (never a candidate)
            econ.execute("INSERT INTO Episode VALUES ('e103', 103)")
            vcon.execute(
                "INSERT INTO streamdetails VALUES (103, 0, 'hevc', 1.78, 3840, 2160, 3000, '', 'eng', 'dolbyvision', 'hdr10', '8.1', NULL, NULL, NULL, NULL, NULL)"
            )
            vcon.execute(
                "INSERT INTO streamdetails VALUES (103, 1, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'truehd', 8, 'eng', 'Dolby Atmos', NULL)"
            )

            strict = stream_meta.find_avdvplus_backfill_candidates(econ.cursor(), vcon.cursor(), include_broad=False)
            self.assertEqual(strict, [("m101", 101, "")])

            broad = stream_meta.find_avdvplus_backfill_candidates(econ.cursor(), vcon.cursor(), include_broad=True)
            self.assertEqual(set(broad), {("m101", 101, ""), ("m102", 102, "")})

            emby_payload = {
                "Id": "m101",
                "MediaSources": [
                    {
                        "MediaStreams": [
                            {
                                "Type": "Video",
                                "VideoRange": "DolbyVision",
                                "VideoRangeType": "DOVIWithHDR10",
                                "ExtendedVideoType": "DolbyVision",
                                "ExtendedVideoSubType": "DoviProfile76",
                            },
                            {
                                "Type": "Audio",
                                "Codec": "truehd",
                                "Profile": "Dolby TrueHD + Dolby Atmos",
                                "DisplayTitle": "English TrueHD 7.1 Atmos",
                            },
                        ]
                    }
                ],
            }

            updated = stream_meta.apply_avdvplus_badges_from_item(vcon.cursor(), 101, emby_payload)
            self.assertTrue(updated)

            # Verify columns updated in-place AND original duration/aspect/subtitle untouched
            vrow = vcon.execute(
                "SELECT iVideoDuration, fVideoAspect, strHdrType, strHdrTypeAlt, strDvProfile "
                "FROM streamdetails WHERE idFile=101 AND iStreamType=0"
            ).fetchone()
            self.assertEqual(vrow, (7200, 2.39, "dolbyvision", "hdr10", "7.6"))

            arow = vcon.execute(
                "SELECT strAudioCodec, strAudioProfile FROM streamdetails WHERE idFile=101 AND iStreamType=1"
            ).fetchone()
            self.assertEqual(arow, ("truehd", "Dolby Atmos"))

            srow = vcon.execute(
                "SELECT strSubtitleLanguage FROM streamdetails WHERE idFile=101 AND iStreamType=2"
            ).fetchone()
            self.assertEqual(srow, ("chi",))

            # Re-scanning strict candidates now cleanly reaches 0!
            strict_after = stream_meta.find_avdvplus_backfill_candidates(econ.cursor(), vcon.cursor(), include_broad=False)
            self.assertEqual(strict_after, [])
        finally:
            econ.close()
            vcon.close()

    def test_batch_runner_supports_chunking_and_cancel(self) -> None:
        candidates = [("1", 10), ("2", 20), ("3", 30), ("4", 40)]
        fetched_batches: list[list[str]] = []

        def fake_fetch(ids: list[str]) -> list[dict]:
            fetched_batches.append(list(ids))
            return [{"Id": i, "MediaStreams": []} for i in ids]

        def fake_apply(matched: list[tuple[int, dict]]) -> int:
            return len(matched)

        # Cancel after first batch
        res = stream_meta.backfill_avdvplus_badges(
            candidates,
            fetch_items_fn=fake_fetch,
            apply_batch_fn=fake_apply,
            batch_size=2,
            progress_cb=lambda done, total, upd: False,
        )
        self.assertEqual(fetched_batches, [["1", "2"]])
        self.assertEqual(
            res,
            {
                "candidates": 4,
                "processed": 2,
                "fetched": 2,
                "updated": 2,
                "missing": 0,
                "failed": 0,
                "cancelled": 1,
            },
        )

    def test_dashboard_surfaces_badge_backfill_action(self) -> None:
        report = {
            "config": {"ce_enabled": True, "ce_multiversion_policy": "prefer_local"},
            "runtime_stats": {},
            "storage": {"rollback_bytes": 0, "rollback_files": 0},
            "emby_db": {"ce_indexes_present": 8, "ce_indexes_expected": 8, "items_healable_local": 0},
            "video_db": {
                "avdvplus_columns": True,
                "dv_profile_populated": 12,
                "audio_profile_populated": 24,
                "avdvplus_backfill_candidates": 88,
            },
        }
        data = maintenance.build_dashboard_data(report)
        opt_card = data["pages"][1]["cards"][3]
        self.assertEqual(opt_card["action_id"], "backfill_avdvplus_badges")
        self.assertEqual(opt_card["tone"], "warn")
        self.assertIn("88", opt_card["detail"])

        maint_card_1 = data["pages"][2]["cards"][0]
        self.assertEqual(maint_card_1["action_id"], "backfill_avdvplus_badges")
        self.assertIn("1 项可优化", data["summary"])


if __name__ == "__main__":
    unittest.main()
