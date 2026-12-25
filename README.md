# YoEmby

面向 **CoreELEC 21.3（`avdvplus` / Amlogic S905X4）+ 网盘 STRM 302（YoLink）+ 本地 SMB + YoPlayer · Infuse** 深度定制与性能调优的 Emby Kodi 同步插件。

基于上游 `plugin.service.emby-next-gen` **v12.4.24**（GPL-2.0，原作者 `quickmic`），采用**最小侵入钩子 + 独立 `ce_opt/` 模块收口**架构：不改动 CoreELEC 系统、不改动 YoPlayer 皮肤与首页插件、不破坏上游 SQLite 契约；所有优化均可在 Kodi 插件设置页「**YoEmby 优化**」中一键开关或无缝回退至上游默认行为。

> 工程守卫与契约红线见 [AGENTS.md](AGENTS.md)，完整改动账本与实机对比见 [docs/CE_CHANGES.md](docs/CE_CHANGES.md)。

## 生态定位

```text
YoLink (STRM / 302) + NAS SMB ──▶ Emby Server ──▶ YoEmby (同步 / 57342 桥接 / 维护) ──▶ YoPlayer · Infuse (UI)
```

- **Addon 显示名**：`YoEmby`
- **Addon ID（契约锁死）**：`plugin.service.emby-next-gen`（100% 兼容 YoPlayer 9 处集成契约）
- **Addon Version（白名单锁死）**：`12.4.24`（留在 YoPlayer `VERIFIED_VERSIONS` 白名单内）

## 实测效果（CoreELEC 21.3 `avdvplus` / S905X4）

| 指标 | 改造前基线 | YoEmby (`v12.4.24-ce.14`) | 改善 |
| :--- | :--- | :--- | :--- |
| `Episode.EmbyPresentationKey` 200 次查询 | `455.30 ms`（`2.276 ms/q` 全表扫描） | **`13.57 ms`**（`0.068 ms/q` 覆盖索引） | **33.6× 加速** |
| Kodi 空闲常驻内存 `VmRSS` | `~811 MB`（同步峰值 `1.6 GB`） | **`516~536 MB`**（实测 `521.3 MB` 稳定） | **-275~295 MB** |
| `kodi.log` EMBY 错误与警告 | 存在 worker 异常 / 重连刷错 | **`0` 错误 / `0` 警告**，3.4~3.8s 在线 | 干净稳定 |
| 57342 海报跳转与批量缓存 | 原图直跳 + 批量原图缓存 | **307 + 批量缓存统一限宽（800/1920/480px，质量 85）** | 下载与落盘减半（**-54.8%**） |
| 后台空转与跨重启同步 | `httpcache` 5Hz 轮询 + 主题常驻线程 + 重启全丢指纹 + 启动预载 3 套跳过弹窗 | **懒过期 + 零主题线程 + v4 去易变字段持久化指纹 + 播放期延迟/无音乐库跳过防抖 + 跳过弹窗懒加载（9→0）+ 代理/直连全路径 `YoEmby.Play.*` 0ms 桥接** | 省启动内存、免无效剧集重刷与播放期扫库 |
| 插件入口、设置与维护体检 | 10 分页 / 245 项设置 / 缺存量徽标与缓冲体检 | **根目录直达 3 页体检 + 存量徽标一键补全 + 孤儿缩略图清理 + 缓冲只读诊断** | 电视遥控极简运维 |

## 核心优化模块（`ce_opt/`）

1. **P0/P1 稳定性止血**（`ce_opt/safety.py`）
   - 修复本地 `57342` worker 线程遇错永久退出、`wait_for_Embyserver` 倒置循环持锁休眠、空 `MetaData`/无流 STRM 多版本崩溃、`DBConnectionsRO` 泄漏与 `DBOpenRW` 死循环、外挂字幕误关内封字幕等上游 Bug。
2. **同步去重、防抖与增量索引**（`ce_opt/sync_fast.py`、`ce_opt/db_opt.py`）
   - WebSocket `LibraryChanged` 突发合并（防抖去重）、写库前元数据指纹跳过未变更条目并支持两阶段事务确认后原子持久化（`ce_fingerprints.json.gz`）、首页 Widget 刷新防抖、播放期自动暂停后台写库、`httpcache` 懒过期消除 5Hz 轮询线程。
   - 自动在 `emby_*.db` 无损创建 8 个 `idx_ce_*` 覆盖索引，RW/RO 连接应用 16 MB SQLite 缓存调优，100% 保持原表与列名契约。
3. **`avdvplus` 徽标、STRM 自愈与智能多版本**（`ce_opt/stream_meta.py`、`ce_opt/stream_heal.py`、`ce_opt/strm.py`）
   - 自动检测 CoreELEC `avdvplus` 的 `streamdetails` 扩展列，原生写入 `strDvProfile`（如 `8.1` / `7.6`）、`strHdrTypeAlt`（`hdr10plus` / `hdr10`）与 `strAudioProfile`（`Dolby Atmos` / `DTS:X`），并支持老库存量徽标一键增量补全（仅补空列、多版本按文件名校验）。
   - 修复 HTTP/STRM 双拼 `|redirect-limit` 与 307 中文路径编码；STRM 播放后自动将 Kodi 实测流信息回写至 `emby_*.db`；多版本选择支持优先本地 SMB / 最高分辨率，并在同档位按 `DV > HDR10+ > HDR/HLG > SDR` 与 `REMUX` 优先。
