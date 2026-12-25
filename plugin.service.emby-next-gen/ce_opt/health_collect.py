"""Read-only SQLite health snapshot collection and Kodi-to-Emby batch stream heal.

Supports both single-server (`emby_db_path`) and multi-server (`emby_db_paths`)
installations while strictly using `?mode=ro` connections for all diagnostics.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Sequence

from . import config, db_opt, health_storage, stream_heal, stream_meta, sync_fast


def _normalize_emby_db_paths(
    emby_db_path: str | Path = "",
    emby_db_paths: Sequence[str | Path] | None = None,
) -> list[Path]:
    raw_items: list[str | Path] = []
    if emby_db_paths:
        raw_items.extend(emby_db_paths)
    elif emby_db_path:
        raw_items.append(emby_db_path)

    seen: set[str] = set()
    resolved: list[Path] = []
    for item in raw_items:
        if not item:
            continue
        p = Path(item)
        key = str(p)
        if key not in seen and p.is_file():
            seen.add(key)
            resolved.append(p)
    return resolved


def collect_health_report(
    emby_db_path: str | Path = "",
    video_db_path: str | Path = "",
    textures_db_path: str | Path = "",
    temp_dir: str | Path = "",
    rollback_dir: str | Path = "",
    thumbnails_dir: str | Path = "",
    advancedsettings_path: str | Path = "",
    guisettings_path: str | Path = "",
    emby_db_paths: Sequence[str | Path] | None = None,
    addon_db_path: str | Path = "",
) -> dict[str, Any]:
    """Collect a structured, read-only health snapshot of YoEmby on CoreELEC."""
    db_paths = _normalize_emby_db_paths(emby_db_path, emby_db_paths)

    report: dict[str, Any] = {
        "config": config.snapshot(),
        "runtime_stats": {
            **sync_fast.get_stats(),
            "strm_healed_session": stream_heal.get_healed_count(),
        },
        "storage": {},
        "emby_db": {},
        "video_db": {},
        "kodi_tuning": health_storage.inspect_kodi_playback_tuning(advancedsettings_path, guisettings_path),
        "update_guard": health_storage.inspect_addon_auto_update_risk(addon_db_path),
    }

    temp_sz, temp_cnt = health_storage._dir_size_and_count(temp_dir)
    rb_sz, rb_cnt = health_storage._dir_size_and_count(rollback_dir)
    thumb_sz, thumb_cnt = health_storage._dir_size_and_count(thumbnails_dir)
    orphan_ok, orphan_list, orphan_bytes = health_storage.find_orphan_thumbnails(textures_db_path, thumbnails_dir)
    emby_db_total_bytes = (
        sum(health_storage._file_size(p) for p in db_paths)
        if db_paths
        else health_storage._file_size(emby_db_path)
    )
    report["storage"] = {
        "emby_db_bytes": emby_db_total_bytes,
        "video_db_bytes": health_storage._file_size(video_db_path),
        "textures_db_bytes": health_storage._file_size(textures_db_path),
        "temp_bytes": temp_sz,
        "temp_files": temp_cnt,
        "rollback_bytes": rb_sz,
        "rollback_files": rb_cnt,
        "thumbnails_bytes": thumb_sz,
        "thumbnails_files": thumb_cnt,
        "orphan_thumbs_scan_ok": orphan_ok,
        "orphan_thumbs_files": len(orphan_list),
        "orphan_thumbs_bytes": orphan_bytes,
    }

    missing_kodi_file_ids: set[int] = set()
    emby_cons: list[sqlite3.Connection] = []
    expected_idx_names = frozenset(name for name, _ddl in db_opt.EMBY_ADDITIVE_INDEXES)
    idx_present_total = 0
    idx_expected_total = 0
    idx_all_complete = True
    ms_total = 0
    ms_http = 0
    ms_smb = 0
    ms_items = 0
    ms_missing = 0

    for db_p in db_paths:
        con = None
        try:
            con = health_storage._connect_ro(db_p)
            cur = con.cursor()
            ce_idxs = {
                r[0]
                for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_ce_%'"
                ).fetchall()
                if r and r[0]
            }
            matched_idxs = ce_idxs & expected_idx_names
            idx_present_total += len(matched_idxs)
            idx_expected_total += len(expected_idx_names)
            if len(matched_idxs) < len(expected_idx_names):
                idx_all_complete = False
            ms_total += cur.execute("SELECT COUNT(*) FROM MediaSources").fetchone()[0]
            ms_http += cur.execute("SELECT COUNT(*) FROM MediaSources WHERE Path LIKE 'http%'").fetchone()[0]
            ms_smb += cur.execute(
                "SELECT COUNT(*) FROM MediaSources "
                "WHERE Path LIKE '\\%' OR Path LIKE 'smb://%' OR Path LIKE 'nfs://%' OR Path LIKE '/%'"
            ).fetchone()[0]
            ms_items += cur.execute("SELECT COUNT(DISTINCT EmbyId) FROM MediaSources").fetchone()[0]
            ms_missing += cur.execute(
                "SELECT COUNT(DISTINCT m.EmbyId) FROM MediaSources m "
                "LEFT JOIN VideoStreams v ON m.EmbyId = v.EmbyId "
                "WHERE v.EmbyId IS NULL"
            ).fetchone()[0]
            for tbl in ("Movie", "Episode", "Video"):
                try:
                    rows = cur.execute(
                        f"SELECT t.KodiFileId FROM {tbl} t "
                        f"LEFT JOIN VideoStreams v ON t.EmbyId = v.EmbyId "
                        f"WHERE t.KodiFileId IS NOT NULL AND v.EmbyId IS NULL"
                    ).fetchall()
                    for (kfid,) in rows:
                        if kfid:
                            missing_kodi_file_ids.add(int(kfid))
                except sqlite3.Error:
                    pass
            emby_cons.append(con)
        except sqlite3.Error:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    if emby_cons:
        report["emby_db"] = {
            "servers_count": len(emby_cons),
            "ce_indexes_present": idx_present_total,
            "ce_indexes_expected": idx_expected_total,
            "ce_indexes_all_complete": idx_all_complete,
            "mediasources_total": ms_total,
            "mediasources_http": ms_http,
            "mediasources_smb": ms_smb,
            "items_with_mediasources": ms_items,
            "items_missing_videostreams": ms_missing,
            "items_healable_local": 0,
        }

    try:
        if video_db_path and os.path.isfile(video_db_path):
            con = None
            try:
                con = health_storage._connect_ro(video_db_path)
                cur = con.cursor()
                cols = {r[1] for r in cur.execute("PRAGMA table_info(streamdetails)").fetchall()}
                has_avdv = {"strHdrTypeAlt", "strDvProfile", "strAudioProfile"}.issubset(cols)
                mv_tot = cur.execute("SELECT COUNT(*) FROM movie").fetchone()[0]
                mv_sd = cur.execute(
                    "SELECT COUNT(DISTINCT m.idFile) FROM movie m JOIN streamdetails s ON m.idFile=s.idFile"
                ).fetchone()[0]
                ep_tot = cur.execute("SELECT COUNT(*) FROM episode").fetchone()[0]
                ep_sd = cur.execute(
                    "SELECT COUNT(DISTINCT e.idFile) FROM episode e JOIN streamdetails s ON e.idFile=s.idFile"
                ).fetchone()[0]
                bookmarks = cur.execute("SELECT COUNT(*) FROM bookmark").fetchone()[0]
                dv_prof_cnt = 0
                audio_prof_cnt = 0
                badge_cand_cnt = 0
                if has_avdv:
                    dv_prof_cnt = cur.execute(
                        "SELECT COUNT(*) FROM streamdetails WHERE iStreamType=0 AND IFNULL(strDvProfile,'')!=''"
                    ).fetchone()[0]
                    audio_prof_cnt = cur.execute(
                        "SELECT COUNT(*) FROM streamdetails WHERE iStreamType=1 AND IFNULL(strAudioProfile,'')!=''"
                    ).fetchone()[0]
                    if emby_cons:
                        unique_cands: set[int] = set()
                        for econ in emby_cons:
                            for _eid, fid, _hint in stream_meta.find_avdvplus_backfill_candidates(
                                econ.cursor(), cur, include_broad=False
                            ):
                                unique_cands.add(fid)
                        badge_cand_cnt = len(unique_cands)
                    else:
                        badge_cand_cnt = len(stream_meta.find_avdvplus_backfill_file_ids(cur, include_broad=False))
                healable_local = 0
                if missing_kodi_file_ids:
                    kfid_list = list(missing_kodi_file_ids)
                    for i in range(0, len(kfid_list), 500):
                        chunk = kfid_list[i : i + 500]
                        ph = ",".join("?" for _ in chunk)
                        healable_local += cur.execute(
                            f"SELECT COUNT(DISTINCT idFile) FROM streamdetails WHERE iStreamType=0 AND idFile IN ({ph})",
                            chunk,
                        ).fetchone()[0]
                if report["emby_db"]:
                    report["emby_db"]["items_healable_local"] = healable_local
                report["video_db"] = {
                    "avdvplus_columns": has_avdv,
                    "movies_total": mv_tot,
                    "movies_missing_streams": max(0, mv_tot - mv_sd),
                    "episodes_total": ep_tot,
                    "episodes_missing_streams": max(0, ep_tot - ep_sd),
                    "bookmarks_total": bookmarks,
                    "dv_profile_populated": dv_prof_cnt,
                    "audio_profile_populated": audio_prof_cnt,
                    "avdvplus_backfill_candidates": badge_cand_cnt,
                }
            except sqlite3.Error:
                pass
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass
    finally:
        for econ in emby_cons:
            try:
                econ.close()
            except Exception:
                pass

    return report


def batch_heal_from_kodi_db(emby_cur: Any, video_cur: Any) -> int:
    """Scan all Movie/Episode/Video items missing Emby VideoStreams and backfill
    any that already have Kodi FFmpeg streamdetails in MyVideos.
    """
    healed = 0
    for table, kodi_type in (("Movie", "movie"), ("Episode", "episode"), ("Video", "video")):
        missing = emby_cur.execute(
            f"SELECT t.EmbyId FROM {table} t "
            f"LEFT JOIN VideoStreams v ON t.EmbyId = v.EmbyId "
            f"WHERE t.KodiFileId IS NOT NULL AND v.EmbyId IS NULL"
        ).fetchall()
        for (emby_id,) in missing:
            if stream_heal.backfill_emby_streams_from_cursors(emby_cur, video_cur, emby_id, kodi_type):
                healed += 1
    return healed
