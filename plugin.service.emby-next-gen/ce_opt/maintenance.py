"""YoEmby CoreELEC health diagnostics facade & interactive maintenance controller.

Pure logic lives in focused sibling modules:
- `health_storage`: filesystem sizing, orphan thumbnail audit/cleanup & Kodi tuning check
- `health_collect`: read-only SQLite health snapshots (single & multi-server) & stream heal
- `health_views`: bilingual ZH/EN plain-text report & 3-page dashboard card builders
"""

from __future__ import annotations

import shutil  # Re-exported for backwards compatibility with legacy tests
from typing import Any

from . import (
    config,
    db_opt,
    health_collect,
    health_storage,
    health_views,
    i18n,
    stream_meta,
    yoemby_health_dashboard,
)
from .health_collect import batch_heal_from_kodi_db, collect_health_report
from .health_storage import (
    _connect_ro,
    _db_change_stamp,
    _dir_size_and_count,
    _file_size,
    _fmt_mb,
    _load_referenced_textures,
    _safe_int_text,
    find_orphan_thumbnails,
    inspect_kodi_playback_tuning,
    safe_clear_orphan_thumbnails,
    safe_clear_rollback,
)
from .health_views import build_dashboard_data, format_health_report

__all__ = [
    "batch_heal_from_kodi_db",
    "build_dashboard_data",
    "collect_health_report",
    "find_orphan_thumbnails",
    "format_health_report",
    "inspect_kodi_playback_tuning",
    "open_maintenance_menu",
    "safe_clear_orphan_thumbnails",
    "safe_clear_rollback",
]


def _resolve_server_ids(utils_mod: Any) -> list[str]:
    raw_ids = getattr(utils_mod, "EmbyServerIds", None) or ()
    return [str(sid) for sid in raw_ids if sid]


