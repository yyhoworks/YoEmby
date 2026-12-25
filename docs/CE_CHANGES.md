# YoEmby CoreELEC 定制改动账本

基线 Tag：`upstream-12.4.24`（提交 `39aacb6`）  
目标环境：CoreELEC 21.3 (`avdvplus`) / Amlogic S905X4 / YoLink STRM / YoPlayer·Infuse

## 改动总览

| 批次 | 主题 | 触碰上游文件 | 新增 `ce_opt/` 模块 | 回退 / 开关 | 实测效果 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 基线 | 品牌更名与工程守卫 | `addon.xml`（仅 `name`/`provider-name`/`source`，锁死 `id`/`version`） | — | `git checkout upstream-12.4.24` | 建好 `AGENTS.md` 与 `verify_guardrails.py` 自动拦截 |
| Batch 1 (`b37c006`) | 基础框架 + 上游 P0/P1 稳定性止血 | `helper/utils.py`, `hooks/webservice.py`, `helper/player.py`, `database/dbio.py`, `emby/http.py` | `ce_opt/__init__.py`, `ce_opt/config.py`, `ce_opt/safety.py` | `ce_enabled`, `ce_safe_workers`, `ce_fix_subtitle_select` | 修复 57342 worker 遇错永久死亡、`wait_for_Embyserver` 倒置循环持锁休眠、空 `MetaData`/无流 STRM 多版本崩溃、`DBConnectionsRO` 泄漏与 `DBOpenRW` 死循环、外挂字幕误关内封字幕、WS 握手与 EBADF 刷错；单测 8/8 通过 |
| Batch 2 (`9f70c0e`) | 同步去重、刷新防抖、增量索引与懒过期 | `hooks/websocket.py`, `database/library.py`, `helper/utils.py`, `hooks/monitor.py`, `database/emby_db.py`, `database/dbio.py`, `helper/player.py`, `emby/httpcache.py` | `ce_opt/sync_fast.py`, `ce_opt/db_opt.py` | `ce_sync_debounce`, `ce_sync_fingerprint`, `ce_widget_debounce`, `ce_db_indexes`, `ce_db_pragmas`, `ce_pause_sync_during_playback`, `ce_lazy_httpcache` | `emby_*.db` 无损自动创建 8 个 `idx_ce_*` 覆盖索引，`Episode.EmbyPresentationKey` 查询从 `2.276 ms/q` 降至 `0.068 ms/q`（实测 **33.6× 加速**）；消除 `httpcache` 常驻 5Hz 轮询线程；启动期伪扫描刷新收口为 3 次；单测 15/15 通过 |
| Batch 3 (`653654b`) | `avdvplus` 完整徽标 + STRM 缺流自愈 + 多版本策略 | `core/common.py`, `database/video_db.py`, `hooks/webservice.py`, `helper/player.py` | `ce_opt/stream_meta.py`, `ce_opt/stream_heal.py`, `ce_opt/strm.py` | `ce_avdvplus_badges`, `ce_strm_heal`, `ce_strm_path_fix`, `ce_strm_timeout`, `ce_multiversion_policy` | 自动检测 `MyVideos131.db` 的 `avdvplus` 扩展列并原生写入 `strDvProfile`/`strHdrTypeAlt`/`strAudioProfile`（部署后首次增量同步即实测写入新音频 Profile，4→8）；修复 HTTP/STRM 双拼 `|redirect-limit` 与 307 中文编码；补齐播后缺流自愈回写与 SMB 优先多版本策略；单测 23/23 通过 |
| Batch 4 (`1e556b4`) | 海报 307 瘦身 + 运维体检工具 + 设置页 | `hooks/webservice.py`, `helper/artworkcache.py`, `core/common.py`, `hooks/monitor.py`, `resources/settings.xml`, `en_gb`/`zh_cn` `strings.po` | `ce_opt/artwork.py`, `ce_opt/maintenance.py` | `ce_artwork_307_opt`, `ce_artwork_webp`, `ce_skip_chapter_bookmarks` | 实测 `127.0.0.1:57342` 海报 307 重定向已带 `tag=...&maxWidth=800&quality=85` 且去除多余 `?&`；`artworkcache` 支持 WebP 解析与空批次跳过；新增 Kodi 设置页「YoEmby 优化」及只读健康体检/索引核对/批量回填/二次确认清理工具；单测 27/27 通过 |
| Batch 5 (`6b82eef`) | 10-foot 电视 UI 重构与设置页精简 | `resources/settings.xml`, `en_gb`/`zh_cn` `strings.po`, `1080i/script-emby-ce-maintenance.xml`, `1080i/script-emby-skip*.xml`, `1080i/script-emby-context.xml` | `ce_opt/maintenance_ui.py` | `ce_enabled`（含 `<dependencies>` 自动联动灰显） | 彻底消除 YoPlayer 皮肤下半透明 `DialogTextViewer` 叠加重影（插件独立不透明黑曜石 `WindowXMLDialog` 一体化摘要/明细/一键运维面板）；「YoEmby 优化」基本层级从 15 项精简至 4 项（顶部维护入口 + 总开关 + 本地化 `spinner` 多版本策略 + 精简书签 + 全中文 `help` 提示）；跳过片头/片尾改为右下角 Infuse 风格高对比悬浮胶囊避让字幕；上下文菜单琥珀金高亮并去除左右键误关；单测 32/32 通过 |
| Batch 6 (`ec684a2`) | CoreELEC 纯观影轻装模式与无用功能裁剪 | `hooks/monitor.py`, `hooks/webservice.py`, `core/movies.py`, `core/series.py`, `database/library.py`, `helper/utils.py`, `resources/settings.xml` | `ce_opt/lite.py` | `ce_lite_mode`（专家级开关，关闭或关总开关即完整恢复上游行为） | `black.*` 15 个黑屏文件改为按扩展名首次按需懒加载（`hooks/webservice.py` 净删 76 行，省 ~4.3 MB 启动内存与 15 次闪存读取）；主题未启用时不启动 `monitor_Themes` 常驻线程且跳过每部电影/剧集的 Emby Theme/Trailer 冗余同步请求；停止自动复制 33 MB `rollback/`；设置页原生 `<visible>false</visible>` 隐藏 4 个无用分页（主题音乐/影院开场/动态库/备份）与 11 个转码/远程/分页/压缩分组；默认屏蔽 15 项杂乱或误删类右键菜单；单测 36/36 通过 |
| Batch 5.1 (`1bd106c`) | 视觉交还皮肤主导（移除自定义黑框，中性化默认覆盖层） | `resources/skins/default/1080i/script-emby-skip*.xml`, `script-emby-context.xml`（并移除 `script-emby-ce-maintenance.xml`） | 精简 `ce_opt/maintenance.py`（移除 `maintenance_ui.py`） | 全程原生 Kodi 弹窗，皮肤自动接管全部主题与材质 | 移除自定义暗色维护弹窗与硬编码亮黄/红绿配色；`open_maintenance_menu()` 打开前自动收起底层 `DialogAddonSettings`（彻底避免双层毛玻璃透字重影），退出时自动切回设置页，使用无 `[COLOR]` 纯文本动态摘要供 `Dialog.select`/`textviewer`/`yesno`/`DialogProgressBG` 由 YoPlayer 皮肤原生渲染；跳过片头/片尾与右键菜单改为中性灰白微透兜底（皮肤侧放置同名 XML 即可自动覆盖）；单测 36/36 通过，实机 0 报错 |
| Batch 7 | YoEmby 健康体检分页卡片仪表盘（方案 3） | 新增 `resources/skins/default/1080i/script-yoemby-health.xml`（非 YoPlayer 皮肤兜底 XML；零改动既有上游 Python 文件） | `ce_opt/yoemby_health_dashboard.py`, 升级 `ce_opt/maintenance.py` | 自动匹配 YoPlayer 皮肤同名厚磨砂覆写窗口，非 YoPlayer 皮肤无缝回退至兜底 XML | 接入 `open_health_dashboard(...)` 3 页 × 2×2 分页卡片仪表盘，直接构造结构化 `report_data` 并保留 `raw_text` 供「查看原始报告」使用；绑定 `fix_missing_streams` / `clean_rollback` / `rebuild_index` / `refresh` 回调并在维护后自动刷新卡片与原始报告；精确拆分「Emby 总缺流」与「本机可回填」指标避免未播 STRM 误报；严格遵循控件 ID（`1001`/`1002`/`1003`/`1009`/`1101`-`1103`/`2000`/`3001`/`3002`）、`YoEmby.Page` 与 `ListItem` 属性契约 |
| Batch 8 (`7bdf566`) | 方案 A 10-Foot 弹窗统一收口与体检交互精修 | `resources/skins/default/1080i/script-yoemby-health.xml`, `script-emby-connect-{server,server-manual,login,login-manual,users}.xml`, `script-emby-resume.xml`, `script-emby-context.xml`; `dialogs/{loginconnect,loginmanual,servermanual}.py`（各 +1 行输入框中性字色） | 精修 `ce_opt/yoemby_health_dashboard.py` | 全皮肤通用中性黑曜石底板 + 高对比纯白聚焦；YoPlayer 皮肤同名 XML 覆写优先级保持 100% 不变 | 修正体检仪表盘底部按键文案错位（`顶部标签 / 翻页键切页`）并补齐只读卡片轻提示；兜底 `script-yoemby-health.xml` 补齐 `YoEmby.Page` 持久当前页白条、`tone` 语义色与 `meter_step` 进度条；彻底清除 6 个旧弹窗的 Emby 亮绿（`#52b54b`/`#388e3c`）与 `easin="out"` 拼写错误，修复 `connect-server.xml` 236 行非法 `&gt;`、修复 `connect-login.xml` 1.54:1 不可见说明文字（提升至 `#9AA4B2`）、拓宽 `resume.xml` 至 480px 并全面禁用左右键误关（`noop`）；单测 47/47 通过 |
| Batch 9 | 设置页 Clarify + Distill（100% 帮助覆盖与轻装联动精简） | `resources/settings.xml`, `en_gb`/`zh_cn` `strings.po`（新增 `#33920`–`#33953`） | —（纯原生 Kodi `settings.xml` `<dependency>` 与多语言词条） | 隐藏项全部绑定 `ce_lite_mode=false` 原生可见性依赖，关闭轻装模式即 100% 恢复显示，不改任何设置 ID 与默认值 | 全部 6 个可见分页 90 项设置实现 **100% 中英文 `label` + `help` 覆盖**（原缺失 32 项→0 项，并修复上游 `databasevacuummanual` 6 位错号 `334078`）；`YoEmby 优化` 拆分为「核心优化与维护（4 项）」与「进阶与专家调优（7 项）」；消歧义 `界面 → 通知` 两处重名「消息显示时长」为「常规通知显示时长 / 新内容提醒显示时长」；`animateicon`/`refreshskin`/`skinreload` 下沉 L3 专家级（`界面` L0 杂项清零）；轻装模式下自动隐藏已被屏蔽的 7 个右键项、`skipintroembuarydesign` 及客厅高危物理删片 3 项，明确 `AutoSelectHighestResolution` 与多版本策略优先级；单测 51/51 通过 |
| Batch 10–14 (`v12.4.24-ce.7`) | 轻装根目录直达体检、指纹跨重启持久化、孤儿缩略图清理、存量 `avdvplus` 徽标补全、HDR/REMUX 多版本优选与 Kodi 缓冲只读体检 | `helper/pluginmenu.py`, `hooks/webservice.py`, `dialogs/loginmanual.py`, `database/library.py`, `hooks/monitor.py`, `core/common.py`, `en_gb`/`zh_cn` `strings.po`, `1080i/script-emby-connect-login.xml`, `1080i/script-yoemby-health.xml` | 升级 `ce_opt/lite.py`, `ce_opt/sync_fast.py`, `ce_opt/stream_meta.py`, `ce_opt/strm.py`, `ce_opt/maintenance.py`, `ce_opt/yoemby_health_dashboard.py` | 全功能受 `ce_enabled` / `ce_lite_mode` / `ce_sync_fingerprint` / `ce_avdvplus_badges` 原生开关控制；清理与补全均需用户二次确认 | 轻装根目录精简并直达「YoEmby 健康体检」；全量补齐中文翻译与英文面板 i18n；同步指纹支持两阶段事务确认后原子持久化（`ce_fingerprints.json.gz`）且含多版本策略签名与墓碑防复活；新增 `Textures13.db` 无引用孤儿缩略图只读审计与安全清理；新增老库 `avdvplus` 徽标一键增量补全（仅补空列、多版本按文件名校验防覆写、支持 `Default` 音频轨与 HTTP 状态核验）；多版本选源纳入 `DV > HDR10+ > HDR/HLG > SDR` 与 `REMUX` 优先；新增 Kodi 21 `curlclienttimeout` 与 `filecache.*` 只读体检；经 Codex 深度审查修复全部 2 P1 + 10 P2；单测 86/86 通过 |
| Batch 15 (`v12.4.24-ce.9`) | `YoEmby.Play.*` 0ms 原子播放元数据桥接、跳过弹窗按需懒加载与 57342 防重入守卫 | `hooks/webservice.py`, `helper/player.py` | 新增 `ce_opt/play_bridge.py`, 升级 `ce_opt/config.py` | `ce_play_bridge`, `ce_lazy_skip_dialogs`（默认开启，关闭即可无缝退回上游默认行为） | 起播 `set_QueuedPlayingItem` 时加锁发布脱敏 `Window(10000)` `YoEmby.Play.*` 与单属性原子 JSON `Snapshot`（`Schema=1`/`Gen`/来源分类/目录/真实路径/字节大小/内网含 IPv6 准确判定），退播在锁内按 `expected_item_id` 精确清理防无缝切集误清，配合 YoPlayer `v2026.11.45` 实现 0ms 零 SQLite 直读；`LazySkipDialogProxy` 延迟加载 3 套跳过弹窗 XML（实机启动预加载 9→0）；`webservice.start()` 补齐防重复 bind 与异常关句柄（`Errno 98` 1→0）；单测 95/95 通过 |
| Batch 16 (`v12.4.24-ce.10`) | 24h 实机日志调优：Native SMB 0ms 播放桥接、播放期/无音乐库防抖加固与 v4 稳定指纹 | `helper/player.py`（+1 行）, `helper/utils.py`（+7 行） | 升级 `ce_opt/play_bridge.py`, `ce_opt/sync_fast.py` | `ce_play_bridge`, `ce_widget_debounce`, `ce_pause_sync_during_playback`, `ce_sync_fingerprint`（全可开关降级） | 新增 `play_bridge.publish_from_native(...)` 补齐原生/路径替换 SMB 直连与多版本切换的 `YoEmby.Play.Snapshot` 发布（支持 UNC `\\`↔`smb://` 与 URL 编码精确匹配字节数）；`WidgetRefreshDebouncer` 锁内校验播放态避免退播 flush 竞态、播放期推迟立即与 trailing timer 扫库（零轮询事件驱动退播补刷）、跳过无真实活跃音乐库时的无效 `AudioLibrary.Scan` 并实现跨通道错峰；同步指纹升至 v4，剔除服务端易变 `Etag`/`DateModified` 并补全 Kodi 实际写入字段；实机重启 `AudioLibrary` 冗余扫描 **2→0**，Widget 刷新严格按 20s 冷却执行；单测 106/106 通过 |
| Batch 17 (`v12.4.24-ce.11`) | 仓库收口 + P0/P1 运行时止血 + 上帝模块拆解 + 多服双语体检 + 门禁与原子部署加固 | `database/library.py`, `helper/pluginmenu.py`, `emby/httpcache.py`, `hooks/webservice.py`, `helper/player.py`（均为最小 `# [CE-OPT]` 钩子） | 拆分新增 `ce_opt/{i18n,health_storage,health_collect,health_views,sync_stats,sync_fingerprints,sync_debounce}.py`，精简 `maintenance.py`/`sync_fast.py`/`yoemby_health_dashboard.py`；新增 `scripts/package_release.py` | 全功能保持原有 `ce_*` 开关兼容与热回退（`httpcache.clear` 事件阻塞可热切回上游清理循环） | 消除根目录与 `.review/work-ce7` 双仓库分裂并将 `.review/` 纳入 `.gitignore`；修复 `stream_meta` 连接缓存（有界 LRU 键控零地址复用）、`db_opt` 全量差集补建索引、`sync_fast` 事务异常回滚/清库接线与无界墓碑收敛、`webservice.start` `@synchronized` 并发锁与 worker 指数退避、`lite` 空黑屏不缓存、WAL `-wal` 变更感知；拆解 1,172 行 `maintenance.py` 与 885 行 `sync_fast.py`（单模块均 <600 行），移除 `build_menu_entries`/`parse_legacy_report_text` 等死代码并补齐完整英文 i18n 与多服务器体检；门禁补齐 `VideoStreams` 11 表契约与自动默认基线，`deploy_to_ce.ps1` 升级为先上传后停服、`finally` 必重启、同分区 `.stage` 原子切换及 5 份备份轮转；单测 **127/127** 零警告通过 |
| Batch 18 (`v12.4.24-ce.12`) | Emby 媒体库节点封面自动同步（启动同步 + WebSocket 分库变更实时刷新） | `emby/views.py`（+8 行）, `hooks/websocket.py`（+3 行） | 升级 `ce_opt/artwork.py`, `ce_opt/config.py`；新增 `tests/test_node_icon_sync.py` | `ce_sync_node_icons`（受总开关 `ce_enabled` 统管，关闭即退回上游不覆盖旧 `index.xml` 行为） | 修复上游 `emby/views.py` `if not xbmcvfs.exists(index.xml)` 从不覆盖已存在节点导致 Emby 更换媒体库封面后 Kodi 永远显示旧图的缺陷：`sync_existing_node_icon()` 仅当 Emby 托管 `<icon>` 变化时原地更新（保留自定义 `<order>`/`<label>` 与非 Emby 本地自定义图，读失败或缺失标签 fail-closed，零变更零写入），实际变更时触发单次防抖 `refresh_widgets(True)`；`maybe_refresh_changed_view_nodes()` 仅在 WebSocket `LibraryChanged.ItemsUpdated` 命中视图 ID 时异步合并刷新（token 所有权防锁竞态、停机前拦截）；CoreELEC 实机自动更新全部 22 个分库节点并目视生效；单测 **137/137** 全通过 |
| Batch 19 (`v12.4.24-ce.13`) | `Views` 并发与原子发布加固 + 播放桥/307 URL 边界修复 + 本地非库播放守卫 | `emby/views.py`, `helper/pluginmenu.py`, `database/library.py`, `helper/player.py`（均为最小 `# [CE-OPT]` 钩子） | 升级 `ce_opt/artwork.py`, `ce_opt/play_bridge.py`, `ce_opt/strm.py`；扩充并发与边界单测 | 延续 `ce_sync_node_icons` / `ce_play_bridge` / `ce_strm_path_fix` 开关与零重依赖架构 | 为 `Views` 补齐 `RLock`、`get_view_items_snapshot()`、无锁 `API.get_views()` + 持锁原地 `ViewItems.update()`（保持 `EmbyServer`/`API`/`Views` 共享字典引用），并将 `update_nodes()`/`add_nodes()` 改为离屏构建后原子替换 `Nodes`/`PictureNodes` 且锁外触发 `refresh_widgets(True)`，消除并发重写 `index.xml` 与无锁读空/半截列表及 `PictureNodes` `KeyError` 风险；`sanitize_real_path()` 改为在 authority 段按 `rfind("@")` 剥离含裸 `@` 密码（保留路径 `@`）；`is_lan_host()` 解包 `ip.ipv4_mapped` 准确识别 IPv4-mapped IPv6 内网地址；`prepare_redirect_location()` 将非 `%XX` 的裸 `%` 编为 `%25` 防止 307 非法 URL；`player.py` 增加 `(EmbyId or (KodiId and KodiType))` 守卫消除非库本地文件 `KodiType invalid: 0` 红字；经 Codex 只读审查闭环 0 P0 / 2 P1 / 3 P2；单测 **145/145** 全通过 |
| Batch 20 (`v12.4.24-ce.14`) | 上游 `12.5.x` 精选稳定性回移（`#599` 三点空流保护 / SQLite 通配符保索引转义 / 同步时间竞态 / 多版本合集与收藏去重 / LiveTV 4.11 兼容）+ 只读防官方源自动更新覆盖体检 | `core/{common,movies,episode,videos,musicvideo}.py`, `database/{video_db,emby_db}.py`, `helper/utils.py`, `hooks/monitor.py`, `emby/api.py`（均为最小 `# [CE-OPT]` 钩子） | 升级 `ce_opt/{stream_meta,db_opt,health_storage,health_collect,health_views,maintenance}.py`；新增 `tests/test_ce14_upstream_fixes.py` | 保持 `version="12.4.24"` 与 11 表契约不变；`emby_*.db` 空流保护受 `ce_enabled` 开关控制，防覆盖体检严格 `?mode=ro` 只读 | `#599` 实现三点闭环（上游 `delete_ContentItemReferences`/`video_db.add_streams` + `ce_opt/stream_meta.py::write_avdvplus_streamdetails` + `emby_db.add_streamdata` 空 A/V 流保留已自愈流与纯音频字幕，并修外挂字幕边界）；SQLite 6 处 `EmbyFolder` 删目录补 `ESCAPE '\'` 与空目录守卫，2 处 `EmbyPresentationKey` 采用双 `LIKE` 在防 `_`/`%` 误匹配的同时实测保住 `idx_ce_Episode_PresentationKey` 覆盖索引；补齐 `SyncDateLock` 与 `convert_to_gmt` 非法日期兜底、`set_path_filename` 同名父目录尾部切片、多版本 `KodiSetId` 保留与 `#596` 收藏去重（避开 `12.5.1` 缩进回归）、Emby 4.11.0.19+ LiveTV `"DeviceProfile": {}` 兼容；新增只读 `Addons33.db` 同源上游仓库自动更新风险体检并接入仪表盘与原始报告；经 Codex 只读审查闭环 0 P0 / 1 P1 / 3 P2；单测 **160/160** 全通过 |