4. **海报限宽缓存与健康体检分页卡片仪表盘**（`ce_opt/artwork.py`、`ce_opt/maintenance.py`、`ce_opt/yoemby_health_dashboard.py`）
   - 海报 307 重定向与批量预缓存统一限宽（800/1920/480px）和质量上限（85），保留 PNG 透明通道；`artworkcache` 补齐 WebP 尺寸解析并支持可选精简 5 分钟普通章节书签（保留片头片尾跳过）。
   - 接入 3 页 × 2×2 健康体检分页卡片仪表盘（`script-yoemby-health.xml`，支持插件根目录直达与完整中英文 i18n）：自动匹配 YoPlayer 厚磨砂覆写窗口，支持存储分布、`Textures13.db` 孤儿缩略图只读审计与安全清理、媒体库与存量徽标补全、Kodi 21 `curlclienttimeout` 与 `filecache.*` 只读体检、一键维护修复与原始报告查看。
5. **CoreELEC 纯观影轻装模式与 10-Foot 界面收口**（`ce_opt/lite.py`、`resources/settings.xml`、`resources/skins/default/1080i/`）
   - `black.*` 15 个黑屏文件按扩展名首次按需懒加载；未开启主题/影院模式时不启动 `monitor_Themes` 常驻线程、跳过每部电影/剧集的 Emby Theme/Trailer 冗余同步请求、不再自动复制 `rollback/`。
   - 隐藏 4 个无用设置分页与 11 个转码/远程/分页/旧压缩分组；全部可见设置项实现 100% 中英文 `label` + `help` 覆盖，轻装模式下自动可逆隐藏被屏蔽右键项与客厅高危物理删片项；全部插件弹窗统一收敛为中性黑曜石 + 高对比白底聚焦（不覆盖 YoPlayer 皮肤同名覆写）。

## 安装方式

### 方式一：Kodi 内直接安装（推荐）
1. 前往本仓库 [Releases](https://github.com/yyhoworks/YoEmby/releases) 下载最新 `plugin.service.emby-next-gen-12.4.24-yoemby-ce*.zip`。
2. 在 CoreELEC / Kodi 中进入 **插件 → 从 ZIP 文件安装**，选择压缩包覆盖安装。
3. 重启 Kodi（或 SSH 执行 `systemctl restart kodi`），即可在 **YoEmby 设置 → YoEmby 优化** 中查看与管理。

> [!WARNING]
> **防止被上游官方仓库自动覆盖为 `12.5.x` 触发清库**：
> YoEmby 为兼容 YoPlayer 契约锁定了 `id="plugin.service.emby-next-gen"` 与 `version="12.4.24"`。如果 Kodi 同时启用了上游 `repository.emby.kodi` 仓库，Kodi 可能会自动将 YoEmby 覆盖升级到上游 `12.5.x`（触发强制清空视频/音乐库并重新同步）。安装 YoEmby 后请务必：
> - 在 **YoEmby 插件信息页关闭「自动更新」**，或直接卸载/禁用 `repository.emby.kodi` 仓库；
> - 也可在 **YoEmby 健康体检** 中查看只读防覆盖状态提示。

### 方式二：开发者本地校验与一键部署

```powershell
# 运行守卫校验（版本锁、11 表契约、语法、上游 Diff 审计、160 项单元测试）
python .\scripts\verify_guardrails.py

# 打包并自动执行 ZIP 完整性与退役文件门禁校验
python .\scripts\package_release.py --tag ce14

# 通过打包+守卫校验并原子部署插件到 CoreELEC（自动轮转保留最近 5 份远端备份）
.\scripts\deploy_to_ce.ps1

# 只读巡检 CoreELEC 内存、数据库体积与最近 Emby 日志
.\scripts\inspect_ce.ps1
```

## 目录结构

```text
YoEmby/
├── AGENTS.md                        # 项目硬规则（防屎山、禁动 CE/UI、契约红线）
├── plugin.service.emby-next-gen/    # 核心插件源码（基线 tag: upstream-12.4.24）
│   └── ce_opt/                      # CoreELEC 专有优化收口目录（19 个职责单一纯模块）
├── docs/
│   ├── BASELINE_AUDIT.md            # 实测硬件/数据库基线、YoPlayer 契约红线与瓶颈审计
│   └── CE_CHANGES.md                # 定制改动账本（触碰文件、回退开关、实测对比）
├── scripts/
│   ├── verify_guardrails.py         # 11 表契约守卫 + 语法校验 + 上游 Diff 审计 + 单测入口
│   ├── package_release.py           # 确定性 ZIP 打包 + SHA-256 + 自动门禁核验
│   ├── deploy_to_ce.ps1             # 打包校验 -> 停 Kodi -> 轮转备份 -> 原子部署 -> 启动
│   └── inspect_ce.ps1               # 只读采集 CE 内存、数据库体积、最近日志与异常
├── tests/                           # 160 项纯 Python 本地单元测试
└── README.md
```

## 开源协议与致谢

本项目基于 [MediaBrowser/plugin.video.emby](https://github.com/MediaBrowser/plugin.video.emby) (`plugin.service.emby-next-gen` v12.4.24，作者 `quickmic`)，延续原项目 **GPL-2.0** 协议（见 `addon.xml`）。
