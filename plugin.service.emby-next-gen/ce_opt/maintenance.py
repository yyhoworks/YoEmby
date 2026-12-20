"""YoEmby CoreELEC health diagnostics & user-confirmed maintenance actions.

All diagnostics are 100% read-only (`?mode=ro`). Destructive cleanup actions
(such as deleting `rollback/`) ALWAYS require explicit interactive user confirmation.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import config, db_opt, stream_heal, stream_meta, sync_fast, yoemby_health_dashboard

_THUMB_HEX_DIRS = frozenset("0123456789abcdef")
_DEFAULT_ORPHAN_MIN_AGE_SEC = 3600.0


def _dir_size_and_count(path: str | Path) -> tuple[int, int]:
    if not path:
        return 0, 0
    p = Path(path)
    if not p.is_dir():
        return 0, 0
    total = 0
    count = 0
    for root, _dirs, files in os.walk(p):
        for fname in files:
            count += 1
            try:
                total += os.path.getsize(os.path.join(root, fname))
            except OSError:
                pass
    return total, count


def _file_size(path: str | Path) -> int:
    if not path:
        return 0
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _fmt_mb(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _connect_ro(path: str | Path) -> sqlite3.Connection:
    norm = str(path).replace("\\", "/")
    encoded = quote(norm, safe="/:")
    return sqlite3.connect(f"file:{encoded}?mode=ro", uri=True)


def _safe_int_text(text: str | None) -> int | None:
    if text is None:
        return None
    try:
        return int(float(str(text).strip()))
    except (TypeError, ValueError):
        return None


def inspect_kodi_playback_tuning(
    advancedsettings_path: str | Path = "",
    guisettings_path: str | Path = "",
) -> dict[str, Any]:
    """Read-only inspection of Kodi 21 STRM network timeout and filecache settings.

    Strictly read-only (never modifies user configuration). On Kodi 21 (CoreELEC 21.3),
    effective cache settings live in `guisettings.xml` (`filecache.*`); legacy `<cache>`
    tags in `advancedsettings.xml` are ignored by Kodi 21 and reported only as ignored legacy hints.
    """
    result: dict[str, Any] = {
        "detected": False,
        "curl_timeout": None,
        "curl_lowspeed_time": None,
        "cache_mb": None,
        "buffer_mode": None,
        "read_factor": None,
        "legacy_cache_ignored": False,
        "warnings": [],
        "recommendations": [],
    }

    if advancedsettings_path and os.path.isfile(advancedsettings_path):
        try:
            root = ET.parse(advancedsettings_path).getroot()
            result["detected"] = True
            net = root.find("network")
            if net is not None:
                result["curl_timeout"] = _safe_int_text(net.findtext("curlclienttimeout"))
                result["curl_lowspeed_time"] = _safe_int_text(net.findtext("curllowspeedtime"))
            if root.find("cache") is not None:
                result["legacy_cache_ignored"] = True
        except Exception:
            pass

    if guisettings_path and os.path.isfile(guisettings_path):
        try:
            root = ET.parse(guisettings_path).getroot()
            result["detected"] = True
            for el in root.findall(".//setting"):
                sid = el.attrib.get("id", "")
                if sid == "filecache.memorysize":
                    val = _safe_int_text(el.text)
                    if val is not None:
                        result["cache_mb"] = val
                elif sid == "filecache.buffermode":
                    val = _safe_int_text(el.text)
                    if val is not None:
                        result["buffer_mode"] = val
                elif sid == "filecache.readfactor":
                    val = _safe_int_text(el.text)
                    if val is not None:
                        result["read_factor"] = val
        except Exception:
            pass

    warnings: list[str] = []
    recs: list[str] = []
    curl_t = result["curl_timeout"]
    cache_mb = result["cache_mb"]
    bmode = result["buffer_mode"]

    if curl_t is not None and curl_t < 15:
        warnings.append(f"curlclienttimeout={curl_t}s 偏短")
        recs.append("建议在 advancedsettings.xml 将 curlclienttimeout 调至 15~30s（减少网盘 STRM 302 起播超时）")
    if bmode == 3:
        warnings.append("filecache 已禁用 (mode=3)")
        recs.append("建议在 Kodi 设置 → 服务 → 缓存 中启用缓存（推荐缓冲模式：所有远程文件系统或所有文件）")
    elif cache_mb is not None and 0 < cache_mb < 128:
        warnings.append(f"filecache={cache_mb}MB 偏保守")
        recs.append("建议在 Kodi 设置 → 服务 → 缓存 中将内存大小调至 128~256 MB（改善 4K 高码率拖动与起播）")
    if result["legacy_cache_ignored"]:
        recs.append("检测到 advancedsettings.xml 含旧版 <cache> 标签（Kodi 21 已忽略，请以 Kodi 设置 → 服务 → 缓存 为准）")

    result["warnings"] = warnings
    result["recommendations"] = recs
    return result


def find_orphan_thumbnails(
    textures_db_path: str | Path,
    thumbnails_dir: str | Path,
    min_age_sec: float = _DEFAULT_ORPHAN_MIN_AGE_SEC,
) -> tuple[bool, list[Path], int]:
    """Read-only scan for orphaned thumbnail files under `[0-9a-f]/` not referenced in Textures13.db.

    Safety guarantees:
    - Refuses to classify orphans (returns scan_ok=False) unless Textures13.db opens read-only
      and contains at least one valid `cachedurl` row.
    - Scans ONLY standard single-hex-char Kodi hash subdirectories (`0`..`f`), never `Video/`
      or custom folders, and never follows symlinks.
    - Skips files modified within `min_age_sec` (default 1 hour) to avoid racing Kodi's
      asynchronous texture cache commits.
    """
    if not textures_db_path or not thumbnails_dir:
        return False, [], 0
    tex_path = Path(textures_db_path)
    thumb_root = Path(thumbnails_dir)
    if not tex_path.is_file() or not thumb_root.is_dir():
        return False, [], 0

    referenced: set[str] = set()
    con = None
    try:
        con = _connect_ro(tex_path)
        cur = con.cursor()
        for (cached_url,) in cur.execute(
            "SELECT cachedurl FROM texture WHERE cachedurl IS NOT NULL AND cachedurl != ''"
        ):
            norm = str(cached_url).replace("\\", "/").lstrip("/").lower()
            if norm:
                referenced.add(norm)
    except sqlite3.Error:
        return False, [], 0
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    if not referenced:
        return False, [], 0

    cutoff = time.time() - max(0.0, float(min_age_sec))
    orphans: list[Path] = []
    orphan_bytes = 0
    try:
        subentries = list(os.scandir(thumb_root))
    except OSError:
        return False, [], 0

    for sub in subentries:
        if sub.is_symlink() or not sub.is_dir():
            continue
        sub_low = sub.name.lower()
        if len(sub_low) != 1 or sub_low not in _THUMB_HEX_DIRS:
            continue
        try:
            files = list(os.scandir(sub.path))
        except OSError:
            continue
        for entry in files:
            if entry.is_symlink() or not entry.is_file():
                continue
            rel = f"{sub_low}/{entry.name.lower()}"
            if rel in referenced:
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if min_age_sec > 0 and st.st_mtime > cutoff:
                continue
            orphans.append(Path(entry.path))
            orphan_bytes += int(st.st_size)

    return True, orphans, orphan_bytes


def _load_referenced_textures(textures_db_path: Path) -> tuple[bool, set[str]]:
    referenced: set[str] = set()
    con = None
    try:
        con = _connect_ro(textures_db_path)
        cur = con.cursor()
        for (cached_url,) in cur.execute(
            "SELECT cachedurl FROM texture WHERE cachedurl IS NOT NULL AND cachedurl != ''"
        ):
            norm = str(cached_url).replace("\\", "/").lstrip("/").lower()
            if norm:
                referenced.add(norm)
    except sqlite3.Error:
        return False, set()
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return bool(referenced), referenced


def _db_change_stamp(db_path: Path) -> tuple[float, int, float, int]:
    """Return (db_mtime, db_size, wal_mtime, wal_size) so SQLite WAL writes are detected."""
    st = db_path.stat()
    wal = Path(f"{db_path}-wal")
    try:
        wst = wal.stat()
        wal_sig = (wst.st_mtime, wst.st_size)
    except OSError:
        wal_sig = (0.0, 0)
    return (st.st_mtime, st.st_size, wal_sig[0], wal_sig[1])


def safe_clear_orphan_thumbnails(
    textures_db_path: str | Path,
    thumbnails_dir: str | Path,
    min_age_sec: float = _DEFAULT_ORPHAN_MIN_AGE_SEC,
) -> tuple[bool, int, int]:
    """Re-scan and delete only verified orphan thumbnails after explicit user confirmation.

    Revalidates file/parent non-symlink status, file age, and latest Textures13.db
    references if the DB or its `-wal` sidecar changed during cleanup.
    """
    tex_path = Path(textures_db_path)
    thumb_root = Path(thumbnails_dir)
    if not tex_path.is_file() or not thumb_root.is_dir() or thumb_root.is_symlink():
        return False, 0, 0

    try:
        db_stamp_before = _db_change_stamp(tex_path)
    except OSError:
        return False, 0, 0

    scan_ok, orphans, _ = find_orphan_thumbnails(tex_path, thumb_root, min_age_sec=min_age_sec)
    if not scan_ok:
        return False, 0, 0

    ref_ok, referenced = _load_referenced_textures(tex_path)
    if not ref_ok:
        return False, 0, 0

    deleted = 0
    freed = 0
    cutoff = time.time() - max(0.0, float(min_age_sec))

    for fpath in orphans:
        try:
            cur_db_stamp = _db_change_stamp(tex_path)
            if cur_db_stamp != db_stamp_before:
                ref_ok, referenced = _load_referenced_textures(tex_path)
                if not ref_ok:
                    break
                db_stamp_before = cur_db_stamp

            parent = fpath.parent
            if parent.is_symlink() or parent.parent.resolve() != thumb_root.resolve():
                continue
            rel = f"{parent.name.lower()}/{fpath.name.lower()}"
            if rel in referenced:
                continue

            st = os.lstat(fpath)
            if not stat.S_ISREG(st.st_mode):
                continue
            if min_age_sec > 0 and st.st_mtime > cutoff:
                continue

            fpath.unlink()
            deleted += 1
            freed += int(st.st_size)
        except OSError:
            pass
    return True, deleted, freed


def collect_health_report(
    emby_db_path: str | Path = "",
    video_db_path: str | Path = "",
    textures_db_path: str | Path = "",
    temp_dir: str | Path = "",
    rollback_dir: str | Path = "",
    thumbnails_dir: str | Path = "",
    advancedsettings_path: str | Path = "",
    guisettings_path: str | Path = "",
) -> dict[str, Any]:
    """Collect a structured, read-only health snapshot of YoEmby on CoreELEC."""
    report: dict[str, Any] = {
        "config": config.snapshot(),
        "runtime_stats": {
            **sync_fast.get_stats(),
            "strm_healed_session": stream_heal.get_healed_count(),
        },
        "storage": {},
        "emby_db": {},
        "video_db": {},
        "kodi_tuning": inspect_kodi_playback_tuning(advancedsettings_path, guisettings_path),
    }

    temp_sz, temp_cnt = _dir_size_and_count(temp_dir)
    rb_sz, rb_cnt = _dir_size_and_count(rollback_dir)
    thumb_sz, thumb_cnt = _dir_size_and_count(thumbnails_dir)
    orphan_ok, orphan_list, orphan_bytes = find_orphan_thumbnails(textures_db_path, thumbnails_dir)
    report["storage"] = {
        "emby_db_bytes": _file_size(emby_db_path),
        "video_db_bytes": _file_size(video_db_path),
        "textures_db_bytes": _file_size(textures_db_path),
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

    emby_con = None
    if emby_db_path and os.path.isfile(emby_db_path):
        try:
            emby_con = _connect_ro(emby_db_path)
            cur = emby_con.cursor()
            ce_idxs = [
                r[0]
                for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_ce_%'"
                ).fetchall()
            ]
            ms_total = cur.execute("SELECT COUNT(*) FROM MediaSources").fetchone()[0]
            ms_http = cur.execute("SELECT COUNT(*) FROM MediaSources WHERE Path LIKE 'http%'").fetchone()[0]
            ms_smb = cur.execute(
                "SELECT COUNT(*) FROM MediaSources "
                "WHERE Path LIKE '\\%' OR Path LIKE 'smb://%' OR Path LIKE 'nfs://%' OR Path LIKE '/%'"
            ).fetchone()[0]
            ms_items = cur.execute("SELECT COUNT(DISTINCT EmbyId) FROM MediaSources").fetchone()[0]
            ms_missing = cur.execute(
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
            report["emby_db"] = {
                "ce_indexes_present": len(ce_idxs),
                "ce_indexes_expected": len(db_opt.EMBY_ADDITIVE_INDEXES),
                "mediasources_total": ms_total,
                "mediasources_http": ms_http,
                "mediasources_smb": ms_smb,
                "items_with_mediasources": ms_items,
                "items_missing_videostreams": ms_missing,
                "items_healable_local": 0,
            }
        except sqlite3.Error:
            if emby_con is not None:
                try:
                    emby_con.close()
                except Exception:
                    pass
                emby_con = None

    try:
        if video_db_path and os.path.isfile(video_db_path):
            con = None
            try:
                con = _connect_ro(video_db_path)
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
                    if emby_con is not None:
                        badge_cand_cnt = len(
                            stream_meta.find_avdvplus_backfill_candidates(emby_con.cursor(), cur, include_broad=False)
                        )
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
        if emby_con is not None:
            try:
                emby_con.close()
            except Exception:
                pass

    return report


def format_health_report(report: dict[str, Any]) -> str:
    """Format health snapshot as concise readable Chinese text for Kodi textviewer."""
    st = report.get("storage", {})
    edb = report.get("emby_db", {})
    vdb = report.get("video_db", {})
    rt = report.get("runtime_stats", {})
    cfg = report.get("config", {})

    policy_map = {"prefer_local": "优先本地存储", "prefer_resolution": "优先最高分辨率", "upstream": "插件默认"}
    policy_zh = policy_map.get(str(cfg.get("ce_multiversion_policy", "prefer_local")), "优先本地存储")

    lines = [
        "=== YoEmby CoreELEC 健康体检报告 ===",
        f"总开关 ce_enabled: {'开启' if cfg.get('ce_enabled') else '关闭'} | 多版本策略: {policy_zh}",
        "",
        "[1] 存储占用",
        f"  MyVideos DB : {_fmt_mb(st.get('video_db_bytes', 0))}",
        f"  Emby DB     : {_fmt_mb(st.get('emby_db_bytes', 0))}",
        f"  Textures DB : {_fmt_mb(st.get('textures_db_bytes', 0))}",
        f"  Thumbnails  : {_fmt_mb(st.get('thumbnails_bytes', 0))} ({st.get('thumbnails_files', 0)} 文件"
        + (
            f"，含孤儿图 {st.get('orphan_thumbs_files', 0)} 个 / {_fmt_mb(st.get('orphan_thumbs_bytes', 0))}"
            if st.get("orphan_thumbs_scan_ok")
            else ""
        )
        + ")",
        f"  addon temp/ : {_fmt_mb(st.get('temp_bytes', 0))} ({st.get('temp_files', 0)} 文件)",
        f"  rollback/   : {_fmt_mb(st.get('rollback_bytes', 0))} ({st.get('rollback_files', 0)} 文件)",
        "",
        "[2] 媒体库与流信息状态",
        f"  Emby 增量索引 : {edb.get('ce_indexes_present', 0)} / {edb.get('ce_indexes_expected', 0)}",
        f"  媒体源分布    : 总 {edb.get('mediasources_total', 0)} (SMB {edb.get('mediasources_smb', 0)} / HTTP STRM {edb.get('mediasources_http', 0)})",
        f"  Emby 缺流条目 : {edb.get('items_missing_videostreams', 0)} (本机可立即回填 {edb.get('items_healable_local', 0)} 条)",
        f"  电影缺流      : {vdb.get('movies_missing_streams', 0)} / {vdb.get('movies_total', 0)}",
        f"  剧集缺流      : {vdb.get('episodes_missing_streams', 0)} / {vdb.get('episodes_total', 0)}",
        f"  avdvplus 徽标 : {'支持' if vdb.get('avdvplus_columns') else '未检测到'} "
        f"(DV Profile: {vdb.get('dv_profile_populated', 0)}, 音频 Profile: {vdb.get('audio_profile_populated', 0)}"
        + (
            f", 待补存量: {vdb.get('avdvplus_backfill_candidates', 0)}"
            if vdb.get("avdvplus_backfill_candidates", 0) > 0
            else ""
        )
        + ")",
        f"  书签表行数    : {vdb.get('bookmarks_total', 0)}",
        "",
        "[3] 本次会话优化统计",
        f"  增量指纹跳过重复重写 : {rt.get('fingerprint_skipped', 0)} 次 (实际写入 {rt.get('fingerprint_written', 0)} 次 · 跨重启加载 {rt.get('fingerprint_loaded', 0)} 条)",
        f"  WebSocket 事件合并   : 收到 {rt.get('ws_events_received', 0)} 次 -> 合并派发 {rt.get('ws_batches_flushed', 0)} 批",
        f"  Widget 刷新防抖合并  : 拦截 {rt.get('widget_refreshes_coalesced', 0)} 次 / 执行 {rt.get('widget_refreshes_executed', 0)} 次",
        f"  STRM 播后自愈补齐    : {rt.get('strm_healed_session', 0)} 条",
    ]
    kt = report.get("kodi_tuning") or {}
    if kt.get("detected"):
        curl_txt = f"{kt['curl_timeout']}s" if kt.get("curl_timeout") is not None else "默认"
        cache_txt = f"{kt['cache_mb']} MB" if kt.get("cache_mb") is not None else "默认"
        mode_txt = str(kt["buffer_mode"]) if kt.get("buffer_mode") is not None else "默认"
        lines.extend(
            [
                "",
                "[4] Kodi 播放缓冲与超时只读体检（不自动修改用户配置）",
                f"  curlclienttimeout : {curl_txt} | filecache: {cache_txt} | buffermode: {mode_txt}",
            ]
        )
        if kt.get("recommendations"):
            for rec in kt["recommendations"]:
                lines.append(f"  [建议] {rec}")
        else:
            lines.append("  状态: 当前播放缓存与超时配置合理")
    return "\n".join(lines)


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


def safe_clear_rollback(rollback_dir: str | Path) -> tuple[bool, int]:
    """Delete files inside addon `rollback/` directory after explicit user confirmation."""
    p = Path(rollback_dir)
    if not p.is_dir():
        return False, 0
    bytes_before, _ = _dir_size_and_count(p)
    shutil.rmtree(p, ignore_errors=True)
    bytes_after, files_after = _dir_size_and_count(p) if p.exists() else (0, 0)
    freed = max(0, bytes_before - bytes_after)
    removed_all = (not p.exists()) or (files_after == 0 and bytes_after == 0)
    return removed_all, freed


def build_menu_entries(report: dict[str, Any]) -> list[str]:
    """Build theme-neutral plain-text menu entries for native Kodi Dialog.select."""
    st = report.get("storage", {})
    edb = report.get("emby_db", {})
    total_b = (
        int(st.get("video_db_bytes", 0))
        + int(st.get("emby_db_bytes", 0))
        + int(st.get("textures_db_bytes", 0))
        + int(st.get("thumbnails_bytes", 0))
        + int(st.get("temp_bytes", 0))
        + int(st.get("rollback_bytes", 0))
    )
    missing = int(edb.get("items_missing_videostreams", 0))
    rb_b = int(st.get("rollback_bytes", 0))
    rb_cnt = int(st.get("rollback_files", 0))
    idx_cur = int(edb.get("ce_indexes_present", 0))
    idx_exp = int(edb.get("ce_indexes_expected", 0))

    issues = (1 if missing > 0 else 0) + (1 if rb_b > 0 else 0) + (1 if idx_exp > 0 and idx_cur < idx_exp else 0)
    summary_tag = f"{issues} 项可优化" if issues else "全部健康"
    heal_tag = f"当前 {missing} 条缺流" if missing > 0 else "流信息完整"
    rb_tag = f"{_fmt_mb(rb_b)} · {rb_cnt} 文件" if rb_cnt > 0 else "已清空"

    return [
        f"查看健康体检报告（{summary_tag} · {_fmt_mb(total_b)}）",
        f"批量补齐已播 STRM 缺流信息（{heal_tag}）",
        f"清理旧插件备份 rollback/（{rb_tag}）",
        f"核对 / 补建 Emby 增量覆盖索引（{idx_cur} / {idx_exp}）",
    ]


def build_dashboard_data(report: dict[str, Any]) -> dict[str, Any]:
    """Build structured 3-page x 2x2 card data for YoEmbyHealthDashboard."""
    st = report.get("storage", {})
    edb = report.get("emby_db", {})
    vdb = report.get("video_db", {})
    rt = report.get("runtime_stats", {})
    cfg = report.get("config", {})

    policy_map = {"prefer_local": "优先本地存储", "prefer_resolution": "优先最高分辨率", "upstream": "插件默认"}
    policy_zh = policy_map.get(str(cfg.get("ce_multiversion_policy", "prefer_local")), "优先本地存储")
    ce_enabled = bool(cfg.get("ce_enabled", True))

    vid_b = int(st.get("video_db_bytes", 0))
    emby_b = int(st.get("emby_db_bytes", 0))
    tex_b = int(st.get("textures_db_bytes", 0))
    db_total_b = vid_b + emby_b + tex_b
    thumbs_b = int(st.get("thumbnails_bytes", 0))
    thumbs_files = int(st.get("thumbnails_files", 0))
    orphan_files = int(st.get("orphan_thumbs_files", 0))
    orphan_b = int(st.get("orphan_thumbs_bytes", 0))
    has_orphan_thumbs = orphan_files > 0
    temp_b = int(st.get("temp_bytes", 0))
    temp_files = int(st.get("temp_files", 0))
    rb_b = int(st.get("rollback_bytes", 0))
    rb_files = int(st.get("rollback_files", 0))
    total_b = db_total_b + thumbs_b + temp_b + rb_b
    denom = float(total_b) if total_b > 0 else 1.0

    idx_cur = int(edb.get("ce_indexes_present", 0))
    idx_exp = int(edb.get("ce_indexes_expected", 0))
    idx_ok = idx_exp > 0 and idx_cur >= idx_exp
    idx_label = f"{idx_cur} / {idx_exp}" if idx_exp > 0 else "未检测"
    idx_pct = round(idx_cur * 100.0 / idx_exp, 1) if idx_exp > 0 else 0.0

    ms_total = int(edb.get("mediasources_total", 0))
    ms_http = int(edb.get("mediasources_http", 0))
    ms_smb = int(edb.get("mediasources_smb", 0))
    strm_pct = round(ms_http * 100.0 / ms_total, 1) if ms_total > 0 else 0.0
    kt = report.get("kodi_tuning") or {}
    kt_warnings = list(kt.get("warnings") or [])
    has_tuning_warn = len(kt_warnings) > 0

    missing = int(edb.get("items_missing_videostreams", 0))
    healable = int(edb.get("items_healable_local", 0))
    missing_pct = (
        min(100.0, round(missing * 100.0 / max(1, ms_http or ms_total), 1))
        if missing > 0
        else 0.0
    )

    mv_tot = int(vdb.get("movies_total", 0))
    mv_miss = int(vdb.get("movies_missing_streams", 0))
    ep_tot = int(vdb.get("episodes_total", 0))
    ep_miss = int(vdb.get("episodes_missing_streams", 0))
    avdv = bool(vdb.get("avdvplus_columns", False))
    dv_cnt = int(vdb.get("dv_profile_populated", 0))
    audio_cnt = int(vdb.get("audio_profile_populated", 0))
    badge_cand = int(vdb.get("avdvplus_backfill_candidates", 0))
    has_badge_backfill = ce_enabled and avdv and badge_cand > 0

    has_rollback = rb_files > 0 or rb_b > 0
    optimizable = (
        (1 if healable > 0 else 0)
        + (1 if has_rollback else 0)
        + (1 if has_orphan_thumbs else 0)
        + (1 if has_badge_backfill else 0)
        + (1 if idx_exp > 0 and idx_cur < idx_exp else 0)
    )

    idx_summary = f"增量索引 {idx_label} 健康" if idx_ok else (f"增量索引 {idx_label}" if idx_exp > 0 else "索引未检测")
    opt_summary = f"{optimizable} 项可优化" if optimizable > 0 else "全部健康"
    summary = f"总存储 {_fmt_mb(total_b)} · {idx_summary} · {opt_summary}"

    thumbs_pct = thumbs_b * 100.0 / denom
    db_pct = db_total_b * 100.0 / denom
    temp_pct = temp_b * 100.0 / denom
    rb_pct = rb_b * 100.0 / denom

    storage_cards = [
        {
            "title": "Thumbnails 缩略图缓存",
            "value": _fmt_mb(thumbs_b),
            "detail": (
                f"{thumbs_files:,} 文件 · 含 {orphan_files:,} 个孤儿图 ({_fmt_mb(orphan_b)})"
                if has_orphan_thumbs
                else f"{thumbs_files:,} 个文件 · 占总存储 {thumbs_pct:.1f}%"
            ),
            "badge": "可瘦身" if has_orphan_thumbs else "正常缓存",
            "tone": "warn" if has_orphan_thumbs else "info",
            "percent": max(10.0, thumbs_pct) if thumbs_b > 0 else 0,
            "action_id": "clean_orphan_thumbs" if has_orphan_thumbs else "",
            "action_label": "按确定：清理无引用孤儿缩略图 ›" if has_orphan_thumbs else "",
        },
        {
            "title": "Kodi & Emby 数据库",
            "value": _fmt_mb(db_total_b),
            "detail": f"MyVideos {_fmt_mb(vid_b)} · Emby {_fmt_mb(emby_b)} · Textures {_fmt_mb(tex_b)}",
            "badge": "结构健康",
            "tone": "ok",
            "percent": max(10.0, db_pct) if db_total_b > 0 else 0,
        },
        {
            "title": "addon temp/ 临时缓存",
            "value": _fmt_mb(temp_b),
            "detail": f"{temp_files:,} 个临时文件 · 运行期缓存",
            "badge": "正常",
            "tone": "info",
            "percent": max(10.0, temp_pct) if temp_b > 0 else 0,
        },
        {
            "title": "rollback/ 旧插件备份",
            "value": _fmt_mb(rb_b),
            "detail": f"{rb_files:,} 个历史文件 · 可安全清理" if has_rollback else "目录已清空 · 零冗余占用",
            "badge": "可优化" if has_rollback else "已清空",
            "tone": "warn" if has_rollback else "ok",
            "percent": max(10.0, rb_pct) if rb_b > 0 else 0,
            "action_id": "clean_rollback" if has_rollback else "",
            "action_label": "按确定：清理旧插件备份 ›" if has_rollback else "",
        },
    ]

    if healable > 0:
        missing_detail = f"本机可回填 {healable:,} 条 · 其余播后自动自愈"
        missing_badge = f"可回填 {healable}"
        missing_tone = "warn"
        missing_card_pct = max(20.0, missing_pct)
        missing_action_id = "fix_missing_streams"
        missing_action_label = "按确定：回填已播 STRM 流信息 ›"
    elif missing > 0:
        missing_detail = (
            f"电影 {mv_miss}/{mv_tot} · 剧集 {ep_miss}/{ep_tot} · 均未播过，播后自愈"
            if (mv_tot > 0 or ep_tot > 0)
            else "均未在本机播过（可回填 0 条）· 播后自动自愈"
        )
        missing_badge = "待播后自愈"
        missing_tone = "info"
        missing_card_pct = max(10.0, missing_pct)
        missing_action_id = ""
        missing_action_label = ""
    else:
        missing_detail = "全部条目流信息完整"
        missing_badge = "完整"
        missing_tone = "ok"
        missing_card_pct = 100
        missing_action_id = ""
        missing_action_label = ""
    if has_badge_backfill:
        opt_detail = f"待补存量徽标 {badge_cand:,} 条 · 已有 DV {dv_cnt} / 音频 {audio_cnt}"
        opt_badge = f"待补 {badge_cand}"
        opt_tone = "warn"
        opt_action_id = "backfill_avdvplus_badges"
        opt_action_label = "按确定：一键增量补全存量徽标 ›"
    else:
        opt_detail = (
            f"策略：{policy_zh} · avdvplus {'就绪' if avdv else '未检测'} (DV {dv_cnt} / 音频 {audio_cnt})"
            if vdb
            else f"多版本选源策略：{policy_zh}"
        )
        opt_badge = "运行中" if ce_enabled else "未开启"
        opt_tone = "ok" if ce_enabled else "warn"
        opt_action_id = "backfill_avdvplus_badges" if (ce_enabled and avdv) else ""
        opt_action_label = "按确定：深度扫描存量徽标 ›" if (ce_enabled and avdv) else ""

    library_cards = [
        {
            "title": "Emby 增量覆盖索引",
            "value": idx_label,
            "detail": "所有媒体库索引覆盖正常" if idx_ok else "建议核对并补建增量索引",
            "badge": "完全健康" if idx_ok else "待核对",
            "tone": "ok" if idx_ok else "warn",
            "percent": idx_pct,
            "action_id": "rebuild_index",
            "action_label": "按确定：核对 / 补建索引 ›",
        },
        {
            "title": f"媒体源分布（总 {ms_total:,}）",
            "value": f"{strm_pct:.1f}% STRM" if ms_total > 0 else "0 条",
            "detail": (
                f"HTTP {ms_http:,} / SMB {ms_smb:,} · 提示：{'；'.join(kt_warnings)}"
                if has_tuning_warn
                else f"HTTP STRM {ms_http:,} 条 · 本地/SMB {ms_smb:,} 条"
            ),
            "badge": "缓冲可调优" if has_tuning_warn else policy_zh,
            "tone": "warn" if has_tuning_warn else "info",
            "percent": strm_pct,
        },
        {
            "title": "Emby 缺流条目",
            "value": f"{missing:,} 条",
            "detail": missing_detail,
            "badge": missing_badge,
            "tone": missing_tone,
            "percent": missing_card_pct,
            "action_id": missing_action_id,
            "action_label": missing_action_label,
        },
        {
            "title": "CoreELEC 优化与徽标",
            "value": "开启" if ce_enabled else "已关闭",
            "detail": opt_detail,
            "badge": opt_badge,
            "tone": opt_tone,
            "percent": 75 if has_badge_backfill else (100 if ce_enabled else 10),
            "action_id": opt_action_id,
            "action_label": opt_action_label,
        },
    ]

    healed_sess = int(rt.get("strm_healed_session", 0))
    fp_skip = int(rt.get("fingerprint_skipped", 0))
    w_coal = int(rt.get("widget_refreshes_coalesced", 0))

    if healable > 0:
        heal_card_value = f"{healable:,} 条可回填"
        heal_card_detail = f"总缺流 {missing:,} 条 · 仅回填本机已播条目"
        heal_card_badge = "推荐执行"
        heal_card_tone = "warn"
        heal_card_pct = 70
        heal_card_action_label = "按确定：立即回填已播条目 ›"
    elif missing > 0:
        heal_card_value = "暂无可回填"
        heal_card_detail = f"未播缺流 {missing:,} 条 · 点播后自动自愈（已自愈 {healed_sess}）"
        heal_card_badge = "播后自愈"
        heal_card_tone = "info"
        heal_card_pct = 100
        heal_card_action_label = "按确定：重新扫描本机已播记录 ›"
    else:
        heal_card_value = "无需补齐"
        heal_card_detail = f"全部条目流信息完整（本次已自愈 {healed_sess} 条）"
        heal_card_badge = "已完成"
        heal_card_tone = "ok"
        heal_card_pct = 100
        heal_card_action_label = "按确定：再次核对本机记录 ›"

    if not has_rollback and has_orphan_thumbs:
        cleanup_card = {
            "title": "维护 2 · 清理孤儿缩略图",
            "value": f"释放 {_fmt_mb(orphan_b)}",
            "detail": f"仅移除 Textures13.db 无引用的 {orphan_files:,} 个孤儿文件",
            "badge": "安全瘦身",
            "tone": "warn",
            "percent": 30,
            "action_id": "clean_orphan_thumbs",
            "action_label": "按确定：立即清理孤儿缩略图 ›",
        }
    else:
        cleanup_card = {
            "title": "维护 2 · 清理 rollback/ 备份",
            "value": f"释放 {_fmt_mb(rb_b)}" if has_rollback else "无需清理",
            "detail": (
                f"安全移除 {rb_files:,} 个旧插件历史文件"
                if has_rollback
                else "rollback/ 与孤儿缩略图均已清空"
            ),
            "badge": "安全清理" if has_rollback else "已清空",
            "tone": "warn" if has_rollback else "ok",
            "percent": 30 if has_rollback else 100,
            "action_id": "clean_rollback",
            "action_label": "按确定：立即清理备份 ›",
        }

    if healable == 0 and has_badge_backfill:
        maint_card_1 = {
            "title": "维护 1 · 增量补全 avdvplus 徽标",
            "value": f"待补 {badge_cand:,} 条",
            "detail": f"原地补写老库 DV / Atmos / DTS:X 徽标 · 无需全库重扫",
            "badge": "推荐执行",
            "tone": "warn",
            "percent": 70,
            "action_id": "backfill_avdvplus_badges",
            "action_label": "按确定：一键增量补全存量徽标 ›",
        }
    else:
        maint_card_1 = {
            "title": "维护 1 · 批量补齐 STRM 缺流",
            "value": heal_card_value,
            "detail": heal_card_detail,
            "badge": heal_card_badge,
            "tone": heal_card_tone,
            "percent": heal_card_pct,
            "action_id": "fix_missing_streams",
            "action_label": heal_card_action_label,
        }

    action_cards = [
        maint_card_1,
        cleanup_card,
        {
            "title": "维护 3 · 核对 / 补建增量索引",
            "value": idx_label,
            "detail": "检查并修复 Emby 增量同步覆盖索引",
            "badge": "健康" if idx_ok else "需核对",
            "tone": "ok" if idx_ok else "warn",
            "percent": idx_pct if idx_exp > 0 else 100,
            "action_id": "rebuild_index",
            "action_label": "按确定：立即核对索引 ›",
        },
        {
            "title": "维护 4 · 查看完整原始体检文本",
            "value": "原始报告",
            "detail": f"含会话统计（跳过重写 {fp_skip} 次 · 合并刷新 {w_coal} 次）",
            "badge": "诊断详情",
            "tone": "info",
            "percent": 100,
            "action_id": "raw_report",
            "action_label": "按确定：打开文本阅读器 ›",
        },
    ]

    return {
        "title": yoemby_health_dashboard._tr(33955, "YoEmby 健康体检仪表盘"),
        "summary": summary,
        "pages": [
            {"title": yoemby_health_dashboard._tr(33956, "1. 存储分布"), "cards": storage_cards},
            {"title": yoemby_health_dashboard._tr(33957, "2. 媒体库与流信息"), "cards": library_cards},
            {"title": yoemby_health_dashboard._tr(33958, "3. 维护与一键修复"), "cards": action_cards},
        ],
    }


def open_maintenance_menu(utils_mod: Any, dbio_mod: Any) -> None:
    """Open YoEmby 3-page Health Checkup Dashboard (auto-styled by YoPlayer glass override)."""
    import xbmc  # type: ignore
    import xbmcgui  # type: ignore
    import xbmcvfs  # type: ignore

    if getattr(utils_mod, "SystemShutdown", False):
        return

    server_id = utils_mod.EmbyServerIds[0] if utils_mod.EmbyServerIds else ""
    emby_db = utils_mod.DatabaseFiles.get(server_id, "") if server_id else ""
    video_db = utils_mod.DatabaseFiles.get("video", "")
    tex_db = utils_mod.DatabaseFiles.get("texture", "")
    temp_dir = xbmcvfs.translatePath(utils_mod.FolderEmbyTemp)
    rollback_dir = xbmcvfs.translatePath("special://profile/addon_data/plugin.service.emby-next-gen/rollback/")
    thumbs_dir = xbmcvfs.translatePath(utils_mod.FolderUserdataThumbnails)
    adv_xml = xbmcvfs.translatePath("special://profile/advancedsettings.xml")
    gui_xml = xbmcvfs.translatePath("special://profile/guisettings.xml")

    addon_path = ""
    if hasattr(utils_mod, "CustomDialogParameters") and utils_mod.CustomDialogParameters:
        addon_path = str(utils_mod.CustomDialogParameters[0])
    elif hasattr(utils_mod, "Addon"):
        addon_path = str(utils_mod.Addon.getAddonInfo("path"))
    else:
        import xbmcaddon  # type: ignore

        addon_path = str(xbmcaddon.Addon("plugin.service.emby-next-gen").getAddonInfo("path"))

    dlg = xbmcgui.Dialog()

    def _collect_bundle() -> tuple[dict[str, Any], str]:
        snap = collect_health_report(
            emby_db, video_db, tex_db, temp_dir, rollback_dir, thumbs_dir, adv_xml, gui_xml
        )
        return build_dashboard_data(snap), format_health_report(snap)

    def _run_fix_missing_streams() -> None:
        if not server_id:
            dlg.ok("YoEmby 维护", "未连接 Emby 服务器，请先在「连接」页登录后重试。")
            return
        prog = xbmcgui.DialogProgressBG()
        prog.create("YoEmby", "正在批量回填已播 STRM 缺流信息…")
        sqls: dict[str, Any] = {}
        vid_ro = None
        healed = 0
        try:
            prog.update(30)
            vid_ro = dbio_mod.DBOpenRO("video", "ce_batch_heal")
            dbio_mod.DBOpenRW(server_id, "ce_batch_heal", sqls)
            prog.update(70)
            healed = batch_heal_from_kodi_db(sqls["emby"].cursor, vid_ro.cursor)
            prog.update(100)
        finally:
            prog.close()
            if vid_ro is not None:
                dbio_mod.DBCloseRO("video", "ce_batch_heal")
            if sqls.get("emby") is not None:
                dbio_mod.DBCloseRW(server_id, "ce_batch_heal", sqls)
        if healed > 0:
            dlg.ok("YoEmby 维护完成", f"本次共从 Kodi 数据库补齐 {healed} 条已播 STRM 流信息。")
        else:
            dlg.ok(
                "YoEmby 维护提示",
                "当前没有可从本机回填的已播 STRM 条目（0 条）。\n"
                "其余缺流影片均未在本机播放过，点播一次后会自动自愈补齐，\n"
                "或在 Emby 服务端刷新对应媒体库元数据后同步。",
            )

    def _run_clean_rollback() -> None:
        rb_sz, rb_cnt = _dir_size_and_count(rollback_dir)
        if rb_cnt == 0 and rb_sz == 0:
            dlg.ok("YoEmby 维护", "rollback/ 目录当前已为空，无需清理。")
            return
        if dlg.yesno(
            "YoEmby 清理确认",
            f"确定删除 rollback/ 目录下 {rb_cnt} 个旧插件备份文件（共 {_fmt_mb(rb_sz)}）吗？\n不会影响当前插件、配置或媒体库。",
        ):
            _, freed = safe_clear_rollback(rollback_dir)
            dlg.ok("YoEmby 清理完成", f"已清理 rollback/，释放 {_fmt_mb(freed)}。")

    def _run_clean_orphan_thumbs() -> None:
        scan_ok, orphans, orphan_b = find_orphan_thumbnails(tex_db, thumbs_dir)
        if not scan_ok:
            dlg.ok("YoEmby 维护", "未能读取 Textures13.db，为确保安全已跳过孤儿缩略图清理。")
            return
        if not orphans:
            dlg.ok("YoEmby 维护", "未发现无引用的孤儿缩略图文件，无需清理。")
            return
        if dlg.yesno(
            "YoEmby 孤儿缩略图清理确认",
            f"检测到 {len(orphans):,} 个 Textures13.db 当前无引用的孤儿缩略图（共 {_fmt_mb(orphan_b)}）。\n"
            "仅清理 1 小时前生成的无主缓存，请确认此时未在运行批量图片预缓存。确定清理吗？",
        ):
            prog = xbmcgui.DialogProgressBG()
            prog.create("YoEmby", "正在清理无引用孤儿缩略图…")
            try:
                prog.update(50)
                _, deleted, freed = safe_clear_orphan_thumbnails(tex_db, thumbs_dir)
                prog.update(100)
            finally:
                prog.close()
            dlg.ok("YoEmby 清理完成", f"已清理 {deleted:,} 个孤儿缩略图，释放 {_fmt_mb(freed)}。")

    def _run_backfill_avdvplus_badges() -> None:
        if not server_id or server_id not in getattr(utils_mod, "EmbyServers", {}):
            dlg.ok("YoEmby 维护", "未连接 Emby 服务器，请先在「连接」页登录后重试。")
            return
        if not config.is_enabled("ce_avdvplus_badges"):
            dlg.ok("YoEmby 维护", "「avdvplus 徽标」功能当前未开启，请在「YoEmby 优化」中启用后重试。")
            return

        vid_ro = None
        emby_ro = None
        candidates: list[tuple[str, int, str]] = []
        broad_mode = False
        try:
            vid_ro = dbio_mod.DBOpenRO("video", "ce_avdv_scan")
            if not stream_meta.has_avdvplus_streamdetails_columns(vid_ro.cursor):
                dlg.ok("YoEmby 维护", "当前 Kodi 视频数据库未检测到 avdvplus 扩展列，无需补全。")
                return
            emby_ro = dbio_mod.DBOpenRO(server_id, "ce_avdv_scan")
            candidates = stream_meta.find_avdvplus_backfill_candidates(
                emby_ro.cursor, vid_ro.cursor, include_broad=False
            )
            if not candidates:
                broad_candidates = stream_meta.find_avdvplus_backfill_candidates(
                    emby_ro.cursor, vid_ro.cursor, include_broad=True
                )
                if not broad_candidates:
                    dlg.ok("YoEmby 维护", "所有存量影片的 avdvplus 徽标均已完整，无需补全。")
                    return
                if not dlg.yesno(
                    "YoEmby 深度扫描徽标",
                    f"必缺杜比视界/无损音轨徽标为 0 条。\n"
                    f"检测到 {len(broad_candidates):,} 条普通 HDR/EAC3/AAC 存量条目，是否深度扫描以查漏 HDR10+ / EAC3 Atmos？",
                ):
                    return
                candidates = broad_candidates
                broad_mode = True
        finally:
            if vid_ro is not None:
                dbio_mod.DBCloseRO("video", "ce_avdv_scan")
            if emby_ro is not None:
                dbio_mod.DBCloseRO(server_id, "ce_avdv_scan")

        if not broad_mode:
            if not dlg.yesno(
                "YoEmby 增量补全徽标",
                f"检测到 {len(candidates):,} 条老库影片缺少 avdvplus 扩展徽标（DV Profile / Atmos / DTS:X）。\n"
                "将直接从 Emby 轻量拉取流信息并原地补全空列，不重扫全库、不覆盖已有徽标。是否立即执行？",
            ):
                return

        emby_server = utils_mod.EmbyServers[server_id]

        def _fetch_batch(ids: list[str]) -> list[dict[str, Any]] | None:
            params = {
                "Ids": ",".join(ids),
                "Fields": "MediaSources,MediaStreams",
                "EnableUserData": False,
                "EnableImages": False,
            }
            status_code, _, payload = emby_server.API.http.request("GET", "Items", params, {}, False, "", None, "")
            if status_code != 200 or not isinstance(payload, dict) or not isinstance(payload.get("Items"), list):
                return None
            return payload["Items"]

        def _apply_batch(matched: list[tuple[int, dict[str, Any], str]]) -> int:
            sqls: dict[str, Any] = {}
            updated_chunk = 0
            try:
                dbio_mod.DBOpenRW("video", "ce_avdv_backfill", sqls)
                video_sql = sqls.get("video")
                if video_sql is not None:
                    for kodi_file_id, item, file_hint in matched:
                        if stream_meta.apply_avdvplus_badges_from_item(
                            video_sql.cursor, kodi_file_id, item, file_hint=file_hint
                        ):
                            updated_chunk += 1
            finally:
                if sqls.get("video") is not None:
                    dbio_mod.DBCloseRW("video", "ce_avdv_backfill", sqls)
            return updated_chunk

        prog = xbmcgui.DialogProgressBG()
        prog.create("YoEmby", f"正在增量补全 avdvplus 徽标（0 / {len(candidates)}）…")
        try:
            def _on_progress(done: int, total: int, upd: int) -> bool:
                pct = min(100, int(done * 100 / max(1, total)))
                prog.update(pct, "YoEmby", f"补全 avdvplus 徽标：{done} / {total}（已更新 {upd}）")
                return not getattr(utils_mod, "SystemShutdown", False)

            res = stream_meta.backfill_avdvplus_badges(
                candidates,
                fetch_items_fn=_fetch_batch,
                apply_batch_fn=_apply_batch,
                batch_size=100,
                progress_cb=_on_progress,
            )
        finally:
            prog.close()

        summary_parts = [
            f"拉取 {res['fetched']:,} / {res['candidates']:,} 条，成功补齐 {res['updated']:,} 条 avdvplus 扩展徽标"
        ]
        skipped_unchanged = max(0, res["fetched"] - res["updated"])
        if skipped_unchanged > 0:
            summary_parts.append(f"另有 {skipped_unchanged:,} 条无新增可补字段（Emby 服务端无流/Profile 或多版本未唯一匹配）")
        if res["failed"] > 0:
            summary_parts.append(f"网络/接口失败 {res['failed']:,} 条")
        if res["missing"] > 0:
            summary_parts.append(f"服务端未返回 {res['missing']:,} 条")
        if res["cancelled"]:
            summary_parts.append("已提前中止")
        dlg.ok("YoEmby 徽标补全结果", "；".join(summary_parts) + "。")

    def _run_rebuild_index() -> None:
        if not server_id:
            dlg.ok("YoEmby 维护", "未连接 Emby 服务器，请先在「连接」页登录后重试。")
            return
        sqls: dict[str, Any] = {}
        created = 0
        try:
            dbio_mod.DBOpenRW(server_id, "ce_index_check", sqls)
            created = db_opt.ensure_emby_indexes(sqls["emby"].cursor, True)
        finally:
            if sqls.get("emby") is not None:
                dbio_mod.DBCloseRW(server_id, "ce_index_check", sqls)
        dlg.ok("YoEmby 索引核对", f"增量覆盖索引核对完成，本次新增 {created} 个索引。")

    reopen_settings = bool(xbmc.getCondVisibility("Window.IsActive(addonsettings)"))
    if reopen_settings:
        xbmc.executebuiltin("Dialog.Close(addonsettings)")
        xbmc.sleep(150)

    try:
        report_data, raw_text = _collect_bundle()
        yoemby_health_dashboard.open_health_dashboard(
            addon_path=addon_path,
            report_data=report_data,
            raw_text=raw_text,
            actions={
                "fix_missing_streams": _run_fix_missing_streams,
                "clean_rollback": _run_clean_rollback,
                "clean_orphan_thumbs": _run_clean_orphan_thumbs,
                "backfill_avdvplus_badges": _run_backfill_avdvplus_badges,
                "rebuild_index": _run_rebuild_index,
                "refresh": _collect_bundle,
            },
        )
    finally:
        if reopen_settings and not getattr(utils_mod, "SystemShutdown", False):
            xbmc.executebuiltin("Addon.OpenSettings(plugin.service.emby-next-gen)")