---

## CoreELEC 实测验收快照（2026-11-24 16:21，Batch 9 设置页 Clarify + Distill）

- **部署方式**：`scripts/deploy_to_ce.ps1`（护栏检查 + 51/51 单测通过，自动备份旧插件至 `/storage/backup/emby-dev/`，零触碰 YoPlayer 皮肤与用户 `settings.xml`）。
- **日志与服务状态**：CoreELEC 上 `settings.xml` 10 个分类严格解析通过，`kodi.log` 中 `plugin.service.emby-next-gen` / `ce_opt` / `settings.xml` 报错与警告为 **0 条**；`127.0.0.1:57342`（5 workers）正常监听，`Server Online` 耗时 **3.8 秒**；常驻 `VmRSS` 为 **536.1 MB**（`549,008 kB`）。

---

## CoreELEC 实测验收快照（2026-11-24 16:07，Batch 8 方案 A 10-Foot 弹窗收口）

- **部署方式**：`scripts/deploy_to_ce.ps1`（护栏检查 + 47/47 单测通过，自动备份旧插件至 `/storage/backup/emby-dev/`，零触碰 YoPlayer 皮肤与用户 `settings.xml`）。
- **XML 与皮肤覆写校验**：CoreELEC 上 `plugin.service.emby-next-gen/resources/skins/default/1080i/` 全部 **11/11** XML 严格解析通过；`skin.yoplayer.infuse/1080p/script-yoemby-health.xml` 保持原样未动（`29,431 B`）。
- **日志与服务状态**：`kodi.log` 中 `EMBY` / `ce_opt` / `yoemby` / 弹窗 XML 报错与 Traceback 为 **0 条**；`127.0.0.1:57342`（5 workers）监听正常，`Server Online` 耗时 **3.9 秒**；启动后 `VmRSS` 为 **575.1 MB**（`588,928 kB`）。

