"""Storage, filesystem, Textures13.db orphan thumbnail & Kodi playback config helpers.

All scans are strictly read-only (`?mode=ro`). Destructive cleanup helpers
(`safe_clear_rollback`, `safe_clear_orphan_thumbnails`) are invoked only after
explicit interactive user confirmation.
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

from . import i18n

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


def inspect_kodi_playback_tuning(
    advancedsettings_path: str | Path = "",
    guisettings_path: str | Path = "",
) -> dict[str, Any]:
    """Read-only inspection of Kodi 21 STRM network timeout and filecache settings.

    Strictly read-only (never modifies user configuration). On Kodi 21 (CoreELEC 21.3),
    effective cache settings live in `guisettings.xml` (`filecache.*`); legacy `<cache>`
    tags in `advancedsettings.xml` are ignored by Kodi 21 and reported only as legacy hints.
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
        warnings.append(
            i18n.pick(f"curlclienttimeout={curl_t}s 偏短", f"curlclienttimeout={curl_t}s is low")
        )
        recs.append(
            i18n.pick(
                "建议在 advancedsettings.xml 将 curlclienttimeout 调至 15~30s（减少网盘 STRM 302 起播超时）",
                "Raise curlclienttimeout to 15-30s in advancedsettings.xml to prevent cloud STRM 302 timeouts",
            )
        )
    if bmode == 3:
        warnings.append(i18n.pick("filecache 已禁用 (mode=3)", "filecache disabled (mode=3)"))
        recs.append(
            i18n.pick(
                "建议在 Kodi 设置 → 服务 → 缓存 中启用缓存（推荐缓冲模式：所有远程文件系统或所有文件）",
                "Enable cache under Kodi Settings -> Services -> Caching (remote filesystems or all files)",
            )
        )
    elif cache_mb is not None and 0 < cache_mb < 128:
        warnings.append(
            i18n.pick(f"filecache={cache_mb}MB 偏保守", f"filecache={cache_mb}MB is conservative")
        )
        recs.append(
            i18n.pick(
                "建议在 Kodi 设置 → 服务 → 缓存 中将内存大小调至 128~256 MB（改善 4K 高码率拖动与起播）",
                "Increase cache memory size to 128-256 MB under Kodi Settings -> Services -> Caching for 4K seeking",
            )
        )
    if result["legacy_cache_ignored"]:
        recs.append(
            i18n.pick(
                "检测到 advancedsettings.xml 含旧版 <cache> 标签（Kodi 21 已忽略，请以 Kodi 设置 → 服务 → 缓存 为准）",
                "Legacy <cache> tag found in advancedsettings.xml (ignored by Kodi 21; use Settings -> Services -> Caching)",
            )
        )

    result["warnings"] = warnings
    result["recommendations"] = recs
    return result


def _scan_orphan_thumbnails_with_refs(
    textures_db_path: str | Path,
    thumbnails_dir: str | Path,
    min_age_sec: float = _DEFAULT_ORPHAN_MIN_AGE_SEC,
) -> tuple[bool, list[Path], int, set[str]]:
    if not textures_db_path or not thumbnails_dir:
        return False, [], 0, set()
    tex_path = Path(textures_db_path)
    thumb_root = Path(thumbnails_dir)
    if not tex_path.is_file() or not thumb_root.is_dir():
        return False, [], 0, set()

    ref_ok, referenced = _load_referenced_textures(tex_path)
    if not ref_ok:
        return False, [], 0, set()

    cutoff = time.time() - max(0.0, float(min_age_sec))
    orphans: list[Path] = []
    orphan_bytes = 0
    try:
        subentries = list(os.scandir(thumb_root))
    except OSError:
        return False, [], 0, set()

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

    return True, orphans, orphan_bytes, referenced


def find_orphan_thumbnails(
    textures_db_path: str | Path,
    thumbnails_dir: str | Path,
    min_age_sec: float = _DEFAULT_ORPHAN_MIN_AGE_SEC,
) -> tuple[bool, list[Path], int]:
    """Read-only scan for orphaned thumbnail files under `[0-9a-f]/` not referenced in Textures13.db."""
    scan_ok, orphans, orphan_bytes, _refs = _scan_orphan_thumbnails_with_refs(
        textures_db_path, thumbnails_dir, min_age_sec=min_age_sec
    )
    return scan_ok, orphans, orphan_bytes


