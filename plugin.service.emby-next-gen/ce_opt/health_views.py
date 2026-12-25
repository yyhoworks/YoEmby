"""Pure view-model builders for YoEmby Health Checkup (plain-text report & 3-page dashboard).

Decoupled from SQLite/filesystem I/O and Kodi dialogs so view formatting and
bilingual Chinese/English rendering can be unit-tested independently.
"""

from __future__ import annotations

from typing import Any

from . import health_storage, i18n

_fmt_mb = health_storage._fmt_mb


def _policy_label(policy: str) -> str:
    zh_map = {"prefer_local": "优先本地存储", "prefer_resolution": "优先最高分辨率", "upstream": "插件默认"}
    en_map = {"prefer_local": "Prefer local SMB", "prefer_resolution": "Prefer highest res", "upstream": "Upstream default"}
    if i18n.is_chinese_ui():
        return zh_map.get(policy, "优先本地存储")
    return en_map.get(policy, "Prefer local SMB")


def format_health_report(report: dict[str, Any]) -> str:
    """Format health snapshot as concise readable text for Kodi textviewer (ZH / EN)."""
    st = report.get("storage", {})
    edb = report.get("emby_db", {})
    vdb = report.get("video_db", {})
    rt = report.get("runtime_stats", {})
    cfg = report.get("config", {})
    zh = i18n.is_chinese_ui()

    policy_txt = _policy_label(str(cfg.get("ce_multiversion_policy", "prefer_local")))
    srv_cnt = int(edb.get("servers_count", 1)) if edb else 0
    srv_suffix = (
        (f" ({srv_cnt} 台服务器)" if zh else f" ({srv_cnt} servers)")
        if srv_cnt > 1
        else ""
    )

    if zh:
        lines = [
            "=== YoEmby CoreELEC 健康体检报告 ===",
            f"总开关 ce_enabled: {'开启' if cfg.get('ce_enabled') else '关闭'} | 多版本策略: {policy_txt}",
            "",
            "[1] 存储占用",
            f"  MyVideos DB : {_fmt_mb(st.get('video_db_bytes', 0))}",
            f"  Emby DB     : {_fmt_mb(st.get('emby_db_bytes', 0))}{srv_suffix}",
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
            f"  Emby 增量索引 : {edb.get('ce_indexes_present', 0)} / {edb.get('ce_indexes_expected', 0)}{srv_suffix}",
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
    else:
        lines = [
            "=== YoEmby CoreELEC Health Checkup Report ===",
            f"Master ce_enabled: {'On' if cfg.get('ce_enabled') else 'Off'} | Multiversion: {policy_txt}",
            "",
            "[1] Storage Usage",
            f"  MyVideos DB : {_fmt_mb(st.get('video_db_bytes', 0))}",
            f"  Emby DB     : {_fmt_mb(st.get('emby_db_bytes', 0))}{srv_suffix}",
            f"  Textures DB : {_fmt_mb(st.get('textures_db_bytes', 0))}",
            f"  Thumbnails  : {_fmt_mb(st.get('thumbnails_bytes', 0))} ({st.get('thumbnails_files', 0)} files"
            + (
                f", {st.get('orphan_thumbs_files', 0)} orphans / {_fmt_mb(st.get('orphan_thumbs_bytes', 0))}"
                if st.get("orphan_thumbs_scan_ok")
                else ""
            )
            + ")",
            f"  addon temp/ : {_fmt_mb(st.get('temp_bytes', 0))} ({st.get('temp_files', 0)} files)",
            f"  rollback/   : {_fmt_mb(st.get('rollback_bytes', 0))} ({st.get('rollback_files', 0)} files)",
            "",
            "[2] Library & Streams",
            f"  Emby Indexes  : {edb.get('ce_indexes_present', 0)} / {edb.get('ce_indexes_expected', 0)}{srv_suffix}",
            f"  Media Sources : Total {edb.get('mediasources_total', 0)} (Local {edb.get('mediasources_smb', 0)} / HTTP STRM {edb.get('mediasources_http', 0)})",
            f"  Missing Video : {edb.get('items_missing_videostreams', 0)} (Local healable: {edb.get('items_healable_local', 0)})",
            f"  Movies Missing: {vdb.get('movies_missing_streams', 0)} / {vdb.get('movies_total', 0)}",
            f"  Episodes Miss : {vdb.get('episodes_missing_streams', 0)} / {vdb.get('episodes_total', 0)}",
            f"  avdvplus Cols : {'Supported' if vdb.get('avdvplus_columns') else 'Not detected'} "
            f"(DV Profile: {vdb.get('dv_profile_populated', 0)}, Audio Profile: {vdb.get('audio_profile_populated', 0)}"
            + (
                f", Legacy backfill: {vdb.get('avdvplus_backfill_candidates', 0)}"
                if vdb.get("avdvplus_backfill_candidates", 0) > 0
                else ""
            )
            + ")",
            f"  Bookmarks     : {vdb.get('bookmarks_total', 0)}",
            "",
            "[3] Session Optimization Stats",
            f"  Fingerprint Skips : {rt.get('fingerprint_skipped', 0)} skipped ({rt.get('fingerprint_written', 0)} written, {rt.get('fingerprint_loaded', 0)} loaded)",
            f"  WS Coalescing     : {rt.get('ws_events_received', 0)} events -> {rt.get('ws_batches_flushed', 0)} batches",
            f"  Widget Debounce   : {rt.get('widget_refreshes_coalesced', 0)} coalesced / {rt.get('widget_refreshes_executed', 0)} executed",
            f"  STRM Self-Healed  : {rt.get('strm_healed_session', 0)}",
        ]

    kt = report.get("kodi_tuning") or {}
    next_sec = 4
    if kt.get("detected"):
        def_lbl = "默认" if zh else "Default"
        curl_txt = f"{kt['curl_timeout']}s" if kt.get("curl_timeout") is not None else def_lbl
        cache_txt = f"{kt['cache_mb']} MB" if kt.get("cache_mb") is not None else def_lbl
        mode_txt = str(kt["buffer_mode"]) if kt.get("buffer_mode") is not None else def_lbl
        lines.extend(
            [
                "",
                f"[{next_sec}] Kodi 播放缓冲与超时只读体检（不自动修改用户配置）"
                if zh
                else f"[{next_sec}] Kodi Playback Cache & Timeout Check (Read-Only)",
                f"  curlclienttimeout : {curl_txt} | filecache: {cache_txt} | buffermode: {mode_txt}",
            ]
        )
        next_sec += 1
        if kt.get("recommendations"):
            tag = "[建议]" if zh else "[Tip]"
            for rec in kt["recommendations"]:
                lines.append(f"  {tag} {rec}")
        else:
            lines.append(
                "  状态: 当前播放缓存与超时配置合理"
                if zh
                else "  Status: Playback cache and timeout settings look healthy"
            )

    ug = report.get("update_guard") or {}
    if ug.get("detected"):
        repos = list(ug.get("upstream_repos") or [])
        repo_txt = ", ".join(repos) if repos else ("无" if zh else "None")
        auto_lbl = (
            ("已关闭" if ug.get("auto_update_disabled") else "未关闭")
            if zh
            else ("Disabled" if ug.get("auto_update_disabled") else "Allowed")
        )
        lines.extend(
            [
                "",
                f"[{next_sec}] 插件防自动更新覆盖体检（只读）"
                if zh
                else f"[{next_sec}] Add-on Auto-Update Guard Check (Read-Only)",
                (
                    f"  已启用上游仓库 : {repo_txt} | YoEmby 自动更新: {auto_lbl}"
                    if zh
                    else f"  Upstream Repos : {repo_txt} | YoEmby Auto-Update: {auto_lbl}"
                ),
            ]
        )
        if ug.get("risk") and ug.get("recommendation"):
            lines.append(f"  {'[警告]' if zh else '[Warn]'} {ug['recommendation']}")
        else:
            lines.append(
                "  状态: 未检测到上游自动更新覆盖风险"
                if zh
                else "  Status: No upstream auto-update overwrite risk detected"
            )
    return "\n".join(lines)


def build_dashboard_data(report: dict[str, Any]) -> dict[str, Any]:
    """Build structured 3-page x 2x2 card data for YoEmbyHealthDashboard (ZH / EN)."""
    st = report.get("storage", {})
    edb = report.get("emby_db", {})
    vdb = report.get("video_db", {})
    rt = report.get("runtime_stats", {})
    cfg = report.get("config", {})
    p = i18n.pick

    policy_lbl = _policy_label(str(cfg.get("ce_multiversion_policy", "prefer_local")))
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
    idx_ok = idx_exp > 0 and idx_cur >= idx_exp and bool(edb.get("ce_indexes_all_complete", True))
    idx_label = f"{idx_cur} / {idx_exp}" if idx_exp > 0 else p("未检测", "N/A")
    idx_pct = round(idx_cur * 100.0 / idx_exp, 1) if idx_exp > 0 else 0.0

    ms_total = int(edb.get("mediasources_total", 0))
    ms_http = int(edb.get("mediasources_http", 0))
    ms_smb = int(edb.get("mediasources_smb", 0))
    strm_pct = round(ms_http * 100.0 / ms_total, 1) if ms_total > 0 else 0.0
    kt = report.get("kodi_tuning") or {}
    kt_warnings = list(kt.get("warnings") or [])
    has_tuning_warn = len(kt_warnings) > 0
    ug = report.get("update_guard") or {}
    has_update_risk = bool(ug.get("risk"))
    update_warn = str(ug.get("warning") or "")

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
        + (1 if has_update_risk else 0)
        + (1 if idx_exp > 0 and not idx_ok else 0)
    )

    idx_summary = (
        p(f"增量索引 {idx_label} 健康", f"Indexes {idx_label} OK")
        if idx_ok
        else (
            p(f"增量索引 {idx_label}", f"Indexes {idx_label}")
            if idx_exp > 0
            else p("索引未检测", "Indexes N/A")
        )
    )
    opt_summary = (
        p(f"{optimizable} 项可优化", f"{optimizable} optimizable")
        if optimizable > 0
        else p("全部健康", "All healthy")
    )
    summary = p(
        f"总存储 {_fmt_mb(total_b)} · {idx_summary} · {opt_summary}",
        f"Storage {_fmt_mb(total_b)} · {idx_summary} · {opt_summary}",
    )

    thumbs_pct = thumbs_b * 100.0 / denom
    db_pct = db_total_b * 100.0 / denom
    temp_pct = temp_b * 100.0 / denom
    rb_pct = rb_b * 100.0 / denom

    storage_cards = [
        {
            "title": p("Thumbnails 缩略图缓存", "Thumbnails Cache"),
            "value": _fmt_mb(thumbs_b),
            "detail": (
                p(
                    f"{thumbs_files:,} 文件 · 含 {orphan_files:,} 个孤儿图 ({_fmt_mb(orphan_b)})",
                    f"{thumbs_files:,} files · {orphan_files:,} orphans ({_fmt_mb(orphan_b)})",
                )
                if has_orphan_thumbs
                else p(
                    f"{thumbs_files:,} 个文件 · 占总存储 {thumbs_pct:.1f}%",
                    f"{thumbs_files:,} files · {thumbs_pct:.1f}% of storage",
                )
            ),
            "badge": p("可瘦身", "Reclaimable") if has_orphan_thumbs else p("正常缓存", "Normal"),
            "tone": "warn" if has_orphan_thumbs else "info",
            "percent": max(10.0, thumbs_pct) if thumbs_b > 0 else 0,
            "action_id": "clean_orphan_thumbs" if has_orphan_thumbs else "",
            "action_label": p("按确定：清理无引用孤儿缩略图 ›", "OK: Clean orphan thumbnails ›")
            if has_orphan_thumbs
            else "",
        },
        {
            "title": p("Kodi & Emby 数据库", "Kodi & Emby Databases"),
            "value": _fmt_mb(db_total_b),
            "detail": f"MyVideos {_fmt_mb(vid_b)} · Emby {_fmt_mb(emby_b)} · Textures {_fmt_mb(tex_b)}",
            "badge": p("结构健康", "Healthy"),
            "tone": "ok",
            "percent": max(10.0, db_pct) if db_total_b > 0 else 0,
        },
        {
            "title": p("addon temp/ 临时缓存", "addon temp/ Cache"),
            "value": _fmt_mb(temp_b),
            "detail": p(f"{temp_files:,} 个临时文件 · 运行期缓存", f"{temp_files:,} temp files · Runtime cache"),
            "badge": p("正常", "Normal"),
            "tone": "info",
            "percent": max(10.0, temp_pct) if temp_b > 0 else 0,
        },
        {
            "title": p("rollback/ 旧插件备份", "rollback/ Backups"),
            "value": _fmt_mb(rb_b),
            "detail": (
                p(f"{rb_files:,} 个历史文件 · 可安全清理", f"{rb_files:,} legacy files · Safe to remove")
                if has_rollback
                else p("目录已清空 · 零冗余占用", "Empty · Zero redundant usage")
            ),
            "badge": p("可优化", "Optimizable") if has_rollback else p("已清空", "Clean"),
            "tone": "warn" if has_rollback else "ok",
            "percent": max(10.0, rb_pct) if rb_b > 0 else 0,
            "action_id": "clean_rollback" if has_rollback else "",
            "action_label": p("按确定：清理旧插件备份 ›", "OK: Clean rollback backups ›") if has_rollback else "",
        },
    ]

    if healable > 0:
        missing_detail = p(
            f"本机可回填 {healable:,} 条 · 其余播后自动自愈",
            f"{healable:,} healable locally · Rest self-heal on play",
        )
        missing_badge = p(f"可回填 {healable}", f"{healable} healable")
        missing_tone = "warn"
        missing_card_pct = max(20.0, missing_pct)
        missing_action_id = "fix_missing_streams"
        missing_action_label = p("按确定：回填已播 STRM 流信息 ›", "OK: Backfill played STRM streams ›")
    elif missing > 0:
        missing_detail = (
            p(
                f"电影 {mv_miss}/{mv_tot} · 剧集 {ep_miss}/{ep_tot} · 均未播过，播后自愈",
                f"Movies {mv_miss}/{mv_tot} · Episodes {ep_miss}/{ep_tot} · Self-heal on play",
            )
            if (mv_tot > 0 or ep_tot > 0)
            else p(
                "均未在本机播过（可回填 0 条）· 播后自动自愈",
                "Unplayed locally (0 healable) · Self-heal on playback",
            )
        )
        missing_badge = p("待播后自愈", "Self-heal on play")
        missing_tone = "info"
        missing_card_pct = max(10.0, missing_pct)
        missing_action_id = ""
        missing_action_label = ""
    else:
        missing_detail = p("全部条目流信息完整", "All items have stream metadata")
        missing_badge = p("完整", "Complete")
        missing_tone = "ok"
        missing_card_pct = 100
        missing_action_id = ""
        missing_action_label = ""

    if has_badge_backfill:
        opt_detail = p(
            f"待补存量徽标 {badge_cand:,} 条 · 已有 DV {dv_cnt} / 音频 {audio_cnt}",
            f"{badge_cand:,} legacy badges pending · DV {dv_cnt} / Audio {audio_cnt}",
        )
        if has_update_risk:
            opt_detail = f"{opt_detail} · {update_warn}"
        opt_badge = p(f"待补 {badge_cand}", f"{badge_cand} pending")
        opt_tone = "warn"
        opt_action_id = "backfill_avdvplus_badges"
        opt_action_label = p("按确定：一键增量补全存量徽标 ›", "OK: Backfill legacy avdvplus badges ›")
    elif has_update_risk:
        opt_detail = p(
            f"{update_warn} · 请关闭自动更新或卸载上游源防误升 12.5",
            f"{update_warn} · Disable auto-update or remove upstream repo",
        )
        opt_badge = p("防覆盖警告", "Update Risk")
        opt_tone = "warn"
        opt_action_id = "backfill_avdvplus_badges" if (ce_enabled and avdv) else ""
        opt_action_label = (
            p("按确定：深度扫描存量徽标 ›", "OK: Deep-scan legacy badges ›")
            if (ce_enabled and avdv)
            else ""
        )
    else:
        opt_detail = (
            p(
                f"策略：{policy_lbl} · avdvplus {'就绪' if avdv else '未检测'} (DV {dv_cnt} / 音频 {audio_cnt})",
                f"Policy: {policy_lbl} · avdvplus {'ready' if avdv else 'N/A'} (DV {dv_cnt} / Audio {audio_cnt})",
            )
            if vdb
            else p(f"多版本选源策略：{policy_lbl}", f"Multiversion policy: {policy_lbl}")
        )
        opt_badge = p("运行中", "Active") if ce_enabled else p("未开启", "Disabled")
        opt_tone = "ok" if ce_enabled else "warn"
        opt_action_id = "backfill_avdvplus_badges" if (ce_enabled and avdv) else ""
        opt_action_label = (
            p("按确定：深度扫描存量徽标 ›", "OK: Deep-scan legacy badges ›")
            if (ce_enabled and avdv)
            else ""
        )

    library_cards = [
        {
            "title": p("Emby 增量覆盖索引", "Emby Additive Indexes"),
            "value": idx_label,
            "detail": (
                p("所有媒体库索引覆盖正常", "All library indexes present")
                if idx_ok
                else p("建议核对并补建增量索引", "Verify and build missing indexes")
            ),
            "badge": p("完全健康", "Healthy") if idx_ok else p("待核对", "Check"),
            "tone": "ok" if idx_ok else "warn",
            "percent": idx_pct,
            "action_id": "rebuild_index",
            "action_label": p("按确定：核对 / 补建索引 ›", "OK: Verify / rebuild indexes ›"),
        },
        {
            "title": p(f"媒体源分布（总 {ms_total:,}）", f"Media Sources ({ms_total:,})"),
            "value": f"{strm_pct:.1f}% STRM" if ms_total > 0 else p("0 条", "0"),
            "detail": (
                p(
                    f"HTTP {ms_http:,} / SMB {ms_smb:,} · 提示：{'；'.join(kt_warnings)}",
                    f"HTTP {ms_http:,} / Local {ms_smb:,} · Tip: {'; '.join(kt_warnings)}",
                )
                if has_tuning_warn
                else p(
                    f"HTTP STRM {ms_http:,} 条 · 本地/SMB {ms_smb:,} 条",
                    f"HTTP STRM {ms_http:,} · Local/SMB {ms_smb:,}",
                )
            ),
            "badge": p("缓冲可调优", "Cache tip") if has_tuning_warn else policy_lbl,
            "tone": "warn" if has_tuning_warn else "info",
            "percent": strm_pct,
        },
        {
            "title": p("Emby 缺流条目", "Missing Emby Streams"),
            "value": p(f"{missing:,} 条", f"{missing:,}"),
            "detail": missing_detail,
            "badge": missing_badge,
            "tone": missing_tone,
            "percent": missing_card_pct,
            "action_id": missing_action_id,
            "action_label": missing_action_label,
        },
        {
            "title": p("CoreELEC 优化与徽标", "CoreELEC Opt & Badges"),
            "value": p("开启", "On") if ce_enabled else p("已关闭", "Off"),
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
        heal_card_value = p(f"{healable:,} 条可回填", f"{healable:,} healable")
        heal_card_detail = p(
            f"总缺流 {missing:,} 条 · 仅回填本机已播条目",
            f"{missing:,} missing total · Backfills played items only",
        )
        heal_card_badge = p("推荐执行", "Recommended")
        heal_card_tone = "warn"
        heal_card_pct = 70
        heal_card_action_label = p("按确定：立即回填已播条目 ›", "OK: Backfill played items ›")
    elif missing > 0:
        heal_card_value = p("暂无可回填", "None ready")
        heal_card_detail = p(
            f"未播缺流 {missing:,} 条 · 点播后自动自愈（已自愈 {healed_sess}）",
            f"{missing:,} unplayed · Self-heal on play ({healed_sess} healed)",
        )
        heal_card_badge = p("播后自愈", "Auto-heal")
        heal_card_tone = "info"
        heal_card_pct = 100
        heal_card_action_label = p("按确定：重新扫描本机已播记录 ›", "OK: Rescan local playback records ›")
    else:
        heal_card_value = p("无需补齐", "Up to date")
        heal_card_detail = p(
            f"全部条目流信息完整（本次已自愈 {healed_sess} 条）",
            f"All streams complete ({healed_sess} healed this session)",
        )
        heal_card_badge = p("已完成", "Done")
        heal_card_tone = "ok"
        heal_card_pct = 100
        heal_card_action_label = p("按确定：再次核对本机记录 ›", "OK: Recheck local records ›")

    if not has_rollback and has_orphan_thumbs:
        cleanup_card = {
            "title": p("维护 2 · 清理孤儿缩略图", "Action 2 · Clean Orphan Thumbs"),
            "value": p(f"释放 {_fmt_mb(orphan_b)}", f"Free {_fmt_mb(orphan_b)}"),
            "detail": p(
                f"仅移除 Textures13.db 无引用的 {orphan_files:,} 个孤儿文件",
                f"Removes {orphan_files:,} unreferenced files in Textures13.db",
            ),
            "badge": p("安全瘦身", "Safe clean"),
            "tone": "warn",
            "percent": 30,
            "action_id": "clean_orphan_thumbs",
            "action_label": p("按确定：立即清理孤儿缩略图 ›", "OK: Clean orphan thumbnails ›"),
        }
    else:
        cleanup_detail = (
            p(
                f"安全移除 {rb_files:,} 个旧文件 · 另有 {orphan_files:,} 个孤儿图可在第 1 页清理",
                f"Remove {rb_files:,} legacy files · {orphan_files:,} orphan thumbs on Page 1",
            )
            if (has_rollback and has_orphan_thumbs)
            else (
                p(f"安全移除 {rb_files:,} 个旧插件历史文件", f"Safely remove {rb_files:,} legacy backup files")
                if has_rollback
                else p("rollback/ 与孤儿缩略图均已清空", "rollback/ and orphan thumbnails are clean")
            )
        )
        cleanup_card = {
            "title": p("维护 2 · 清理 rollback/ 备份", "Action 2 · Clean rollback/"),
            "value": (
                p(f"释放 {_fmt_mb(rb_b)}", f"Free {_fmt_mb(rb_b)}")
                if has_rollback
                else p("无需清理", "Clean")
            ),
            "detail": cleanup_detail,
            "badge": p("安全清理", "Safe clean") if has_rollback else p("已清空", "Clean"),
            "tone": "warn" if has_rollback else "ok",
            "percent": 30 if has_rollback else 100,
            "action_id": "clean_rollback",
            "action_label": p("按确定：立即清理备份 ›", "OK: Clean rollback backups ›"),
        }

    if healable == 0 and has_badge_backfill:
        maint_card_1 = {
            "title": p("维护 1 · 增量补全 avdvplus 徽标", "Action 1 · Backfill avdvplus Badges"),
            "value": p(f"待补 {badge_cand:,} 条", f"{badge_cand:,} pending"),
            "detail": p(
                "原地补写老库 DV / Atmos / DTS:X 徽标 · 无需全库重扫",
                "In-place fill for legacy DV / Atmos / DTS:X badges",
            ),
            "badge": p("推荐执行", "Recommended"),
            "tone": "warn",
            "percent": 70,
            "action_id": "backfill_avdvplus_badges",
            "action_label": p("按确定：一键增量补全存量徽标 ›", "OK: Backfill legacy badges ›"),
        }
    else:
        if healable > 0 and has_badge_backfill:
            heal_card_detail = p(
                f"回填已播缺流 · 另有 {badge_cand:,} 条存量徽标可在第 2 页补全",
                f"Backfill played streams · {badge_cand:,} legacy badges on Page 2",
            )
        maint_card_1 = {
            "title": p("维护 1 · 批量补齐 STRM 缺流", "Action 1 · Backfill STRM Streams"),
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
            "title": p("维护 3 · 核对 / 补建增量索引", "Action 3 · Verify Emby Indexes"),
            "value": idx_label,
            "detail": p("检查并修复 Emby 增量同步覆盖索引", "Check and create missing Emby covering indexes"),
            "badge": p("健康", "Healthy") if idx_ok else p("需核对", "Check"),
            "tone": "ok" if idx_ok else "warn",
            "percent": idx_pct if idx_exp > 0 else 100,
            "action_id": "rebuild_index",
            "action_label": p("按确定：立即核对索引 ›", "OK: Verify / rebuild indexes ›"),
        },
        {
            "title": p("维护 4 · 查看完整原始体检文本", "Action 4 · View Full Text Report"),
            "value": p("防覆盖提示", "Update Risk") if has_update_risk else p("原始报告", "Raw Report"),
            "detail": (
                p(
                    f"{update_warn} · 按确定查看防覆盖处理指引",
                    f"{update_warn} · Press OK for protection steps",
                )
                if has_update_risk
                else p(
                    f"含会话统计（跳过重写 {fp_skip} 次 · 合并刷新 {w_coal} 次）",
                    f"Session stats ({fp_skip} skips · {w_coal} refreshes coalesced)",
                )
            ),
            "badge": p("需处理", "Action") if has_update_risk else p("诊断详情", "Details"),
            "tone": "warn" if has_update_risk else "info",
            "percent": 100,
            "action_id": "raw_report",
            "action_label": p("按确定：打开文本阅读器 ›", "OK: Open text viewer ›"),
        },
    ]

    return {
        "title": i18n.tr(33955, p("YoEmby 健康体检仪表盘", "YoEmby Health Checkup Dashboard")),
        "summary": summary,
        "pages": [
            {"title": i18n.tr(33956, p("1. 存储分布", "1. Storage")), "cards": storage_cards},
            {"title": i18n.tr(33957, p("2. 媒体库与流信息", "2. Library & Streams")), "cards": library_cards},
            {"title": i18n.tr(33958, p("3. 维护与一键修复", "3. Maintenance")), "cards": action_cards},
        ],
    }