---

## CoreELEC 实测验收快照（2026-11-24 14:04，Batch 7 健康体检分页卡片仪表盘）

- **部署方式**：`scripts/deploy_to_ce.ps1`（护栏检查 + 41/41 单测通过，自动备份旧插件并排除 `__pycache__`，不触碰用户 `settings.xml` 与 YoPlayer 皮肤）。
- **日志与服务状态**：`kodi.log` 中 `EMBY` / `ce_opt` / `yoemby` / `settings.xml` 报错与警告为 **0 条**；`127.0.0.1:57342` 监听正常；重启稳定后常驻 `VmRSS` 为 **516.3 MB**（`528,736 kB`）。
- **实机只读数据校验**：在 CoreELEC Python 3 环境直接对真实数据库执行 `collect_health_report()` + `build_dashboard_data()`，准确生成 3 页 × 2×2 卡片：
  - 顶部摘要：`总存储 1.52 GB · 增量索引 8 / 8 健康 · 1 项可优化`（不再将未播云盘 STRM 误计为待优化）
  - 第 1 页（存储分布）：Thumbnails `1.26 GB`（`step=80`）、数据库 `158.9 MB`、`addon temp/` `73.7 MB`、`rollback/` `33.0 MB`（`warn`，绑定 `clean_rollback`）
  - 第 2 页（媒体库与流信息）：增量索引 `8 / 8`（`ok`，绑定 `rebuild_index`）、媒体源分布 `总 8,851 / 72.9% STRM`、Emby 缺流条目 `417 条`（精确 `LEFT JOIN` 统计，本机可回填 `0` 条，标记 `待播后自愈` / `info`）、CoreELEC 优化与徽标 `开启`
  - 第 3 页（维护与一键修复）：4 项维护动作卡片（`fix_missing_streams` 显示 `暂无可回填 / 播后自愈`，`clean_rollback` / `rebuild_index` / `raw_report` 全部就绪）。