def safe_clear_orphan_thumbnails(
    textures_db_path: str | Path,
    thumbnails_dir: str | Path,
    min_age_sec: float = _DEFAULT_ORPHAN_MIN_AGE_SEC,
) -> tuple[bool, int, int]:
    """Re-scan and delete only verified orphan thumbnails after explicit user confirmation.

    Reuses the initial Textures13.db snapshot (avoiding duplicate DB reads) and reloads
    only if the DB or its `-wal` sidecar changes mid-cleanup.
    """
    tex_path = Path(textures_db_path)
    thumb_root = Path(thumbnails_dir)
    if not tex_path.is_file() or not thumb_root.is_dir() or thumb_root.is_symlink():
        return False, 0, 0

    try:
        db_stamp_before = _db_change_stamp(tex_path)
    except OSError:
        return False, 0, 0

    scan_ok, orphans, _bytes, referenced = _scan_orphan_thumbnails_with_refs(
        tex_path, thumb_root, min_age_sec=min_age_sec
    )
    if not scan_ok:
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


def inspect_addon_auto_update_risk(
    addon_db_path: str | Path = "",
    addon_id: str = "plugin.service.emby-next-gen",
) -> dict[str, Any]:
    """Read-only check of Kodi `Addons33.db` for upstream Emby repo auto-update overwrite risk.

    Because YoEmby locks `id="plugin.service.emby-next-gen"` and `version="12.4.24"` to stay
    compatible with YoPlayer, an enabled upstream repository (e.g. `repository.emby.kodi`)
    can auto-upgrade YoEmby to upstream `12.5.x` and trigger a forced database reset unless
    auto-updates are disabled for this addon (`updateRule == 1`) or the repo is removed.
    """
    p = i18n.pick
    result: dict[str, Any] = {
        "detected": False,
        "risk": False,
        "upstream_repos": [],
        "addon_origin": "",
        "auto_update_disabled": False,
        "warning": "",
        "recommendation": "",
    }
    if not addon_db_path or not os.path.isfile(addon_db_path):
        return result

    con = None
    try:
        con = _connect_ro(addon_db_path)
        cur = con.cursor()
        tables = {
            str(r[0]).lower()
            for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if r and r[0]
        }
        if "installed" not in tables:
            return result

        result["detected"] = True
        enabled_repos: set[str] = set()

        for (rid,) in cur.execute(
            "SELECT addonID FROM installed WHERE enabled = 1 "
            "AND (LOWER(addonID) LIKE 'repository.emby%' OR LOWER(addonID) LIKE 'repository.e4kng%')"
        ).fetchall():
            if rid:
                enabled_repos.add(str(rid))

        if {"addons", "addonlinkrepo", "repo"} <= tables:
            for (rid,) in cur.execute(
                "SELECT DISTINCT r.addonID FROM addons a "
                "JOIN addonlinkrepo al ON al.idAddon = a.id "
                "JOIN repo r ON r.id = al.idRepo "
                "JOIN installed i ON i.addonID = r.addonID AND i.enabled = 1 "
                "WHERE a.addonID = ?",
                (addon_id,),
            ).fetchall():
                if rid:
                    enabled_repos.add(str(rid))

        origin_row = cur.execute(
            "SELECT origin FROM installed WHERE addonID = ? ORDER BY id DESC LIMIT 1",
            (addon_id,),
        ).fetchone()
        if origin_row and origin_row[0]:
            result["addon_origin"] = str(origin_row[0])

        if "update_rules" in tables:
            rule_rows = cur.execute(
                "SELECT updateRule FROM update_rules WHERE addonID = ?",
                (addon_id,),
            ).fetchall()
            result["auto_update_disabled"] = any(
                _safe_int_text(r[0]) == 1 for r in rule_rows if r
            )

        repos_sorted = sorted(enabled_repos)
        result["upstream_repos"] = repos_sorted
        origin_low = result["addon_origin"].strip().lower()
        matching_repos = [r for r in repos_sorted if origin_low and r.lower() == origin_low]
        if matching_repos and not result["auto_update_disabled"]:
            repo_txt = ", ".join(matching_repos)
            result["risk"] = True
            result["warning"] = p(
                f"已启用同源上游仓库 ({repo_txt}) 且未关闭自动更新",
                f"Origin repo enabled ({repo_txt}) without auto-update lock",
            )
            result["recommendation"] = p(
                f"检测到 YoEmby 来源仓库 {repo_txt} 处于启用状态且未关闭自动更新，Kodi 可能自动升至上游 12.5.x 覆盖 YoEmby 并触发清库；请在 Kodi 插件信息页关闭「自动更新」或卸载上游仓库。",
                f"Enabled origin repo ({repo_txt}) with auto-update allowed can overwrite YoEmby 12.4.24 with upstream 12.5.x and force a DB reset. Disable Auto-update on YoEmby's Add-on Info page or uninstall the upstream repo.",
            )
    except sqlite3.Error:
        return result
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    return result