def open_maintenance_menu(utils_mod: Any, dbio_mod: Any) -> None:
    """Open YoEmby 3-page Health Checkup Dashboard (auto-styled by YoPlayer glass override)."""
    import xbmc  # type: ignore
    import xbmcgui  # type: ignore
    import xbmcvfs  # type: ignore

    if getattr(utils_mod, "SystemShutdown", False):
        return

    p = i18n.pick
    server_ids = _resolve_server_ids(utils_mod)
    db_files = getattr(utils_mod, "DatabaseFiles", None) or {}
    emby_dbs = [db_files[sid] for sid in server_ids if db_files.get(sid)]
    video_db = db_files.get("video", "")
    tex_db = db_files.get("texture", "")
    addon_db = db_files.get("addon", "")
    temp_dir = xbmcvfs.translatePath(utils_mod.FolderEmbyTemp)
    rollback_dir = xbmcvfs.translatePath("special://profile/addon_data/plugin.service.emby-next-gen/rollback/")
    thumbs_dir = xbmcvfs.translatePath(utils_mod.FolderUserdataThumbnails)
    adv_xml = xbmcvfs.translatePath("special://profile/advancedsettings.xml")
    gui_xml = xbmcvfs.translatePath("special://profile/guisettings.xml")

    if hasattr(utils_mod, "CustomDialogParameters") and utils_mod.CustomDialogParameters:
        addon_path = str(utils_mod.CustomDialogParameters[0])
    elif hasattr(utils_mod, "Addon"):
        addon_path = str(utils_mod.Addon.getAddonInfo("path"))
    else:
        import xbmcaddon  # type: ignore

        addon_path = str(xbmcaddon.Addon("plugin.service.emby-next-gen").getAddonInfo("path"))

    dlg = xbmcgui.Dialog()
    title_maint = p("YoEmby 维护", "YoEmby Maintenance")

    def _collect_bundle() -> tuple[dict[str, Any], str]:
        snap = collect_health_report(
            emby_db_path=emby_dbs[0] if emby_dbs else "",
            video_db_path=video_db,
            textures_db_path=tex_db,
            temp_dir=temp_dir,
            rollback_dir=rollback_dir,
            thumbnails_dir=thumbs_dir,
            advancedsettings_path=adv_xml,
            guisettings_path=gui_xml,
            emby_db_paths=emby_dbs,
            addon_db_path=addon_db,
        )
        return build_dashboard_data(snap), format_health_report(snap)

    def _run_fix_missing_streams() -> None:
        if not server_ids:
            dlg.ok(
                title_maint,
                p("未连接 Emby 服务器，请先在「连接」页登录后重试。", "No Emby server connected. Sign in first."),
            )
            return
        prog = xbmcgui.DialogProgressBG()
        prog.create("YoEmby", p("正在批量回填已播 STRM 缺流信息…", "Backfilling played STRM stream metadata..."))
        vid_ro = None
        healed = 0
        try:
            vid_ro = dbio_mod.DBOpenRO("video", "ce_batch_heal")
            total_s = max(1, len(server_ids))
            for idx, sid in enumerate(server_ids):
                prog.update(int((idx + 0.5) * 100 / total_s))
                sqls: dict[str, Any] = {}
                try:
                    dbio_mod.DBOpenRW(sid, "ce_batch_heal", sqls)
                    if sqls.get("emby") is not None:
                        healed += batch_heal_from_kodi_db(sqls["emby"].cursor, vid_ro.cursor)
                finally:
                    if sqls.get("emby") is not None:
                        dbio_mod.DBCloseRW(sid, "ce_batch_heal", sqls)
            prog.update(100)
        except Exception as err:
            dlg.ok(title_maint, p(f"批量回填失败：{err}", f"Stream backfill failed: {err}"))
            return
        finally:
            prog.close()
            if vid_ro is not None:
                dbio_mod.DBCloseRO("video", "ce_batch_heal")
        if healed > 0:
            dlg.ok(
                p("YoEmby 维护完成", "YoEmby Maintenance Done"),
                p(
                    f"本次共从 Kodi 数据库补齐 {healed} 条已播 STRM 流信息。",
                    f"Backfilled stream metadata for {healed} played STRM item(s).",
                ),
            )
        else:
            dlg.ok(
                p("YoEmby 维护提示", "YoEmby Maintenance"),
                p(
                    "当前没有可从本机回填的已播 STRM 条目（0 条）。\n"
                    "其余缺流影片均未在本机播放过，点播一次后会自动自愈补齐，\n"
                    "或在 Emby 服务端刷新对应媒体库元数据后同步。",
                    "No locally played STRM items need backfill (0).\n"
                    "Unplayed items will self-heal automatically after playback.",
                ),
            )

    def _run_clean_rollback() -> None:
        rb_sz, rb_cnt = _dir_size_and_count(rollback_dir)
        if rb_cnt == 0 and rb_sz == 0:
            dlg.ok(title_maint, p("rollback/ 目录当前已为空，无需清理。", "rollback/ is already empty."))
            return
        if dlg.yesno(
            p("YoEmby 清理确认", "Confirm Cleanup"),
            p(
                f"确定删除 rollback/ 目录下 {rb_cnt} 个旧插件备份文件（共 {_fmt_mb(rb_sz)}）吗？\n不会影响当前插件、配置或媒体库。",
                f"Delete {rb_cnt} legacy backup files ({_fmt_mb(rb_sz)}) in rollback/?\nCurrent addon, settings and library are unaffected.",
            ),
        ):
            ok, freed = safe_clear_rollback(rollback_dir)
            if ok:
                dlg.ok(
                    p("YoEmby 清理完成", "Cleanup Complete"),
                    p(f"已清理 rollback/，释放 {_fmt_mb(freed)}。", f"Cleaned rollback/, freed {_fmt_mb(freed)}."),
                )
            else:
                dlg.ok(
                    title_maint,
                    p(
                        f"部分 rollback/ 文件未能删除（已释放 {_fmt_mb(freed)}），请检查文件权限后重试。",
                        f"Some rollback/ files could not be removed (freed {_fmt_mb(freed)}).",
                    ),
                )

    def _run_clean_orphan_thumbs() -> None:
        scan_ok, orphans, orphan_b = find_orphan_thumbnails(tex_db, thumbs_dir)
        if not scan_ok:
            dlg.ok(
                title_maint,
                p(
                    "未能读取 Textures13.db，为确保安全已跳过孤儿缩略图清理。",
                    "Could not read Textures13.db; skipped orphan cleanup for safety.",
                ),
            )
            return
        if not orphans:
            dlg.ok(title_maint, p("未发现无引用的孤儿缩略图文件，无需清理。", "No orphan thumbnails found."))
            return
        if dlg.yesno(
            p("YoEmby 孤儿缩略图清理确认", "Confirm Orphan Thumbnail Cleanup"),
            p(
                f"检测到 {len(orphans):,} 个 Textures13.db 当前无引用的孤儿缩略图（共 {_fmt_mb(orphan_b)}）。\n"
                "仅清理 1 小时前生成的无主缓存，请确认此时未在运行批量图片预缓存。确定清理吗？",
                f"Found {len(orphans):,} unreferenced thumbnails ({_fmt_mb(orphan_b)}).\n"
                "Only files older than 1 hour are removed. Make sure artwork caching is idle. Proceed?",
            ),
        ):
            prog = xbmcgui.DialogProgressBG()
            prog.create("YoEmby", p("正在清理无引用孤儿缩略图…", "Cleaning orphan thumbnails..."))
            try:
                prog.update(50)
                _, deleted, freed = safe_clear_orphan_thumbnails(tex_db, thumbs_dir)
                prog.update(100)
            finally:
                prog.close()
            dlg.ok(
                p("YoEmby 清理完成", "Cleanup Complete"),
                p(
                    f"已清理 {deleted:,} 个孤儿缩略图，释放 {_fmt_mb(freed)}。",
                    f"Removed {deleted:,} orphan thumbnails, freed {_fmt_mb(freed)}.",
                ),
            )

    def _run_backfill_avdvplus_badges() -> None:
        online_servers = getattr(utils_mod, "EmbyServers", {}) or {}
        active_sids = [sid for sid in server_ids if sid in online_servers]
        if not active_sids:
            dlg.ok(
                title_maint,
                p("未连接 Emby 服务器，请先在「连接」页登录后重试。", "No Emby server connected. Sign in first."),
            )
            return
        if not config.is_enabled("ce_avdvplus_badges"):
            dlg.ok(
                title_maint,
                p(
                    "「avdvplus 徽标」功能当前未开启，请在「YoEmby 优化」中启用后重试。",
                    "avdvplus badges are disabled. Enable them in YoEmby Optimization first.",
                ),
            )
            return

        vid_ro = None
        per_server_cands: list[tuple[str, list[tuple[str, int, str]]]] = []
        broad_mode = False
        try:
            vid_ro = dbio_mod.DBOpenRO("video", "ce_avdv_scan")
            if not stream_meta.has_avdvplus_streamdetails_columns(vid_ro.cursor):
                dlg.ok(
                    title_maint,
                    p(
                        "当前 Kodi 视频数据库未检测到 avdvplus 扩展列，无需补全。",
                        "No avdvplus extended columns detected in Kodi video DB.",
                    ),
                )
                return

            def _scan_all(include_broad: bool) -> list[tuple[str, list[tuple[str, int, str]]]]:
                found_list: list[tuple[str, list[tuple[str, int, str]]]] = []
                for sid in active_sids:
                    emby_ro = None
                    try:
                        emby_ro = dbio_mod.DBOpenRO(sid, "ce_avdv_scan")
                        cands = stream_meta.find_avdvplus_backfill_candidates(
                            emby_ro.cursor, vid_ro.cursor, include_broad=include_broad
                        )
                        if cands:
                            found_list.append((sid, cands))
                    finally:
                        if emby_ro is not None:
                            dbio_mod.DBCloseRO(sid, "ce_avdv_scan")
                return found_list

            per_server_cands = _scan_all(include_broad=False)
            total_cands = sum(len(c) for _, c in per_server_cands)
            if total_cands == 0:
                broad_list = _scan_all(include_broad=True)
                broad_total = sum(len(c) for _, c in broad_list)
                if broad_total == 0:
                    dlg.ok(
                        title_maint,
                        p(
                            "所有存量影片的 avdvplus 徽标均已完整，无需补全。",
                            "All legacy avdvplus badges are already populated.",
                        ),
                    )
                    return
                if not dlg.yesno(
                    p("YoEmby 深度扫描徽标", "Deep-Scan Legacy Badges"),
                    p(
                        f"必缺杜比视界/无损音轨徽标为 0 条。\n"
                        f"检测到 {broad_total:,} 条普通 HDR/EAC3/AAC 存量条目，是否深度扫描以查漏 HDR10+ / EAC3 Atmos？",
                        f"0 mandatory DV/lossless audio badges missing.\n"
                        f"Scan {broad_total:,} HDR/EAC3/AAC items for HDR10+ / EAC3 Atmos?",
                    ),
                ):
                    return
                per_server_cands = broad_list
                total_cands = broad_total
                broad_mode = True
        except Exception as err:
            dlg.ok(title_maint, p(f"扫描徽标失败：{err}", f"Badge scan failed: {err}"))
            return
        finally:
            if vid_ro is not None:
                dbio_mod.DBCloseRO("video", "ce_avdv_scan")

        if not broad_mode:
            if not dlg.yesno(
                p("YoEmby 增量补全徽标", "Backfill Legacy avdvplus Badges"),
                p(
                    f"检测到 {total_cands:,} 条老库影片缺少 avdvplus 扩展徽标（DV Profile / Atmos / DTS:X）。\n"
                    "将直接从 Emby 轻量拉取流信息并原地补全空列，不重扫全库、不覆盖已有徽标。是否立即执行？",
                    f"Found {total_cands:,} items missing avdvplus badges (DV Profile / Atmos / DTS:X).\n"
                    "Fetch stream metadata from Emby and fill empty columns in place?",
                ),
            ):
                return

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

        totals = {"candidates": total_cands, "fetched": 0, "updated": 0, "missing": 0, "failed": 0, "cancelled": 0}
        done_offset = 0
        prog = xbmcgui.DialogProgressBG()
        prog.create(
            "YoEmby",
            p(f"正在增量补全 avdvplus 徽标（0 / {total_cands}）…", f"Backfilling avdvplus badges (0 / {total_cands})..."),
        )
        try:
            for sid, cands in per_server_cands:
                emby_server = online_servers[sid]

                def _fetch_batch(ids: list[str], _srv=emby_server) -> list[dict[str, Any]] | None:
                    params = {
                        "Ids": ",".join(ids),
                        "Fields": "MediaSources,MediaStreams",
                        "EnableUserData": False,
                        "EnableImages": False,
                    }
                    status_code, _, payload = _srv.API.http.request("GET", "Items", params, {}, False, "", None, "")
                    if status_code != 200 or not isinstance(payload, dict) or not isinstance(payload.get("Items"), list):
                        return None
                    return payload["Items"]

                def _on_progress(done: int, _sub_total: int, upd: int, _off=done_offset, _upd_base=totals["updated"]) -> bool:
                    overall_done = _off + done
                    overall_upd = _upd_base + upd
                    pct = min(100, int(overall_done * 100 / max(1, total_cands)))
                    prog.update(
                        pct,
                        "YoEmby",
                        p(
                            f"补全 avdvplus 徽标：{overall_done} / {total_cands}（已更新 {overall_upd}）",
                            f"Backfilling badges: {overall_done} / {total_cands} (updated {overall_upd})",
                        ),
                    )
                    return not getattr(utils_mod, "SystemShutdown", False)

                res = stream_meta.backfill_avdvplus_badges(
                    cands,
                    fetch_items_fn=_fetch_batch,
                    apply_batch_fn=_apply_batch,
                    batch_size=100,
                    progress_cb=_on_progress,
                )
                totals["fetched"] += res["fetched"]
                totals["updated"] += res["updated"]
                totals["missing"] += res["missing"]
                totals["failed"] += res["failed"]
                done_offset += res["processed"]
                if res["cancelled"]:
                    totals["cancelled"] = 1
                    break
        finally:
            prog.close()

        summary_parts = [
            p(
                f"拉取 {totals['fetched']:,} / {totals['candidates']:,} 条，成功补齐 {totals['updated']:,} 条 avdvplus 扩展徽标",
                f"Fetched {totals['fetched']:,} / {totals['candidates']:,} items, updated {totals['updated']:,} badges",
            )
        ]
        skipped_unchanged = max(0, totals["fetched"] - totals["updated"])
        if skipped_unchanged > 0:
            summary_parts.append(
                p(
                    f"另有 {skipped_unchanged:,} 条无新增可补字段（Emby 服务端无流/Profile 或多版本未唯一匹配）",
                    f"{skipped_unchanged:,} had no new fillable fields",
                )
            )
        if totals["failed"] > 0:
            summary_parts.append(p(f"网络/接口失败 {totals['failed']:,} 条", f"{totals['failed']:,} request failures"))
        if totals["missing"] > 0:
            summary_parts.append(p(f"服务端未返回 {totals['missing']:,} 条", f"{totals['missing']:,} missing on server"))
        if totals["cancelled"]:
            summary_parts.append(p("已提前中止", "Cancelled early"))
        sep = "；" if i18n.is_chinese_ui() else "; "
        end = "。" if i18n.is_chinese_ui() else "."
        dlg.ok(p("YoEmby 徽标补全结果", "avdvplus Badge Backfill"), sep.join(summary_parts) + end)

    def _run_rebuild_index() -> None:
        if not server_ids:
            dlg.ok(
                title_maint,
                p("未连接 Emby 服务器，请先在「连接」页登录后重试。", "No Emby server connected. Sign in first."),
            )
            return
        created = 0
        try:
            for sid in server_ids:
                sqls: dict[str, Any] = {}
                try:
                    dbio_mod.DBOpenRW(sid, "ce_index_check", sqls)
                    if sqls.get("emby") is not None:
                        created += db_opt.ensure_emby_indexes(sqls["emby"].cursor, True)
                finally:
                    if sqls.get("emby") is not None:
                        dbio_mod.DBCloseRW(sid, "ce_index_check", sqls)
        except Exception as err:
            dlg.ok(title_maint, p(f"索引核对失败：{err}", f"Index verification failed: {err}"))
            return
        dlg.ok(
            p("YoEmby 索引核对", "Emby Index Check"),
            p(
                f"增量覆盖索引核对完成，本次新增 {created} 个索引。",
                f"Index verification complete; created {created} missing index(es).",
            ),
        )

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