- **皮肤覆写状态**：实机日志已确认加载 `/storage/.kodi/addons/skin.yoplayer.infuse/1080p/script-yoemby-health.xml`（YoPlayer 厚磨砂覆写窗口），且 `kodi.log` 零 Python 报错/异常。

---

## CoreELEC 实测验收快照（2026-11-24 11:53，Batch 5 + Batch 6）

- **部署方式**：`scripts/deploy_to_ce.ps1`（护栏检查 + 36/36 单测零警告通过后自动备份并部署，不触碰用户 `settings.xml` 与 YoPlayer）。
- **错误与警告日志**：`kodi.log` 中 `EMBY` / `ce_opt` / `settings.xml` 报错与警告为 **0 条**；启动至 `Server Online` 耗时 **3.4 秒**，`127.0.0.1:57342` 监听正常。
- **内存与线程对比**：重启后常驻 `VmRSS` 降至 **516 MB**（`528,560 kB`，较 Batch 4 部署后 547 MB 再降 ~31 MB，较改造前空闲 811 MB 降 ~295 MB）；`themes.monitor_Themes` 未启动，`rollback/` 未重新生成。
- **上下文菜单实测**：通过 Kodi JSON-RPC 实测 `Window(10000)` 属性，`EmbyRemote` / `EmbyDownload` / `EmbyRecording` / `EmbyPlayRandom` / `EmbySimilar` / `EmbySettings` / `EmbyDelete` 均为 `False`，而 `EmbySpecials` / `EmbyGoto` / `EmbyRefresh` / `EmbyFavourite` 均为 `True`。
- **一体化体检视图实测**：只读扫描真实数据库输出 `2 项可优化`（总存储 `1.52 GB` 含 `33.0 MB` 旧备份、8852 片源 / 8/8 覆盖索引 / 417 条缺流、`avdvplus` 徽标就绪），按键文案自动显示 `补齐缺流 (417)` 与 `清理旧备份 (33.0 MB)`。

### 历史基线验收快照（2026-11-24 11:07，Batch 1–4）

- **部署方式**：`scripts/deploy_to_ce.ps1`（自动备份旧插件至 `/storage/backup/emby-dev/`，并剔除本地 `__pycache__`）。
- **错误日志**：`kodi.log` 中 `EMBY` / `ce_opt` 报错与 Traceback 为 **0 条**。
- **内存基线**：重启同步完成后 `kodi.bin` RSS 为 **547 MB**（对比改造前空闲 811 MB / 同步峰值 1.6 GB）。
- **数据库与索引实测**：
  - `emby_*.db`（26.2 MB）：8 / 8 个 `idx_ce_*` 纯增量索引自动生效，表名与列名 100% 保持 YoPlayer 契约。
  - `Episode` 按 `EmbyPresentationKey` 200 次查询基准：全表扫描 `455.30 ms`（`2.276 ms/q`） vs 覆盖索引 `13.57 ms`（`0.068 ms/q`），**提速 33.6×**。
- **57342 海报 307 实测**：返回 `HTTP/1.1 307 Temporary Redirect`，`Location` 包含 `tag=`、`maxWidth=800`、`quality=85`。
- **已知存量说明**：历史已入库的 914 部杜比视界影片与未播条目将在后续增量更新或手动执行一次“更新媒体库”时逐步补全 `avdvplus` 扩展徽标；417 条 Emby 缺流 STRM 条目将在播放后自动自愈回写，也可在「YoEmby 优化 → 运维工具」中一键将 Kodi 已有 `streamdetails` 批量回填到 `emby_*.db`。


## 批量图片缓存限尺寸实测（2026-11-29）

批量缓存入口对新图片复用 307 已有的 800px／1920px／480px 和质量上限 85。更严格的用户尺寸和质量设置继续生效，透明图由服务端沿用原格式。限尺寸仍受原优化总开关与图片开关控制。

在 CoreELEC 使用真实 Emby 响应和独立的 Thumbnails 目录运行原缓存写入路径，同源五图下载与落盘体积由 3,721,341 字节降到 1,682,783 字节。海报由 2000px 变为 800px，下载由 1,153,251 降到 219,407 字节。ClearLogo PNG 前后逐字节相同，深浅背景各 1,722 个已知透明像素全部显示原背景，Disc 维持 PNG 透明通道。首次生成不同尺寸样本的请求均更慢，因此本次只确认体积效益。

守卫 59 项测试通过，插件继续使用 12.4.24，215 项运行成员与候选清单逐文件一致。停态备份在替换前完成验证。Kodi 启动后核对用户配置，文件差异仅同插件自行更新的同步时刻字段。

---

## CoreELEC 实测验收快照（2026-12-08，`v12.4.24-ce.7`）

- **部署方式**：`scripts/deploy_to_ce.ps1`（护栏检查 + **86/86** 单测通过，自动远端备份旧版插件，零触碰 YoPlayer 皮肤与用户 `settings.xml`/`guisettings.xml`/`advancedsettings.xml`）。
- **日志与运行状态**：`kodi.log` 中 `EMBY` / `ce_opt` / `yoemby` 错误与警告为 **0 条**；`Server Online` 正常上线；重启稳定后常驻 `VmRSS` 为 **521.3 MB**（`533,816 kB`）。
- **实机只读体检验证**：
  - 顶部摘要：`总存储 1.63 GB · 增量索引 8 / 8 健康 · 3 项可优化`；
  - 孤儿缩略图扫描：`orphan_thumbs_scan_ok=True`，`Thumbnails/` 13,788 个文件均被 `Textures13.db` 正常引用（`orphan_thumbs_files=0`，0 误判）；
  - 存量 `avdvplus` 徽标扫描：精准识别 **1,521 条**缺失 DV Profile / 无损音轨 Profile 的历史条目（已有 DV 36 / 音频 317），可在健康体检面板一键原地增量补全；
  - Kodi 21 缓冲与超时只读体检：准确检出 `curlclienttimeout=5s` 偏短与 `filecache=64MB`（`buffermode=4`）偏保守并给出只读建议，未对用户配置做任何修改。

---

## CoreELEC 实测验收快照（2026-12-19，`v12.4.24-ce.10`）

- **问题来源（24h 实机运行日志审计）**：
  1. 路径替换直连 SMB 播放不经过 `127.0.0.1:57342`，原 `webservice.py` 单点钩子未覆盖原生直连路径；
  2. `WidgetRefreshDebouncer` 的 20s trailing timer 曾穿透播放期暂停保护（4K DV 播放第 9 秒触发 `VideoInfoScanner`），且上游 `Others` 分支在无活跃音乐库时仍于 42–73ms 内双发 `Video + Audio` 扫库；
  3. 同步指纹 v3 将服务端易变字段 `Etag`/`DateModified` 纳入哈希，导致 24h 内 46 次同季旧剧集重复 `UPDATE`（均耗 `441 ms/条`，最高 `2,067 ms`）。
- **部署与验证结果**：
  - 经 Codex 只读审查（0 P0 / 0 P1，2 项 P2 并发与多服边界均已加固并补齐确定性回归测试）；
  - `python scripts/verify_guardrails.py --base HEAD --package dist/plugin.service.emby-next-gen-12.4.24-yoemby-ce10.zip`：**106/106** 单测通过，`ALL GUARDRAILS PASSED`；
  - `scripts/deploy_to_ce.ps1` 停态部署至 CoreELEC 实机：4 个核心文件 SHA-256 逐字节一致，`127.0.0.1:57342` 正常监听，`kodi.log` 中 Emby/Python 报错 **0 条**；
  - 启动阶段对比：多余的 `AudioLibrary` / `music` 伪扫描由 **2 次降至 0 次**，`EMBY_widget_refresh_trigger` 由启动 3 次（含 2.3s 密集连发）收敛为严格按 **20.0s** 冷却间隔执行的 2 次纯视频刷新（单次 `35 ms`）。

---

## CoreELEC 实测验收快照（2026-12-20，`v12.4.24-ce.11` / Batch 17 技术债全量治理）

- **部署方式**：`scripts/deploy_to_ce.ps1`（经 `scripts/package_release.py` 打包 223 文件 + 11 表契约与 ZIP 完整性护栏校验，先上传后停 Kodi、远端备份自动轮转保留最近 5 份、同 `/storage` 分区 `.stage` 原子 `rename` 切换、`finally` 保障必然重启 Kodi）。
- **日志与服务状态**：`127.0.0.1:57342` 监听正常，重启后 `kodi.bin` 常驻 `VmRSS` 为 **516.1 MB**，`kodi.log` 中 `EMBY` / `ce_opt` 报错与异常 **0 条**；远端 `/storage/backup/emby-dev/` 备份已自动轮转至 **5 份**。
- **实机双语与模块拆分验活**：在 CoreELEC 真实数据库上只读演练拆分后的 `health_collect`/`health_views`/`i18n`，准确输出中文摘要 `总存储 1.50 GB · 增量索引 8 / 8 健康 · 1 项可优化` 与英文摘要 `Storage 1.50 GB · Indexes 8 / 8 OK · 1 optimizable`（零中文残留）。
- **Codex 只读审查闭环**：经 Powertools Codex 只读审查（0 P0 / 2 P1 / 4 P2），已采纳并修复全部 2 P1 + 2 实质 P2（`deploy_to_ce.ps1` 停服失败必重启与同分区原子切换、`stream_meta` 有界连接对象 LRU 缓存、`health_collect` 预期索引交集校验），全量门禁 **127/127** 零警告通过。

---

## CoreELEC 实测验收快照（2026-12-20，`v12.4.24-ce.12` / Batch 18 媒体库节点封面自动同步）

- **实机验证与 Codex 审查**：先热更 CoreELEC 实机验证——未修改用户 `favourites.xml` 或任何缓存目录，开机日志输出 `EMBY.emby.views: [CE-OPT] Synced updated library node icons (22 updated)`，11 个同步 + 11 个动态 `emby_*/index.xml` 自动更新为最新 `ImageTag`，搭配 YoPlayer `v2026.11.63` 首页全部 11 个分库卡片目视自动刷新为 Emby 最新封面，`kodi.log` 零报错。随后经 Powertools Codex 只读审查（0 P0 / 1 P1 / 5 P2），完成空读 fail-closed、token 所有权防锁竞态、停机前拦截、`views.py` 上游零重构精简钩子及 10 项单测补全，全量门禁 **137/137** 零警告通过，随后经 `scripts/deploy_to_ce.ps1` 正式同分区原子部署验活。

---

## CoreELEC 实测验收快照（2026-12-24，`v12.4.24-ce.13` / Batch 19 并发原子发布与 URL/播放边界加固）

- **Codex 只读审查闭环**：经 Powertools Codex 只读审查（`codex_e28e0d3da37092ca`，0 P0 / 2 P1 / 3 P2），全部吸收并补齐离屏构建原子替换 `Nodes`/`PictureNodes`、统一 `Views.get_view_items_snapshot()` 加锁快照、无锁读者并发验证、`helper/player.py` 真实 `_PlayerCommands_loop()` 行为回归测试与 URL 边界用例。
- **门禁与实机部署验证**：`python scripts/verify_guardrails.py` **145/145** 单测全绿，`ALL GUARDRAILS PASSED`；通过 `scripts/deploy_to_ce.ps1` 原子部署至 CoreELEC 实机，7 个改动文件远端与本地 SHA-256 逐字节一致，Kodi 启动后 `127.0.0.1:57342` 5 workers 正常监听、`Server Online` 约 2.8s 上线、`kodi.log` 报错与异常为 **0 条**。

---

## CoreELEC 实测验收快照（2026-12-25，`v12.4.24-ce.14` / Batch 20 上游精选回移与防自动更新覆盖体检）

- **Codex 只读审查闭环**：经 Powertools Codex 只读审查（`codex_e6c15dcfa2415180`，0 P0 / 1 P1 / 3 P2），自主采纳并闭环全部 3 项实质 P2（`helper/utils.py::convert_to_gmt()` 捕获畸形日期防 `ValueError`、`ce_opt/db_opt.py` 纯音频已有流保留字幕、`ce_opt/health_storage.py` 按 Kodi `addon_origin` 同源匹配消除纯 ZIP 安装误报）并补齐对应单测；`README.md` 保留安装防覆盖提醒。
- **门禁与实机部署验证**：`python scripts/verify_guardrails.py` **160/160** 单测零警告通过，`ALL GUARDRAILS PASSED`；通过 `scripts/deploy_to_ce.ps1` 原子部署 223 文件至 CoreELEC 实机，16/16 改动文件远端与本地 SHA-256 逐字节一致，`127.0.0.1:57342` 正常监听、`Server Online` 正常上线、`kodi.log` 中 `EMBY`/`ce_opt` 报错与异常 **0 条**（`Settings changed` 未误触发二次同步）；实机 `emby_*.db` `EXPLAIN QUERY PLAN` 实锤命中 `SEARCH Episode USING COVERING INDEX idx_ce_Episode_PresentationKey`，实机 `Addons33.db` 只读体检准确检出同源 `repository.emby.kodi` 未禁自动更新风险。
