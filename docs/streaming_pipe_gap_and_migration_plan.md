# liveHub《单一调度器 + 独立双管道》架构差异分析与工程改造方案

> **交付路径**：`/Users/marvin/Documents/liveHub/docs/streaming_pipe_gap_and_migration_plan.md`  
> **对照基准**：`revised_target_architecture.md`（《单一调度器 + 独立双管道（Web 常开镜像 + OBS 可插拔三通道）》核心架构原则、3 个正交解耦状态机、5 个核心执行阶段、6 项核心改造动作）及《单一调度器 + 纯管道流》4 条用户补充要求。  
> **编写依据**：对 `/Users/marvin/Documents/liveHub` 仓库现有源码的逐行静态核查 + 仓库只读命令行实测基线（2026-12-09）。

---

## 1. 文档定位与只读基线声明

### 1.1 文档定位
本报告为 `/Users/marvin/Documents/liveHub` 系统的**只读架构审计与工程迁移蓝图**。本文档聚焦当前系统实际运行代码与《单一调度器 + 独立双管道（Web 常开镜像 + OBS 可插拔三通道）》目标架构之间的全部结构性差异、跨模块连带缺陷、既有配置与测试债务，并给出可直接落地的模块/文件级工程改造规格、协议契约及分阶段门禁路线图。

### 1.2 只读约束与证据边界声明
1. **严格只读，零源码改动**：本阶段仅在 `/Users/marvin/Documents/liveHub/docs/` 下新增本规划文档，未修改、删除或覆盖仓库内任何既有源码、配置文件、数据库、Bundle 资产或测试文件。
2. **严格区分两类事实**：
   - **实测命令结果**：仅指第 2 章中通过真实执行命令行工具观测到的退出码、耗时、计数与原始输出（已通过前后 `git status` 与核心状态文件/数据库 SHA-256 校验确认零副作用）。
   - **静态源码核查结论**：第 3 章与第 4 章中所有模块行为、调用链、竞态风险及缺口结论，均基于对应路径、行号与符号的逐行源码核查，不存在未核实目录结构即下结论的情况。
3. **测试“假绿”警示**：尽管当前 `pytest` 全量套件通过率为 `599 passed, 103 skipped`（`0 failed`），但源码核查确认多组关键流式/音频/状态机测试存在过度 `monkeypatch` 打桩、错误音量单位断言或空 `pass` 用例，**绝不代表系统已满足目标架构**（详见 2.3 节）。

---

## 2. 仓库实测基线记录

> **实测时间戳**：2026-12-09 00:36–00:39 CST（2026-12-08T16:36–16:39Z）  
> **运行环境**：macOS，`PYTHONPATH=src`，`.venv`（Python 3.13.12）；因沙箱限制 `.venv/bin/python` 符号链接，所有只读命令在 `BypassSandbox=true` 下执行且通过 `--basetemp=/tmp/livehub_pytest_ro` 隔离临时目录。

### 2.1 只读检查汇总矩阵

| 序号 | 检查项 | 实测命令 | 退出码 | 实测结果摘要 |
|---|---|---|---|---|
| 0 | 仓库既有脏状态基线 | `git -C /Users/marvin/Documents/liveHub status --short` | `0` | 仓库基线已存在 **141 项**未提交变更（`42 M`, `85 D`, `1 m`, `13 ??`） |
| 1 | 后端 Pytest 全量套件 | `PYTHONPATH=src .venv/bin/python -m pytest -q --basetemp=/tmp/livehub_pytest_ro` | `0` | **599 passed, 103 skipped, 1 warning**，耗时 `5.83s`，`0 failed` |
| 2 | 静态架构守卫 | `PYTHONPATH=src .venv/bin/python scripts/guard_all.py` | `0` | **ALL PASS**（G1–G7 全部 `PASS`，反假绿自检 `7/7 DETECTED`） |
| 3 | Ruff 静态 Lint 检查 | `.venv/bin/ruff check src tests scripts` | `1` | **286 errors**（涉及 29 个文件，170 可自动修复）；其中 `src/` 占 **91 errors** |
| 4 | Mypy 静态类型检查 | `.venv/bin/mypy src` | `127` | **未安装**（`.venv/bin/mypy` 不存在，系统 `PATH` 亦无 `mypy`） |
| 5 | Web 前端 TypeScript | `cd /Users/marvin/Documents/liveHub/web && npx tsc --noEmit` | `0` | **0 errors, 0 warnings**（编译期类型检查干净通过） |
| 6 | 只读不变性复验 | `git status --short` + SHA-256 diff | `0` | `GIT_STATUS_UNCHANGED=1`、`CHECKSUMS_UNCHANGED=1`（零文件污染） |

### 2.2 基线明细拆解

#### 2.2.1 Git 既有脏状态分布（141 项）
执行 `git status --short` 记录到基线原本即包含正在演进中的重构工作区状态：
- **已追踪修改（`42 M`）**：含 `bundles/active_bundle.json`、`config/scenes.json`、`docs/specs/streaming-pipe-redesign.md`、`.scratch/streaming-pipe-redesign/issues/12-e2e-streaming-pipe.md`、`13-e2e-preview-mirror.md`，以及 `src/` 下 10 个文件、`src/console/` 下文件、`tests/` 下 20 个文件、`web/src/` 下 5 个文件。
- **已追踪删除（`85 D`）**：`docs/` 目录下历史文档及 `src/console/pages/dist/assets/index-BQm9Uq4C.js`。
- **子模块变更（`1 m`）**：`vendor/dyhub`。
- **未追踪文件（`13 ??`）**：`.scratch/architecture_analysis.md`、`.scratch/spec_compliance_analysis.md`、`CLAUDE.md`、`src/broadcast_director/bundle_playback_state.py`、`src/console/pages/dist/assets/index-CIwZpi6L.js`、`test_talent_scheduling.py`、`test_talent_scheduling_detailed.py`、`tests/integration/test_e2e_integration.py`、`tests/integration/test_streaming_pipe_e2e.py`、`tests/unit/test_bundle_playback_state.py`、`tests/unit/test_bundle_selector.py`、`tests/unit/test_global_audio_ducking.py`、`tests/unit/test_streamer_switch_bundle.py`。

> 关键状态文件与 SQLite 数据库（`bundles/active_bundle.json`、`config/scenes.json`、`data/broadcast_director_b.db*`、`data/content_factory_a.db*`、`livehub.db`）在实测前后 SHA-256 完全一致。

#### 2.2.2 Pytest 103 条 Skip 分解
- **94 条环境依赖跳过**：`real backends unconfigured: MING_TTS_GGUF, FLASHHEAD_MODEL_DIR, FLASHHEAD_RUNNER, EXIFTOOL_BIN, LIVEHUB_BENCH_JSON — explicit skip, not a pass`（本机无推理/TTS/ExifTool 真实后端）。
- **9 条硬件 / 72h 灰度 OPEN 门禁显式跳过**：
  - `tests/contract/test_index_manifest_capacity.py:250`（RV-01/TC-V5-03：ExifTool + 验标 CLI）
  - `tests/contract/test_index_manifest_capacity.py:256`（RV-04/TC-V14-01：GPU/torch 720p 吞吐）
  - `tests/fault_injection/test_bundle_integrity.py:284`（V9 并发 `os.replace` 压测）
  - `tests/integration/test_ab_pipeline.py:315`（RV-B10：真实 OBS / DyHub / LiveTap）
  - `tests/integration/test_ab_pipeline.py:323`（RV-B11：CP-09 `env='LIVE'` SLA 采样）
  - `tests/integration/test_ab_pipeline.py:331`（RV-B12：浏览器 LCP/INP/CLS + 并发 `os.replace`）
  - `tests/integration/test_ab_pipeline.py:339`（RV-B13：72h 灰度观测与 Go sign-off）
  - `tests/label_verify/test_label.py:197`（GPU/torch + ExifTool 写标/转码/回读）
  - `tests/label_verify/test_label.py:202`（GPU/torch 720p 吞吐 V14）

#### 2.2.3 Ruff Lint 错误分布（286 errors / `src/` 91 errors）
- **全仓（`src tests scripts` 共 286 处）**：`101 F401`（未使用导入）、`62 E501`（超长行）、`51 I001`（导入顺序）、`32 F841`（未使用变量）、`20 F811`、`6 B007`、`4 F821`、`4 B905`、`2 F541`、`2 B904`、`1 E731`、`1 E402`。
- **`src/` 目录（91 处）**：`33 E501`、`18 F401`、`13 I001`、`10 F841`、`5 F811`、`4 F821`、`2 F541`、`2 B904`、`2 B905`、`1 E402`、`1 B007`。
- **高危 `F821` 未定义名称（4 处，位于 `src/content_factory/generation_provider.py:41,50,57,63`）**：`progress` / `script_done` / `done` / `error` 未加引号或 `Literal[...]`。
- **主要重灾文件**：`tests/test_p0_scheduling_core.py` (14)、`tests/integration/test_e2e_integration.py` (12)、`tests/test_smooth_transition.py` (12)、`tests/test_bundle_state_machine.py` (8)、`tests/test_manifest_fields.py` (8)、`tests/test_three_layer_fallback.py` (8)、`src/broadcast_director/api.py` (7)、`tests/unit/test_streamer_switch_bundle.py` (7)。

### 2.3 为何 `599 passed` 存在“测试打桩假绿”（精确源码证据）

1. **流式管线端到端测试绕过真实执行链与状态耦合**：
   - `tests/integration/test_streaming_pipe_e2e.py:76-129` 与 `tests/ab_support.py:220-240` 手工将 `opening`/`music`/`ending` 注入 `indexes["by_clip_id"]` 以躲避 `scheduler.prepare()` 抛 `ValueError`，同时对 `streamer.switch_clip`、`streamer.play_music_clip`、`streamer._obs_streaming`、`streamer._start_streaming`、`streamer._get_director`、`streamer.snapshot` 做了全量 `monkeypatch` 替换，掩盖了真实代码在无 OBS 环境下阻断 WebSocket 推送、`play_music_clip` 暗自调 `StartStream` 以及 `start_streaming` 不对齐音画游标的事实。
2. **音频鸭降与跨槽淡化测试固化了错误实现**：
   - `tests/unit/test_global_audio_ducking.py:88,112,177,206` 断言 `streamer.play_general_audio` 向 `_set_volume_with_retry` 传入 `-0.2`（把 `-12 dB / 60` 当成了归一化线性值，而 OBS v5 `SetInputVolume.volumeDb` 真实单位是 dB，`-0.2 dB` 几乎无衰减），并用 `Mock()` 接收 `director._crossfade_audio(source, fade_ms=120)`，掩盖了 `ObsDirector._crossfade_audio(self, from_slot: int, to_slot: int)` 真实签名为两个位置整型参数、在真实对象上必抛 `TypeError` 的严重缺陷。
3. **规则与状态机测试存在空 `pass` 占位与过时路径，且多组契约测试紧耦合旧实现**：
   - `tests/test_video_audio_rules.py:184-222` 中多条核心用例以 `pass` 跳过真实校验；`tests/unit/test_streamer_switch_bundle.py` 与 `tests/test_bundle_state_machine.py` 存在空断言或面向废弃方法的旧契约；`tests/test_ducking_strategy.py:72,116-125` 同样固化了 `-0.2` dB 与 `_crossfade_audio` 错误假设。
   - `tests/unit/test_bundle_playback_state.py`（`L82, L208-210, L307-309, L317-330, L377`）、`tests/unit/test_b_playback_dispatch.py:29-35`、`tests/unit/test_dyhub_bridge.py:87-93,118`、`tests/unit/test_ws_dispatch_results.py:62-84`、`tests/unit/test_stream_live_media.py`、`tests/test_p0_scheduling_core.py` 等目前断言的是旧版“跳过 `OPENING`/同步直出 `switch_bundle`/`decide()` 内限流/视频槽有声”，改造时必须随阶段同步升级。

---

## 3. 与目标架构的全面差异分析

### 3.1 对照《单一调度器 + 纯管道流》4 条用户补充要求

| 补充要求 | 现状代码精确核实（文件路径、行号与符号） | 符合度 | 核心差距 |
|---|---|---|---|
| **1. 服务启动“单一调度器”即启动，默认按配置默认场景调度；接收外部事件（真实互动/Web 手动模拟），无事件时运行自调度/冷场策略保证不间断播放** | 1. `src/broadcast_director/api.py:818-860`：仅当 `active_bundle.json` 命中的场景 `matched.configured == True` 才构建 `SceneController`。当前 `bundles/active_bundle.json:3` 为 `v-test-e2e-bundle`（`extra.scene: "talent"`），既不在 `config/scenes.json` 中，且默认场景 `ecommerce`（`config/scenes.json:3-14`）指向磁盘不存在的 `v-BND05b48-426ae8d4e7cf`，导致冷启动后 `state.scene_controller` 直接为 `None`。<br>2. 无事件时：`BundlePlaybackState`（`bundle_playback_state.py:131-166`）无内部时钟推进 `opening → main` 与 `main` 自调度轮播，仍靠 `streamer.watch_media`（`streamer.py:1233-1285`）依赖 OBS 才触发 `on_main_clip_ended`。<br>3. `bundle_playback_state.py:259` 切走时置 `ENDING` 后永不复位回 `IDLE`，二次切回同 bundle 直接返回 `[]`（永久死锁）。<br>4. 外部事件：`api.py:1264-1315` 中 `decide()` 未接入 `intent` 切片选择与 `rules.match`，且 `dyhub_bridge.to_event_fields()`（`dyhub_bridge.py:113-147`）产出 `enter/like/gift/follow` 与 `intent_to_trigger` 键名不对齐。<br>5. 冷场：`bundle_state_machine.py:552-555` 未传入/维护 `last_cold_switch_ms`，`selector.py:300` 对 `disabled` 退化成 `round_robin`。 | **严重不符** | 冷启动大概率 `scene_controller=None`；无 OBS 时切片永远不推进；重入死锁；`intent`/规则未接入；冷场防抖与 `disabled` 失效 |
| **2. 执行层，它来执行播放** | 仓库不存在独立执行层模块。动作执行函数 `execute_action()`（`api.py:666-787`）直接调用 `streamer.switch_clip` / `play_music_clip` / `play_general_audio` 操控 OBS；`StreamRuntime`（`streamer.py:91-109`）仅存 OBS 视角字段（`current_clip`、`streaming`、`pending_restore`），没有独立于 OBS 的音画状态、`duration_ms` 游标与时钟。 | **严重不符** | 缺少 `PlayoutExecutor` 与 `PlayoutClock`，调度输出直接绑死 OBS 物理执行 |
| **3. 执行层播放的音视频直接推 Web 端；Web Preview 直接镜像渲染；`/api/stream/start` 与 `/api/stream/stop` 只管推不推向 OBS；双管道接收数据完全一致** | 1. `api.py:718,730,739`：`execute_action` 在 `streamer.*` 返回 `accepted=True` 后才调用 `_publish_play()`；无 OBS 时 `accepted=False`，Web 端收不到任何 `play` 帧。<br>2. `streamer.py:844-855`：`play_music_clip` 在未调用 `/api/stream/start` 时暗自检查 `_obs_streaming() is False` 并调用 `_start_streaming()` 强开推流。<br>3. `api.py:918`：`_status_cadence_loop` 仅在 `snapshot.get("streaming") is True` 时才发 WS `status` 帧；`api.py:997` WS 握手只发 `{"ready": bool}` 不发当前音画快照与游标。<br>4. `web/src/pages/ConsoleB.tsx:606-612` 收到 `streaming === false` 主动暂停 `<video>`；前端完全没有 `<audio>` 元素，`play_music` 被当作 `play` 帧喂给 `<video>` 触发 404，`play_general_audio` 则根本不发 WS 帧（`api.py:748`）。<br>5. `post_stream_stop`（`api.py:2118`）置 `user_stopped=True` 后，后续调度动作仍继续操作 OBS 甚至被 `play_music_clip` 重新 `StartStream`。 | **严重不符** | OBS 关闭时 Web Preview 失明；`start`/`stop` 边界被击穿；双管道音视频内容、格式、时机均不一致 |
| **4. OBS 双视频管道必须静音播放，且需加一个独立音频管道播放音频** | 1. `obs_client.py:33-37` 仅定义了 `媒体-A`、`媒体-B` 两个视频源，全仓不存在任何独立音频源（无 `BGM` 源、无 `GENERAL_AUDIO` 源）。<br>2. `obs_client.py:860-863`（`_switch_dual_buffer`）在旧源 `MEDIA_ENDED` 时直接 `_set_volume_with_retry(new_source, 0.0)`，未到结尾则调 `_crossfade_audio(old, slot)` 同样将新视频槽音量推至 `0.0 dB`（有声）；`L697` 与 `L887`（单缓冲模式）也强设 `0.0 dB`；`FullObsClient` 权限集中甚至缺失 `SetInputMute`（`obs_client.py:49-70`）。<br>3. `streamer.py:823`（`play_music_clip`）把 `.mp3` 写进视频槽 `slots[0]`；`streamer.py:1705-1742`（`play_general_audio`）把互动音频切进视频 `standby` 槽并调用 `director.switch()`，**直接把直播视频画面顶替成黑屏音频源**；且传 `-0.2 dB` 及触发 `_crossfade_audio` `TypeError`。 | **完全不符** | 视频槽未强制静音且持续反静音至 `0.0 dB`；无独立音频管道；音乐与通用互动音频直接抢占视频槽位破坏画面 |

---

### 3.2 对照《核心架构原则表》（4 个层级职责与边界约束）

| 层级 / 组件 | 目标职责 | 目标边界约束（绝不做的事） | 现状越界与缺失（精确代码位置） |
|---|---|---|---|
| **单一调度器 (`SceneController`)** | 服务启动即自动启动，加载默认场景并永续调度：接收外部事件（真实互动 / Web 模拟），无事件时运行自调度 + 冷场策略，产出 `ScheduleAction` | **不碰 OBS、不关心推流开关、不依赖 OBS 回调** | 1. 依赖 `streamer.watch_media`（OBS `MEDIA_ENDED`）通过 `_CLIP_ENDED_HOOK` 反向回调 `_dispatch_clip_ended`（`api.py:790-805,896-898`；`streamer.py:1277-1280`）。<br>2. `decide()` 事后调 `scheduler.prepare/switch`（`api.py:1318-1337`），`scheduler.switch()`（`scheduler.py:103`）内部又调用 `RestrictedObsClient().call("GetCurrentProgramScene")` 探测 OBS。 |
| **执行层 (`Playout Executor`)** | 统一执行播放与内部时钟推进：依据 `manifest` 的 `duration_ms` 维护唯一真相（当前视频、当前音频、`cursor_ms`、`audio_cursor_ms`），切片到期触发调度器推进下一片；每次播放变更同时广播给两个独立管道 | **零选片/调度逻辑；不因为 OBS 关闭而停播** | 1. 仓库中无 `PlayoutExecutor` 与 `PlayoutClock`。<br>2. `execute_action()`（`api.py:666-787`）同步调 `streamer.*` 并强依赖其返回 `accepted=True`。<br>3. `shared_core/manifest.py:39-63`（`build_manifest`）和 `bundle_importer.py:656-680`（`import_materials`）丢弃了视频切片 `duration_ms`，导致执行层无精确时长依据。 |
| **管道 A：Web Preview（常开镜像）** | 通过 WebSocket 订阅执行层音视频播放指令，连接即同步当前快照与游标，直接镜像渲染（静音双 `<video>` + 独立 `<audio>` 轨） | **零本地调度；不受 `/api/stream/start` 和 `/api/stream/stop` 影响，服务启动即实时镜像** | 1. `ConsoleB.tsx:606-612` 在 `streaming===false` 暂停视频，未开流时展示阻断提示（`L1112-1114`）。<br>2. `ConsoleB.tsx` 无 `<audio>` 播放器；`preview.py:31` 拒绝 `.mp3/.wav`；`preview.py:312` 拒绝 `/api/preview/{bundle_version}/{clip_id}` 且无 `/api/preview/general/{event_type}`。<br>3. `console/shell.py` 无 `/ws` 代理；`console/routes.py` 漏配 `/api/scene/` 导致 `PATCH /api/scene/{scene}/config` 404。 |
| **管道 B：OBS 推流管道（开关控制）** | 仅受 `/api/stream/start`（接通并同步音画及游标）与 `/api/stream/stop`（断开）控制；OBS 内部采用 2 个静音视频槽 + 1 个独立音频管道 | **不反向控制调度器、不选片、不影响 Web 预览** | 1. 缺乏 `obs_pipe_enabled` 闸门；`play()`（`streamer.py:710-720`）、`play_music_clip()`（`L844-855`）和 `play_video_clip()`（`L983-994`）暗自调 `_start_streaming()` 与 `SetCurrentProgramScene`。<br>2. `start_streaming()`（`streamer.py:1068-1161`）仅从 `0ms` 加载单一 clip，不 seek `cursor_ms`，不同步 BGM 与 `audio_cursor_ms`。<br>3. 无独立音频源，视频双槽强设 `0.0 dB`。<br>4. `watch_media` 反向驱动 `_CLIP_ENDED_HOOK`。 |

---

### 3.3 对照 3 个正交解耦状态机

#### 3.3.1 状态机 1：单一调度器 Bundle 状态机（`BundlePlaybackState` + `SceneController`）
- **目标流转**：
  `IDLE` →（`enter_initial_bundle` / `switch_bundle`）→ `OPENING`（发 `play_clip(opening, muted=true)` + `play_music(bgm)`）→（`opening` 内部时钟到期）→ `MAIN_LOOP`（`AUTO_LOOP` 主片段轮播 / 全局事件音频鸭降播报 / 切片或 bundle 事件）→（外部切 bundle 或冷场阈值）→ `ENDING`（发 `queue_ending(ending, muted=true)`）→（`ending` 内部时钟到期）→ `TRANSITIONING`（发 `obs_transition` + `switch_bundle`）→ 旧机复位 `IDLE`，新机进入 `OPENING`。
- **现状断点**：
  1. **跳过 `OPENING`**：`bundle_playback_state.py:136,158` 在 `on_enter_bundle()` 内刚置 `OPENING` 随即同步改为 `MAIN_LOOP`，根本没有 `on_opening_ended()`，也无法在 `opening` 播完后自动切出第一个 `main` 切片。
  2. **同步并发绕过 `ENDING` 等待**：`bundle_playback_state.py:254-286` 的 `request_switch()` 在一次同步调用中直接连续发射 `queue_ending`、`obs_transition` 与 `switch_bundle`，`ending` 视频刚下发就被 `switch_bundle` 立即切入新 bundle 覆盖，从未等待 `ending` 播放结束；`_dispatch_clip_ended`（`api.py:802-803`）对 `ending_clip_id` 直接 `return`，彻底无人推进 `ending` 结束。
  3. **永久重入死锁**：`bundle_playback_state.py:259` 将离开的 bundle 置为 `BundlePhase.ENDING`，但 `SceneController._activate_new()`（`bundle_state_machine.py:492-505`）切离旧机时从不复位其 `phase`。当冷场轮播或用户关键词第二次切回该 bundle 时，`on_enter_bundle()` 第 `133` 行 `if self.phase != BundlePhase.IDLE: return []` 直接静默返回空列表，彻底停播。
  4. **缺角 Bundle 阻塞**：`bundle_playback_state.py:121-129` 在 `__init__` 强制要求四角色（`music`/`opening`/`ending`/`main`）齐全否则抛 `ValueError`，导致仅含 `main` 切片的 A 侧/测试 bundle 无法挂载到 `SceneController`。

#### 3.3.2 状态机 2：OBS 推流管道开关状态机
- **目标流转**：`OBS_OFF`（默认关闭，`obs_pipe_enabled=False`）→（`POST /api/stream/start`）→ `OBS_SYNCING`（读取 `PlayoutSnapshot` 对齐双静音视频槽游标 + 独立音频轨游标/鸭降）→（`StartStream` 成功，置 `obs_pipe_enabled=True`）→ `OBS_STREAMING`（持续订阅执行层广播）→（`POST /api/stream/stop`）→ `OBS_OFF`（`obs_pipe_enabled=False` + `StopStream`）。
- **现状断点**：
  1. 无 `obs_pipe_enabled` 闸门变量与 `OBS_SYNCING` 过渡态；`streamer._RUNTIME.streaming` 直接镜像 OBS 推流状态（`GetStreamStatus`）。
  2. `play_music_clip`、`play_video_clip` 绕过 `/api/stream/start` 擅自 `StartStream` 与 `SetCurrentProgramScene`。
  3. `post_stream_stop` 置 `user_stopped=True` 仅在 `supervise()`（`streamer.py:1290`）生效，**完全不阻断 `execute_action()` 下发 `switch_clip` / `play_music_clip` / `play_general_audio` 到 OBS**。

#### 3.3.3 状态机 3：Web Preview 管道状态机
- **目标流转**：`MIRRORING`（常开纯镜像）：连接 `/ws` 即接收首帧快照对齐 `video`、`audio`、`cursor_ms`、`audio_cursor_ms`，随后实时消费 `video_play` / `audio_play` / `audio_duck` / `audio_restore` / `general_audio` / `status`，不受 `OBS_OFF`/`OBS_STREAMING` 影响。
- **现状断点**：
  1. `/ws` 握手仅发送 `{"ready": bool}`（`api.py:997`），断开重连或页面刷新无法立刻续播当前片段与进度。
  2. `_status_cadence_loop`（`api.py:918`）在未推流时不推送 `status`。
  3. `ConsoleB.tsx:606-612` 在 `streaming === false` 时主动调用 `video.pause()`，直接破坏常开镜像语义。

---

### 3.4 对照 5 个核心执行阶段

| 执行阶段 | 目标设计要求 | 现状代码实际行为与断点 |
|---|---|---|
| **阶段 1：服务启动** | `lifespan` 先建立 `WsHub` → 启动 `PlayoutExecutor` + `PlayoutClock` → 启动 `SceneController` 进入默认场景初始 bundle → 播 `opening` + `bgm` → Web 立即镜像；OBS 闸门=OFF | 1. `api.py:859` `enter_initial_bundle()` 在 `L861` `WsHub()` 构造之前执行，首波 `opening` 与 `music` 动作在 `execute_action()`（`L692-694`）因 `ws_hub is None` 被静默丢弃。<br>2. 默认场景 `ecommerce` 配置指向不存在的 bundle 且当前 `active_bundle.json` 为 `v-test-e2e-bundle`，致 `state.scene_controller` 启动为 `None`。<br>3. 若勉强触发 `enter_initial_bundle()`，`play_music_clip` 会强连 OBS 并报错或暗自开流。 |
| **阶段 2：开始推流** | `POST /api/stream/start` 读取 `PlayoutExecutor.snapshot()`（`video@cursor_ms`, `audio@audio_cursor_ms`）→ OBS 静音视频槽 seek `cursor_ms` + 独立音频轨加载 `bgm` 并 seek `audio_cursor_ms` → `StartStream` + 闸门=ON | `post_stream_start`（`api.py:2091-2105`）调用 `_ensure_scheduler_active(s)` 后直接调 `streamer.start_streaming(current_clip_id, ...)`：视频从 `0ms` 开始不 seek、不加载音频轨、若 `current_clip_id` 为 `None` 仅开空流、无 `obs_pipe_enabled` 原子回滚。 |
| **阶段 3：外部事件输入** | `/api/event` 或 DyHub 回调 → 全局互动事件发射 `play_general_audio`（Web 播独立互动音并鸭降 BGM，OBS 闸门=ON 时独立音频轨鸭降并播报）；切片或切 bundle 规则命中则依序执行 | 1. `api.py:748` `play_general_audio` 不进 `_action_collector`、不发 WS 帧；当未命中切 bundle 时，`decide()`（`api.py:1309`）将已成功播报互动音频的事件误判为 `status="unmatched"`。<br>2. `dyhub_bridge.to_event_fields()` 默认不开启 `infer_intent`（`DYHUB_INFER_INTENT=false`），即便开启，`realism._infer_intent` 返回 `welcome`/`thanks`/`smalltalk` 等值，而 `api.py:1267` `intent_to_trigger` 期待 `user_enter`/`user_like`/`user_gift`/`user_share`/`user_follow`，二者断层。<br>3. `decide()` 完全未接入 `selector.pick_composed_with_reason()`（`intent` 选片）与 `s.rules.match()`。<br>4. 切 bundle 触发后，`api.py:1332` `scheduler.prepare(cid, clip_indexes)` 对 `opening`/`ending`/`music`（不在仅收录 `main` 的 `by_clip_id` 索引中）必抛 `ValueError`，导致 `decide()` 返回 `degraded`。<br>5. OBS 侧 `play_general_audio` 传 `-0.2 dB`、调 `_crossfade_audio(source, fade_ms=120)` 必抛 `TypeError` 且占视频槽。 |
| **阶段 4：无事件自调度/冷场** | 无事件时 `PlayoutClock` 推动 `main` 轮播；1s Tick 检测 `bgm` 剩余 ≤ `cold_scene_trigger_ms` 且满足 `cold_scene_min_interval_ms` → 播 `ending` 完整结束后切换下一 bundle | 1. 无 `PlayoutClock` 驱动 `main` 轮播。<br>2. `SceneController._pick_next_bundle_cold()`（`bundle_state_machine.py:552-555`）从未向 `selector.pick_next_bundle_cold()` 传递 `last_cold_switch_ms`（永远默认 `0`，最小间隔防抖完全失效）。<br>3. `selector.py:300` 对 `strategy == "disabled"` 走 `else` 分支降级为 `round_robin`，导致无法关闭冷场自动切换。<br>4. `request_switch()` 不等 `ending` 播完且退出后 `phase` 不复位，二次切换死锁。 |
| **阶段 5：停止推流** | `POST /api/stream/stop` → 置 `obs_pipe_enabled=False` + `StopStream`；调度器与执行层继续永动，`main_2` 照常推送给 Web Preview 镜像，不再推向 OBS | `post_stream_stop`（`api.py:2118`）仅置 `user_stopped=True` 并停流；此后任何调度事件仍调用 `streamer.*` 驱动 OBS 切源，甚至在切 bundle 播 `play_music_clip` 时重新把 OBS 拉起推流；同时 `ConsoleB.tsx:606` 主动暂停 Web 端视频预览。 |

---

### 3.5 对照 6 项核心改造动作（精确锚点汇总）

| 改造动作 | 现状代码精确文件路径、行号与符号 | 严重度 | 根因总结 |
|---|---|---|---|
| **1. 建立执行层内部时钟，彻底斩断对 OBS `MEDIA_ENDED` 的依赖** | `src/broadcast_director/streamer.py:50,1233-1285` (`_CLIP_ENDED_HOOK`, `watch_media`)；`src/broadcast_director/api.py:666-787` (`execute_action`), `L790-805` (`_dispatch_clip_ended`), `L896-902` (`set_clip_ended_hook`)；`src/shared_core/manifest.py:39-63` (`build_manifest`)；`src/broadcast_director/bundle_importer.py:656-680` (`import_materials`) | **高危** | 缺少 `PlayoutExecutor`/`PlayoutClock`；视频切片 `duration_ms` 在 `build_manifest` 与 `import_materials` 均未透传，无从计算内部切片时钟 |
| **2. 分离“执行层广播”与“OBS 推流管道闸门”** | `src/broadcast_director/api.py:373-388,689-743` (`WsHub._broadcast`/`publish`, `execute_action`), `L859-863` (`lifespan` 顺序), `L918` (`_status_cadence_loop`), `L991-1002` (`ws_play_log`), `L2071-2126` (`post_stream_start`/`stop`)；`src/broadcast_director/streamer.py:710-720,844-855,983-994,1068-1161` (`play`, `play_music_clip`, `play_video_clip`, `start_streaming`) | **高危** | `execute_action` 强绑定 OBS 成功才发 WS；`play`/`play_music_clip`/`play_video_clip` 等隐式调用 `_start_streaming()`；`lifespan` 先启动调度后建 `WsHub`；`WsHub` 存在无锁遍历与 `loop.is_closed()` 竞态；缺 `obs_pipe_enabled` 闸门与 `/ws` 连接快照 |
| **3. OBS 改造成真正的三通道（2 静音视频槽 + 1 独立音频轨）** | `src/broadcast_director/obs_client.py:36-37,49-70,647,669-698,713,860-863,887` (`ObsDirector`, `FullObsClient`, `prepare`, `_prepare_single_buffer`, `_switch_dual_buffer`, `_switch_single_buffer`, `_set_scene_transition`)；`src/broadcast_director/streamer.py:580,823,1502,1620,1700-1766` (`play_music_clip`, `play_general_audio`, `_crossfade_audio`) | **高危** | 无独立音频源；视频双槽在 `_switch_dual_buffer` 与单缓冲模式（`L697,L887`）被强制恢复 `0.0 dB`；音乐与通用音频抢占视频槽；`_crossfade_audio` 7 处错误签名 `TypeError`；`-0.2 dB` 单位错误；硬编码 `/home/admin/...` |
| **4. Web 预览同步支持“静音视频 + 独立音频轨”** | `src/console/preview.py:31,34,77-102,262-275,300-335` (`_ALLOWED_SUFFIXES`, `MEDIA_TYPE`, `_stream`, `handle`)；`src/console/shell.py`；`web/src/pages/ConsoleB.tsx:308,374,555,560-616,767-786,1084-1114,1189`；`web/src/pages/playback.ts`；`web/vite.config.ts` | **高危** | `preview.py` 拒音频后缀、拒 `{bundle_version}/{clip_id}` 且无 `general` 路由；`ConsoleB.tsx` 无 `<audio>`、误将 `music` 喂 `<video>`、且 `streaming===false` 时暂停视频；`shell.py` 缺 `/ws` 转发；前端直连 `:8766` |
| **5. 修复状态机死锁与 `active_bundle.json` / `state.active` 脱节** | `src/broadcast_director/bundle_playback_state.py:121-166,254-286` (`__init__`, `on_enter_bundle`, `request_switch`)；`src/broadcast_director/bundle_state_machine.py:492-505` (`_activate_new`)；`src/broadcast_director/api.py:842-845,1967-1970` (`_on_bundle_activated`)；`src/broadcast_director/streamer.py:241-311` (`_clip_path`) | **高危** | `on_enter_bundle` 跳过 `OPENING`；`request_switch` 不等 `ending`；退出后 `phase` 永不复位 `IDLE` 致重入死锁；`_on_bundle_activated` 只改 `current_bundle_version`，不刷新 `state.active`、`state.indexes` 与 `active_bundle.json` |
| **6. 清理多套调度残留与网关缺口** | `src/broadcast_director/api.py:1264-1350,1995-2047,2127-2152`；`src/broadcast_director/scheduler.py:71-107`；`src/broadcast_director/selector.py:137-410`；`src/broadcast_director/bundle_state_machine.py:552-555`；`src/console/routes.py:57-87`；`src/broadcast_director/compliance_gate.py` | **高危** | `decide()` 事后调 `scheduler.prepare/switch` 必报错；`intent`/`rules` 未接入；`selector.py` 存在 `L304-410` 死代码与 `disabled` 失效；`last_cold_switch_ms` 未传；`routes.py` 漏配 `/api/scene/`；`SAFE` 态未全面拦调度 |

---

### 3.6 跨模块连带缺陷与既有配置 / 测试债全量明细

经逐模块交叉核对，除上述 6 项主结构改造外，当前仓库存在以下**必须同步治理的连带缺陷与配置/测试债**：

1. **`manifest.json` 缺少视频 `duration_ms` 与 `clip_type` 语义透传**：
   - `src/shared_core/manifest.py:39-63`（`build_manifest`）丢弃 `c["media"]["duration_ms"]`，也未读取 `c["semantic"].get("clip_type")` / `clip_phase`；
   - `src/shared_core/content_contract.py` 当前 `validate_v2()` 对 `media` 强校验 `fps >= 24`、`width`/`height`，无法接纳音频（`music`）合同；
   - `src/broadcast_director/bundle_importer.py:675-678` 仅对 `clip_struct_type == "music"` 写 `duration_ms`（且未用 `ffprobe` 实测，回退 180000ms），对 `opening`/`main`/`ending` 视频完全不写 `duration_ms`；
   - 当前磁盘已有 bundle（`bundles/v-test-e2e-bundle/manifest.json`、`bundles/v-talent-qiansi_xi-20261206181254/manifest.json`、`bundles/v-talentda-aab9cdd5684e/manifest.json`）缺少视频切片实测 `duration_ms`。
2. **`obs_client._set_scene_transition` 参数格式不合法（`obs_client.py:647`）**：
   - 在 `obs_client.py` 中对 `SetCurrentSceneTransition` 传入了不支持的联合字段或未拆分 `SetCurrentSceneTransitionDuration`（obs-websocket v5 规范要求先 `SetCurrentSceneTransition({"transitionName": ...})` 再 `SetCurrentSceneTransitionDuration({"transitionDuration": ms})`），且需将配置中的 `"crossfade"` / `"camera_switch"` 映射为 OBS 真实存在的过渡名（如 `"Fade"` / `"Cut"`）。
3. **`streamer.py` 中 7 处 `_crossfade_audio` `TypeError` 与 `-0.2` dB 音量错误**：
   - `ObsDirector._crossfade_audio(self, from_slot: int, to_slot: int)` 接收两个整数槽位号；而 `streamer.py:580, 1502, 1702, 1713, 1729, 1745, 1766` 均错误调用为 `director._crossfade_audio(source, fade_ms=120)`（传字符串源名 + 未定义关键字参数 `fade_ms`），在非 Mock 环境下必抛 `TypeError`；
   - `streamer.py:1700` 对 `_set_volume_with_retry(source, -0.2, verify=True)` 把归一化比例当成了 dB（实际需传 `-12.0` dB）；
   - `streamer.py` 中 `play_general_audio` 对路径的探测硬编码了 `/home/admin/data/assets/general_audio` 等非跨平台/非配置路径，导致本地 macOS 开发环境无法定位通用互动音频文件。
4. **`console/routes.py` 漏配路由与 `ConsoleB.tsx` 静默吞错误**：
   - `src/console/routes.py:57-87` 只配置了 `_Rule("/api/scene/switch", "B")` 与 `_Rule("/api/scenes", "B")`，未配置 `_Rule("/api/scene/", "B")`，前端编辑冷场配置发送 `PATCH /api/scene/{scene}/config`（`api.py:1995` 已实现该后端路由）时被 Console 8765 的 `FALLBACK_PREFIX` 拦下直接返回 `404`。
   - `src/console/proxy.py:80-108,136,145` 的 `RequestsTransport` 与 `UrllibTransport` 均仅保留 `content-type` 响应头，未透传 `_RESPONSE_HEADER_WHITELIST` 里的 `x-request-id` / `cache-control` / `content-range`；`src/console/shell.py` 缺少 `@app.websocket("/ws")` 代理，迫使 `ConsoleB.tsx:555` 绕过 Console 直接硬连 `:8766/ws`（在容器/反向代理或 Vite dev 下跨域/端口不通）。
   - `web/src/pages/ConsoleB.tsx` 的 `updateColdSceneConfig` 未使用统一抛出 `ApiError` 的 `patch()` 封装且缺失 `cold_scene_trigger_ms` / `cold_scene_min_interval_ms` 编辑项；`L1189` `stream?.streaming !== false` 在 `streaming === null` 时错误禁用“开始推流”按钮。
5. **配置与资产基线脱节**：
   - `config/scenes.json:3` 将 `default_scene` 设为 `"ecommerce"`，但 `ecommerce.bundle_groups[0].bundle_version`（`v-BND05b48-426ae8d4e7cf`）不在 `bundles/` 目录中；而 `bundles/active_bundle.json:3` 指向 `"v-test-e2e-bundle"`（其 `extra.scene` 写为 `"talent"`，却不在 `config/scenes.json` 的 `talent.bundle_groups` 中）。
6. **合规状态 `SAFE` 拦截缺失、冷场提前锁死与恢复时钟漂移**：
   - `api.py` 触发 `/api/emergency_stop` 进入 `SAFE` 后，`check_cold_scene`、`_dispatch_clip_ended` / `PlayoutClock`、`post_stream_force_next`、`decide()` 均未检查 `s.gate.state != AI_LIVE` 进行全链路阻断；且 `SAFE` 期间时间继续流逝，`/api/recover` 恢复后 `music_started_at`、通用音频结束时间、冷场冷却时间与播放游标未做停机时长平移补偿，导致恢复瞬间误触发切片超时与冷场。
   - `bundle_playback_state.py:184` 在 `check_cold_scene_trigger()` 内部、`pick_next_bundle_cold()` 返回结果前就提前置 `cold_scene_triggered = True`，当 `pick_next_bundle_cold()` 返回 `None`（单 bundle 或冷却中）后该标记被永久锁死。
7. **`BState._action_collector` 并发污染、`WsHub` 竞态与 `state.conn` 共享**：
   - `api.py:1280-1306` 将 `_action_collector` 与 `_action_request_id` 直接挂在全局单例 `BState` 上，多线程并发事件或后台 1s tick 触发动作时，列表互相串写，事件响应把后台切片归因到当前 HTTP 请求。
   - `api.py:373-388,696`：`WsHub._broadcast` 未加锁复制 `self._clients` 即异步遍历发送；`publish()` 先查 `loop.is_closed()` 再调 `run_coroutine_threadsafe` 存在 TOCTOU 竞态。
8. **`dyhub_bridge` 事件类型断层**：
   - `src/broadcast_director/dyhub_bridge.py:113-147` 产出的 `kind`（`chat`/`gift`/`enter`/`like`/`follow`）与 `realism._infer_intent`（`welcome`/`thanks`/`smalltalk`）未统一映射到 `api.py:1267` 的 `user_enter`/`user_like`/`user_gift`/`user_share`/`user_follow`。
9. **`selector.py` 死代码与 `disabled` 失效**：
   - `src/broadcast_director/selector.py:304-410` 处于函数顶层 `if/else` 返回之后，属于永远不可达的重复死代码（且内部递归调用漏传后 3 个参数）；`L300` 对 `strategy == "disabled"` 未做早返回，被归入 `else` 降级轮询。
10. **测试债（见 2.3 节）**：`test_global_audio_ducking.py`、`test_ducking_strategy.py`、`test_video_audio_rules.py`、`test_ws_play_log.py`、`test_b_playback_dispatch.py`、`test_dyhub_bridge.py`、`test_ws_dispatch_results.py`、`test_bundle_playback_state.py`、`test_streamer_switch_bundle.py`、`test_stream_live_media.py`、`test_p0_scheduling_core.py`、`test_smooth_transition.py`、`test_streaming_pipe_e2e.py`、`ab_support.py` 需按阶段随契约清理与升级。

---

## 4. 模块与文件级具体工程改造方案

### 4.1 仓库分层约束（`guard_all.py` G1–G7）与全景文件清单

所有改动必须严格满足 `scripts/guard_all.py` 的 7 条静态架构守卫：
- **G1**：`src/shared_core/` 保持 100% 纯逻辑，禁止 `subprocess`、`os.system`、网络 I/O、真实文件写入及 `ffprobe` 调用。
- **G2**：`src/broadcast_director/` 禁止导入 `torch`、渲染器、TTS 或 `cv2`/生成式库。
- **G3**：依赖方向必须为严格有向无环图（DAG）：`broadcast_director` 禁止导入 `content_factory`；`console` 禁止导入 `content_factory` 或 `broadcast_director`；且包内模块禁止出现环状导入。**特别注意**（`tests/guard/ast_guards.py:249-268`）：`G3` 通过 `ast.walk` 扫描全文件 AST，包括 `if TYPE_CHECKING:` 块和函数体内的局部 `import`；因此 `playout_executor.py` **严禁以任何形式（含 `TYPE_CHECKING`）反向导入 `bundle_state_machine.py` 或 `api.py`**，必须通过 `Protocol` / 回调注入解耦。
- **G4**：T-13 隐式打标必须是媒体写入链的最后一步，禁止打标后再做转码/剥离。
- **G5**：核心审计表身份四列（`actor`、`actor_role`、`actor_source`、`request_id`）必须 `NOT NULL`。
- **G6**：`ai_label_required=false` 必须被直接拒绝，绝不静默回填为 `true`。
- **G7**：所有新建目录与文件名称必须纯 ASCII（`docs/streaming_pipe_gap_and_migration_plan.md` 已符合）。

#### 改动 / 新增 / 废弃文件全景清单

| 层级 | 文件路径 | 操作类型 | 核心职责与边界说明 |
|---|---|---|---|
| `shared_core` | `src/shared_core/manifest.py` | **改造** | `build_manifest()` 透传 `duration_ms`、`media_kind`、`clip_type`、`clip_phase`，保持纯逻辑零 I/O（G1） |
| `shared_core` | `src/shared_core/content_contract.py` | **改造** | `validate_v2()` 扩展支持可选 `media.kind == "audio"`（免除 `fps`/`width`/`height` 校验，保持 `duration_ms > 0`、`sha256`、`ai_label_required is True`、严守 G6） |
| `shared_core` | `src/shared_core/dispatch_index.py` | **核对/微调** | 保持 `build_five_indexes()` 默认只索引 `main` 切片的既有行为不变；新增辅助标记或供按需查询非 `main` 切片，避免与 `scheduler.prepare()` 冲突 |
| `content_factory` | `src/content_factory/bundle_builder.py` | **核对/微调** | 复用 `manifest.build_manifest()` 自动写入 `job_orchestrator.py:183` 产出的 `MediaArtifact.duration_ms`；保持 T-13 顺序不变（G4） |
| `broadcast_director` | `src/broadcast_director/playout_executor.py` | **新增** | **执行层核心 + `PlayoutClock` + `ObsPipeWorker`**：维护 `PlayoutSnapshot`（含单一权威 `obs_pipe_state`）、内部时钟、独立 `RLock`、有界单消费者异步队列投递管道 B 与无阻塞投递 `WsHub`；通过 `Protocol`/回调解耦（严禁任何形式包括 `TYPE_CHECKING` 反向导入 `bundle_state_machine`/`api`，守 G3）；**零选片逻辑** |
| `broadcast_director` | `src/broadcast_director/media_probe.py` | **新增** | 轻量 `ffprobe` 时长探测 `probe_duration_ms(path, metadata=None, default_ms=8000)`；测试假字节/无 `ffprobe` 时安全回退 `default_ms`；不放 `shared_core`（G1）、不引 `cv2`（G2） |
| `broadcast_director` | `src/broadcast_director/bundle_playback_state.py` | **改造** | 实现完整 `IDLE → OPENING → MAIN_LOOP → ENDING → TRANSITIONING → IDLE` 周期；新增 `on_opening_ended()`、`on_ending_ended()`、`on_user_event()` 同 bundle 选片、`reset_to_idle()`；`_parse_manifest(..., require_all_roles=True)` 默认保严、支持 `False` 兼容缺角 bundle |
| `broadcast_director` | `src/broadcast_director/bundle_state_machine.py` | **改造** | `SceneController` 新增 `on_clip_finished(clip_id, clip_type)`；维护并传递 `last_cold_switch_ms`；显式拦截 `disabled`；接入 `intent` 选片；激活新 bundle 时复位旧机；隔离旧 V1 类 |
| `broadcast_director` | `src/broadcast_director/selector.py` | **改造** | 删除 `L304-410` 死代码；`pick_next_bundle_cold()` 显式处理 `strategy == "disabled"` 返回 `(None, None)`；确保 `pick_composed_with_reason()` 稳定供同 bundle 选片调用 |
| `broadcast_director` | `src/broadcast_director/obs_client.py` | **改造** | `_MEDIA_OPS` 增 `SetInputMute`、`_READONLY_OPS` 增 `GetInputMute`；新增 `BGM_AUDIO_SOURCE` / `GENERAL_AUDIO_SOURCE`；视频槽全程强制静音绝不再设 `0.0 dB`；拆修 `_set_scene_transition` 与过渡名映射；新增独立音频源加载/seek/渐变控制 |
| `broadcast_director` | `src/broadcast_director/streamer.py` | **改造** | **退化为纯管道 B（OBS 三通道适配器）**：引入 `obs_pipe_enabled` 闸门；彻底移除隐式 `StartStream`；`start_streaming(snapshot)` 在 `RESTART+MEDIA_PLAYING` 后 seek 对齐视频与音频轨（失败原子回滚）；`stop_streaming` 仅断闸门与推流；修复 7 处 `_crossfade_audio`、`play_general_audio` `-12.0 dB` 与硬编码路径；取消 `watch_media` 反向驱动调度 |
| `broadcast_director` | `src/broadcast_director/api.py` | **改造** | 重排 `lifespan`（`WsHub → PlayoutExecutor → SceneController`，`finally` 优雅停止 `PlayoutClock`；兼容未登记 `ab_env` 单 bundle）；移除 `BState._action_collector`；委派 `PlayoutExecutor`；`/ws` 首帧发含快照 `status`；1s 心跳常开；清理 `decide()` 旧 `scheduler.prepare/switch` 接入 `intent`/`rules`/空事件兜底；全链路 `SAFE` 门禁 + `recover` 漂移补偿；`force_next` 限制 `MAIN_LOOP`；同步 `state.active`/`active_bundle.json` |
| `broadcast_director` | `src/broadcast_director/bundle_importer.py` | **改造** | `import_materials()` 调 `media_probe.probe_duration_ms()` 补全所有音视频 `duration_ms`；提取 `general` 资产 `trigger_type` 与 `global: True` 建立可配置的通用音频寻址 |
| `broadcast_director` | `src/broadcast_director/scene_registry.py` | **改造** | `BundleGroupConfig` 解析 `idle_enter`、`transition`；冷启动可用性校验与兜底说明 |
| `broadcast_director` | `src/broadcast_director/dyhub_bridge.py` | **改造** | 统一 `to_event_fields()` 与 `api.py` 的 `intent` 映射（兼容未开 `DYHUB_INFER_INTENT` 的基础互动类型直通） |
| `broadcast_director` | `src/broadcast_director/state.py` | **改造** | `BState` 新增 `playout_executor`、`obs_pipe_enabled`、`general_audio_dir`、`db_lock: threading.RLock`；移除 `_action_collector` / `_action_request_id` |
| `console` | `src/console/preview.py` | **改造** | 扩展音频后缀与 `_MEDIA_TYPES`；先拦截空 `/api/preview/general/` 再匹配 `/api/preview/general/{event_type}`，随后匹配 `/api/preview/{bundle_version}/{clip_id}`（防 `%2F` 越界与目录碰撞），兼容保留单段 `/{clip_id}`；中文 `clip_id` 校验；`_clip_entry` 增 `clip_type`/`duration_ms`/`mime_type` |
| `console` | `src/console/routes.py` | **改造** | 新增 `_Rule("/api/scene/", "B")`（写），保 `/api/scene/switch`（写）与 `/api/scenes`（`allow_retry=True`） |
| `console` | `src/console/shell.py` & `proxy.py` | **改造** | `shell.py` 新增 `@app.websocket("/ws")` 基于 `websockets==17.4` 转发至 `shell.bases["B"]`（回退 `cfg["backend_b_url"]`）；`proxy.py` 在 `RequestsTransport` 与 `UrllibTransport`（`L136,145`）均完整透传 `_RESPONSE_HEADER_WHITELIST` |
| `web` | `web/vite.config.ts`、`web/src/lib/api.ts`、`web/src/types.ts`、`web/src/pages/playback.ts`、`web/src/pages/ConsoleB.tsx` | **改造** | Vite 代理 `/ws`；`api.ts` 增 `patch()`；`types.ts`/`playback.ts` 强类型化 WS 新帧；`ConsoleB.tsx` 同源 WS、去掉 `streaming===false` 暂停、增独立双 `<audio>`（处理 `NotAllowedError` + 开启声音按钮）、过滤 `#clip-select` 中的 `music`、`switchScene` 清理音频、游标校时、表单使用 `patch()` 编辑阈值 |
| `console` legacy | `src/console/pages/console_b.html`、`console_a.html`、`app.js` | **废弃** | 标记废弃（保留或清理旧入口，不维护新双轨协议） |
| `config` & `bundles` | `config/scenes.json`、`bundles/active_bundle.json`、`bundles/*/manifest.json` | **改造** | 对齐默认可用场景与磁盘 bundle；用 `ffprobe` 为现有测试/才艺 bundle 补全 `duration_ms` 并同步 `CHECKSUMS` 与 `content_sha256` |
| `tests` | `tests/unit/*`、`tests/integration/*`、`tests/ab_support.py` | **改造 + 新增** | 修复失真断言与空用例，升级 WS 帧与鸭降测试，去除过度打桩，新增执行层/三通道/WS 镜像/代理测试 |

---

### 4.2 核心模块详细改造设计

#### 4.2.1 `shared_core` 与 `content_factory`（契约与 Manifest 基础）
1. **`src/shared_core/manifest.py`**：
   - 在 `build_manifest()` 的 `items.append({...})` 中透传：
     - `"duration_ms": int(c["media"].get("duration_ms") or 0)`
     - `"media_kind": str(c["media"].get("kind") or "video")`
     - `"clip_type": str(c["semantic"].get("clip_type") or c.get("clip_type") or "main")`
     - `"clip_phase": str(c["semantic"].get("clip_phase") or c["semantic"].get("clip_category") or "main")`
   - 确保向后兼容：不传 `clip_type` 时默认为 `"main"`，不破坏既有 `tests/test_manifest_fields.py`。
2. **`src/shared_core/content_contract.py`**：
   - 在 `validate_v2()` 中读取 `kind = c.get("media", {}).get("kind", "video")`：
     - 若 `kind == "audio"`：免除 `fps >= 24`、`width`、`height` 的视频分辨率/帧率强校验；仍强制要求 `duration_ms > 0`、`sha256` 非空、`ai_label_required is True`（严守 G6）、`review.check_result == "pass"`。
     - 若 `kind == "video"`：保持既有全部校验不变。
   - `CLIP_CATEGORIES` 扩充允许 `"outro"`（退场）与 `"music"`（伴奏）可选值。
3. **`src/content_factory/bundle_builder.py`**：
   - 核对确认 `job_orchestrator.py:183` 产出的 `MediaArtifact.duration_ms` 写入合同 `media.duration_ms`，经 `build_manifest()` 自动落盘到产出的 `manifest.json`，不修改 `PIPELINE_STEPS` 中的 T-13 最后打标顺序（严守 G4）。

#### 4.2.2 `src/broadcast_director/media_probe.py` 与 `bundle_importer.py`
1. **新增 `src/broadcast_director/media_probe.py`**：
   - 提供 `probe_duration_ms(path: Path, metadata: dict[str, Any] | None = None, default_ms: int = 8000) -> int`：
     1. 优先通过 `subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)], capture_output=True, text=True, timeout=5)` 获取真实媒体毫秒数（`int(round(float(out) * 1000))`）；
     2. 若返回 `<= 0`、`ffprobe` 未安装或输入为测试假字节（如 `b"AAAA"` 导致解析失败），按顺序回退 `int((metadata or {}).get("duration_ms") or 0)`，仍无效则返回 `default_ms`（视频默认 `8000`，音乐 `180000`）。
2. **改造 `src/broadcast_director/bundle_importer.py`**：
   - `import_materials()` 处理每个上传切片时均调用 `probe_duration_ms()` 写入 `clip["duration_ms"]`（不再仅写 `music`）。
   - 当 `scene == "general"` 时，提取 `metadata.get("triggerType")` 写入 `clip["trigger_type"]` 并标记 `clip["global"] = True`。
   - **通用音频统一寻址规则（供 `console/preview.py` 与 `streamer.py` 共用，严守 `G3` 不跨层导入）**：按固定优先级解析通用互动音频资产：① `policy.get("general_audio_dir")` 下按 `{event_type}` 匹配支持后缀（`.mp3/.wav/.aac/.m4a/.ogg`）；② 扫描 `bundles/v-general-*` 的 `manifest.json`（匹配 `trigger_type == event_type` 或 `clip_id == f"general-{event_type}"`）；③ 回退 `policy` 配置的显式映射；并使用 `media_probe.probe_duration_ms()` 提取真实 `gen_duration_ms`（缺省回退 `4000` ms）。

#### 4.2.3 执行层：`src/broadcast_director/playout_executor.py`（核心新增）
1. **核心数据模型**：
   ```python
   @dataclass
   class VideoTrackState:
       bundle_version: str
       clip_id: str
       clip_type: Literal["opening", "main", "ending"]
       media_url: str               # "/api/preview/{bundle_version}/{clip_id}"
       started_at_ms: int           # wall_ms()
       duration_ms: int             # 来源于 manifest；若 <= 0 兜底 policy["clip_duration_s"]*1000 (8000ms)
       cursor_ms: int               # min(duration_ms, max(0, now - started_at_ms))
       paused: bool = False         # 仅 SAFE 态为 True

   @dataclass
   class AudioTrackState:
       bgm_bundle_version: str | None
       bgm_clip_id: str | None
       bgm_url: str | None          # "/api/preview/{bgm_bundle_version}/{bgm_clip_id}"
       started_at_ms: int
       duration_ms: int
       audio_cursor_ms: int         # min(duration_ms, max(0, now - started_at_ms))
       bgm_ended: bool = False
       duck_db: float = 0.0         # 0.0 | -12.0
       general_audio_event: str | None = None
       general_audio_url: str | None = None
       general_audio_ends_at_ms: int = 0

   @dataclass
   class PlayoutSnapshot:
       scene: str
       bundle_version: str | None
       phase: str                   # idle | opening | main_loop | ending | transitioning
       compliance_state: str        # AI_LIVE | EMERGENCY_STOP | SAFE
       obs_pipe_state: Literal["OBS_OFF", "OBS_SYNCING", "OBS_STREAMING"]  # 唯一权威推流态
       obs_pipe_enabled: bool       # 派生只读视图: obs_pipe_state == "OBS_STREAMING"
       video: VideoTrackState | None
       audio: AudioTrackState
       paused_at_ms: int | None = None
       seq: int = 0                 # 单调递增指令序号
   ```
2. **`PlayoutClock` 后台驱动引擎（`0.1s` Tick 循环）与 `ObsPipeWorker`**：
   - **静态守卫红线（G3）**：`playout_executor.py` 仅定义 `SchedulerPort(Protocol)` / 回调签名，**严禁以任何形式（含 `if TYPE_CHECKING:` 与函数内导入）导入 `bundle_state_machine.py` 或 `api.py`**（`tests/guard/ast_guards.py:249-268` 会全树扫描）。
   - **线程生命周期**：`PlayoutClock` 与 `ObsPipeWorker` 均在 `lifespan` 启动，并在 `finally` 中按 `PlayoutClock.stop()` → `PlayoutClock.join(timeout=1.0)` → `ObsPipeWorker.stop()` → `ObsPipeWorker.join(timeout=1.0)` 顺序收尾，防止 `TestClient` 用例泄漏后台线程。
   - **每次 Tick（`now = wall_ms()`）**：
     1. **合规态冻结与全量恢复补偿**：若 `compliance_state != "AI_LIVE"`，记录 `paused_at_ms`（若尚未记录），置 `video.paused = True` 且不推进任何视频到期或冷场判断。当 `/api/recover` 切回 `AI_LIVE` 时，调用 `executor.on_recovered(now)` 计算 `paused_delta = max(0, now - paused_at_ms)`，将 `video.started_at_ms`、`audio.started_at_ms`、`audio.general_audio_ends_at_ms`（若存在未播完互动音）、`SceneController.last_cold_switch_ms` 与当前活跃 `BundlePlaybackState.music_started_at` **统一向后平移 `paused_delta`** 后清零 `paused_at_ms`、置 `video.paused = False`；**若此时 `obs_pipe_state == "OBS_STREAMING"`，须入队同步任务对 OBS 视频槽与 `BGM_AUDIO_SOURCE` 立即执行 `RESTART + SetMediaInputCursor(当前游标)` 并取消音频静音**。
     2. **视频游标与到期派发**：更新 `video.cursor_ms = min(video.duration_ms, max(0, now - video.started_at_ms))`；当 `now - video.started_at_ms >= video.duration_ms` 且未对当前 `video_seq` 触发过结束回调时（幂等标记 `_finished_video_seq == video_seq`），先计算动作（持 `SceneController._lock` 算完即释放），再入 `PlayoutExecutor.execute()` 推进下一片。
     3. **BGM 游标与封顶**：若 `audio.bgm_clip_id` 存在但 `audio.duration_ms <= 0`，必须先通过 `media_probe` 探测或兜底 `180000` ms，绝不允许 `duration_ms <= 0` 导致游标和冷场逻辑卡死。更新 `audio.audio_cursor_ms`；若 `now - audio.started_at_ms >= audio.duration_ms`，置 `audio.bgm_ended = True` 且封顶 `audio_cursor_ms = audio.duration_ms`（单 bundle 或 `disabled` 下，BGM 播完后保持 `bgm_ended=True` 静音等待切场，或按策略配置允许循环；绝不向 OBS 发送超界 seek）。
     4. **通用互动音频到期自动恢复（防卡死与重叠重置）**：
        - 在下发 `play_general_audio(event_type)` 时，**必须先按统一解析规则校验资产路径存在且用 `media_probe` 测得 `gen_duration_ms`**；若资产缺失，立即返回 `{"accepted": False, "error": "general audio asset not found"}`，**绝不设置 `duck_db = -12.0`**；
        - 资产有效时，设 `duck_db = -12.0` 并**重置到期时间 `general_audio_ends_at_ms = now + gen_duration_ms`**（匹配单音频源被新音频打断重播的真实语义，避免 `max()` 在长短音频重叠时造成早停后继续白鸭降）；
        - 当 `now >= audio.general_audio_ends_at_ms` 且 `audio.general_audio_event is not None` 时，清除 `general_audio_event`、恢复 `duck_db = 0.0` 并双路扇出 `audio_restore`（WS 广播 + 入队 `ObsPipeWorker` 恢复 `BGM_AUDIO_SOURCE` 至 `0.0 dB`）。
     5. **1s 常驻节拍**：每满 `1000ms`，在 `AI_LIVE` 态下调用 `scene_controller.check_cold_scene(now_ms=now)` 并无条件向 `WsHub` 广播最新 `status` 帧（包含最新 `video`、`audio`、`obs_pipe_state`、`obs_pipe_enabled`、`compliance_state`、`seq`）。
3. **全局锁序与 `ObsPipeWorker` 异步解耦（杜绝 AB-BA 死锁与时钟冻结）**：
   - **唯一全局锁序**：`SceneController._lock`（`RLock`，保护所有 `BundlePlaybackState` 与冷场时间戳） → `PlayoutExecutor._lock`（`RLock`，仅保护内存 `PlayoutSnapshot` 读写） → **释放全部锁后再投递 `WsHub` 与入队 `ObsPipeWorker`**。
   - **严禁逆序与锁内 I/O**：`PlayoutClock` 或 HTTP 路由调用调度器时，须先在 `SceneController._lock` 内算出 `list[ScheduleAction]` 并**释放 `SceneController._lock`**（或保持 `SceneController._lock -> PlayoutExecutor._lock` 唯一方向），再调用 `PlayoutExecutor.execute(actions)`；**绝不允许在持有 `PlayoutExecutor._lock` 时回调 `SceneController` 或获取 `streamer._RUNTIME.lock`**。
   - **管道 B 异步有界队列（`ObsPipeWorker`）**：`PlayoutExecutor` 对管道 B 的常规切源/切音/鸭降不直接在 `PlayoutClock` 线程上阻塞等待 OBS 网络或 800ms 预热，而是投递到有界单消费者队列（如 `maxsize=32`，队列溢出时按“视频切换保留最新、音频动作有序执行”有界丢弃陈旧未执行视频帧），由 `ObsPipeWorker` 串行调用 `streamer` 执行。
   - **`obs_pipe_state` 单一权威**：`PlayoutExecutor` 为 `obs_pipe_state`（`OBS_OFF` / `OBS_SYNCING` / `OBS_STREAMING`）的唯一真相源；`BState` 与 `streamer._RUNTIME` 仅镜像只读视图并在 `streamer.reset_runtime()` 复位。

#### 4.2.4 调度器闭环：`BundlePlaybackState`、`SceneController` 与 `selector`
1. **`src/broadcast_director/bundle_playback_state.py`**：
   - `__init__(..., require_all_roles: bool = True)`：保留默认 `True` 以 100% 兼容 `tests/unit/test_bundle_playback_state.py:456-519` 的 4 条缺角校验断言；`SceneController` 或 A 侧单角色导入测试传入 `require_all_roles=False`（仅要求至少有 `main` 或 `opening` 之一）。
   - `on_enter_bundle()`：置 `phase = BundlePhase.OPENING`（**不再直接覆盖为 `MAIN_LOOP`**）；若有 `opening_clip_id` 则发射 `play_clip(opening, muted=True)`，若有 `music_clip_id` 则发射 `play_music(music, muted=False, loop=False)` 并记 `music_started_at`；若缺失 `opening_clip_id`，则直接流转调用 `on_opening_ended()` 立即进入 `MAIN_LOOP`。
   - 新增 `on_opening_ended()`：仅在 `OPENING` 时生效，置 `phase = BundlePhase.MAIN_LOOP`，选取首个 `main` 片段发射 `play_clip(next_main, muted=True)`。
   - `on_main_clip_ended()`：仅在 `MAIN_LOOP` 时生效，选下一 `main` 片段（`random` 模式当 `len(main_clip_ids) > 1` 时排除 `current_clip_id` 防连续重复；`sequential` 顺延）发射 `play_clip(next_main, muted=True)`。
   - `on_user_event(event, all_bundles, *, indexes=None, cooldown=None, recent=None)`：
     - 仅在 `MAIN_LOOP` 生效；
     - **优先级 1**：若 `event["text"]` 命中其他 `interruptible=True` bundle 的 `keywords` → `request_switch(target, reason="event", transition=...)`；
     - **优先级 2**：未命中切 bundle 且存在 `intent` / `trigger_phrase` / `product_id` 时，调用 `selector.pick_composed_with_reason(event, indexes, cooldown, recent)` 命中所属 bundle 内 `main` 切片且当前切片 `interruptible=True` 时，发射 `play_clip(picked, muted=True)`。
   - `request_switch(target_bundle, reason, transition)`：
     - `reason == "event"` 且 `not self.manifest.interruptible` → 返回 `[]`；
     - 置 `phase = BundlePhase.ENDING`，记录 `_pending_switch_target = target_bundle`、`_pending_transition = transition`；
     - 若存在 `ending_clip_id`：**仅发射 `[ScheduleAction(type="queue_ending", clip_id=ending_clip_id, muted=True)]`**，等待 `PlayoutClock` 在 `ending` 播完后触发 `on_ending_ended()`；若无 `ending_clip_id`，立即转入 `on_ending_ended()`。
   - `check_cold_scene_trigger()` 仅做纯判断（不再提前设置 `self.cold_scene_triggered = True`）；在 `on_cold_scene_trigger()` 中，**仅当 `pick_next_bundle_fn()` 返回有效目标 bundle 且 `request_switch()` 实际发起切场后才置 `self.cold_scene_triggered = True`**（解决 `bundle_playback_state.py:184` 当 `pick_next_bundle_cold()` 返回 `None` 时永久锁死的问题）。
   - 新增 `on_ending_ended()`：仅在 `ENDING` 时生效，置 `phase = BundlePhase.TRANSITIONING`，按序发射 `[ScheduleAction(type="obs_transition", ...), ScheduleAction(type="switch_bundle", target_bundle=..., transition=...)]`。
   - 新增 `reset_to_idle()`：重置 `phase = BundlePhase.IDLE`、`current_clip_id = None`、`cold_scene_triggered = False`、`_pending_switch_target = None`、`music_started_at = 0.0`。
2. **`src/broadcast_director/bundle_state_machine.py`（`SceneController`）**：
   - 新增 `self._lock = threading.RLock()` 统一保护 `machines`、`current_machine`、`last_cold_switch_ms` 与状态迁移，遵守全局锁序 `SceneController._lock -> PlayoutExecutor._lock`。
   - 新增 `on_clip_finished(clip_id: str, clip_type: str)`：在 `self._lock` 下按当前 `current_machine.phase` 与 `clip_type` 路由到 `on_opening_ended()` / `on_main_clip_ended()` / `on_ending_ended()`。
   - 维护 `self.last_cold_switch_ms: int = 0`；`check_cold_scene(now_ms: int | None = None)` 首先判断 `cold_scene_strategy == "disabled"`（直接返回 `[]`）；当成功触发 `request_switch` 时记录 `self.last_cold_switch_ms = now_ms`，并在 `_pick_next_bundle_cold()` 中完整传给 `selector.pick_next_bundle_cold(..., last_cold_switch_ms=self.last_cold_switch_ms)`。
   - `_activate_new(bundle_version)`：切入新机前对旧 `self.current_machine` 调用 `reset_to_idle()`，确保重入不死锁。
3. **`src/broadcast_director/selector.py`**：
   - 删除 `L304-410` 不可达的旧重复分支；
   - 在 `pick_next_bundle_cold()` 入口明确 `if strategy == "disabled": return None, None`。

#### 4.2.5 管道 B：OBS 真三通道与 `obs_pipe_enabled` 闸门（`obs_client.py` + `streamer.py`）
1. **`src/broadcast_director/obs_client.py`**：
   - 权限集补全：`_MEDIA_OPS` 加入 `"SetInputMute"`，`_READONLY_OPS` 加入 `"GetInputMute"`。
   - 新增独立音频源配置常量：
     - `BGM_AUDIO_SOURCE = os.environ.get("OBS_BGM_AUDIO_SOURCE", "BGM音频").strip() or "BGM音频"`
     - `GENERAL_AUDIO_SOURCE = os.environ.get("OBS_GENERAL_AUDIO_SOURCE", "互动音频").strip() or "互动音频"`
   - **`ObsDirector` 视频槽强制静音约束**：
     - 构造及切源参数支持 `video_muted: bool = True`；
     - 在 `_switch_dual_buffer()`（`L860-870`）、`_switch_single_buffer()`（`L887`）、`prepare()`（`L669-687`）与 `_prepare_single_buffer()`（`L689-698`，`L697` 含 `0.0 dB`）中：当 `video_muted=True` 时，**严禁调用 `_set_volume_with_retry(..., 0.0)` 或 `_crossfade_audio()`**，必须显式调用 `SetInputMute({"inputName": source, "inputMuted": True})` 与 `SetInputVolume({"inputName": source, "volumeDb": -60.0})`。
   - **独立音频轨操作与游标对齐方法**：
     - `load_and_play_audio(source_name: str, file_path: str, *, volume_db: float = 0.0, cursor_ms: int = 0, duration_ms: int = 0, looping: bool = False) -> ObsReceipt`：`SetInputSettings` → `SetInputMute(False)` → `SetInputVolume(volume_db)` → `TriggerMediaInputAction(MEDIA_RESTART)` → 短暂就绪等待 `MEDIA_PLAYING`（带重试）后，若 `cursor_ms > 0` 则以 `capped_cursor = min(cursor_ms, max(0, duration_ms - 250)) if duration_ms > 0 else cursor_ms` 调用 `SetMediaInputCursor({"inputName": source_name, "mediaCursor": capped_cursor})`；同步提供视频槽游标对齐辅助 `load_video_and_seek(...)`（同样做 `max(0, duration_ms - 250)` 封顶与就绪重试），供 `start_streaming` 在 `OBS_SYNCING` 阶段直接调用。
     - `set_audio_volume(source_name: str, volume_db: float, *, fade_ms: int = 0) -> ObsReceipt`：支持直接设值或分步插值平滑降/升音（取代错签名的 `_crossfade_audio`）。
     - `mute_audio_source(source_name: str, muted: bool) -> ObsReceipt`。
   - **修复 `_set_scene_transition`（`obs_client.py:647`）**：
     - 映射表 `_TRANSITION_MAP = {"crossfade": "Fade", "fade": "Fade", "camera_switch": "Cut", "cut": "Cut", "slide": "Slide"}`；
     - 拆分两步请求：`SetCurrentSceneTransition({"transitionName": obs_name})` 与 `SetCurrentSceneTransitionDuration({"transitionDuration": int(duration_ms)})`。
2. **`src/broadcast_director/streamer.py`**：
   - 引入显式状态镜像 `_RUNTIME.obs_pipe_enabled: bool = False`（在 `reset_runtime()` 中重置，真正状态权威由 `PlayoutExecutor.obs_pipe_state` 持有）。
   - **彻底移除隐式 `StartStream` 与抢场景**：删除 `play()`（`L644-763`，含 `L710-720`、`L712,L717`）、`play_music_clip()`（`L767-906`，含 `L844-855`、`L847,L852`）、`play_video_clip()`（`L909-1041`，含 `L983-994`、`L986,L991`）内部的 `_start_streaming()` 和 `SetCurrentProgramScene`。所有常规播放适配器方法**仅当 `obs_pipe_state == "OBS_STREAMING"` 时**向 OBS 写源，否则直接无操作返回 `{"accepted": True, "skipped": "obs_pipe_off"}`。
   - **`start_streaming(executor: PlayoutExecutor, bundles_dir: Path, active: dict | None, request_id: str)`（改造 `streamer.py:1068-1161`）**：
     1. 原子抢占 `PlayoutExecutor.try_begin_obs_sync()`（若已在 `OBS_SYNCING`/`OBS_STREAMING` 返回 `409` 防并发重入；若 `compliance_state != "AI_LIVE"` 返回 `409`；若 `snapshot.video is None` 返回 `422`）；
     2. 在 `OBS_SYNCING` 态下**直接调用 `ObsDirector` 同步加载辅助方法（绕过广播闸门拦截）**：切场景至 `SCENE_AI_LIVE` → 视频激活槽调用 `load_video_and_seek`（强制 `muted=True`，`cursor_ms` 封顶 `max(0, duration_ms - 250)`）→ 若 `snapshot.audio.bgm_clip_id` 存在且 `not snapshot.audio.bgm_ended`，向 `BGM_AUDIO_SOURCE` 调用 `load_and_play_audio` 并设 `volumeDb = snapshot.audio.duck_db` → 调用 `_start_streaming()` + `_wait_streaming(True)`；
     3. **原子成功或失败清理回滚**：仅当全部步骤成功后调用 `executor.commit_obs_streaming()` 置为 `OBS_STREAMING`；第 2 步任意环节失败时，立即**静音并停播已加载的 OBS 视频/音频源（避免漏音或挂留残帧）**，调用 `executor.rollback_obs_sync()` 回滚至 `OBS_OFF` 并返回明确错误。
   - **`stop_streaming(executor: PlayoutExecutor, request_id: str)`**：立即调用 `executor.disable_obs_pipe()` 置为 `OBS_OFF`、`user_stopped = True` 并 `StopStream` + `_wait_streaming(False)`；绝不干扰 `PlayoutExecutor` 与 `SceneController`。
   - **`sync_safe_state()` & `watch_media` 锁释放**：进入 `SAFE` 时若 `obs_pipe_enabled` 为真，除切换 `SCENE_SAFE` 外，静音 `BGM_AUDIO_SOURCE` 与 `GENERAL_AUDIO_SOURCE`；`watch_media()`（`L1242-1255`）仅作健康巡检不再调用 `_CLIP_ENDED_HOOK` 驱动调度，且**必须释放 `_RUNTIME.lock` 后再调用 `_READ.query_uncached(...)`** 消除持锁阻塞。
   - **`supervise()` 断流重连**：当 `obs_pipe_state == "OBS_STREAMING" and not user_stopped and not manual_stop` 且断流时，获取最新 `PlayoutSnapshot` 按三通道游标同步重连（不再调用老旧单源有声 `play()`）。
   - **修复 7 处 `_crossfade_audio` 与音量/路径缺陷**：移除视频槽间 `_crossfade_audio` 调用；`duck_music()` / `restore_music()` 作用于 `BGM_AUDIO_SOURCE`（目标 `-12.0` dB / `0.0` dB）；`play_general_audio()` 作用于 `GENERAL_AUDIO_SOURCE`（按 4.2.2 节统一规则解析路径并用 `media_probe` 测时，删除硬编码 `/home/admin/...`）。

#### 4.2.6 `src/broadcast_director/api.py`、`state.py` 与 `dyhub_bridge.py`
1. **`src/broadcast_director/state.py`**：
   - `BState` 增加字段 `playout_executor: Any = None`、`obs_pipe_enabled: bool = False`、`general_audio_dir: Path | None = None`、`db_lock: threading.RLock = field(default_factory=threading.RLock)`；清理 `_action_collector` 与 `_action_request_id` 临时挂靠属性。
2. **`src/broadcast_director/api.py`**：
   - **`lifespan` 启动与清理重排**：
     1. 构建 `WsHub` 并 `bind_loop()` 挂载 `app.state.ws_hub`；
     2. 校验 DB 与初始化 `ComplianceGate`、`streamer.reset_runtime()`；
     3. 初始化 `PlayoutExecutor`（注入 `app.state.ws_hub` 与 `streamer` 适配器）；
     4. 加载 `scene_catalog` 与可用 bundle：
        - 若 `active_version` 命中 `scenes.json` 中已配置场景：按场景 `bundle_groups` 初始化 `SceneController`；
        - 若默认场景因历史脏配置失效或 `active_bundle.json` 指向未登记在 `scenes.json` 的 A 侧/测试 bundle（如 `test_b_api_contract.py` / `test_console_contract.py` 中的 `ab_env` 单 bundle），以 `active_version` + `require_all_roles=False` 构建单 bundle 兜底 `SceneController`；
     5. 调用 `state.scene_controller.enter_initial_bundle()`（若当前 `gate.state == AI_LIVE`），动作通过 `PlayoutExecutor` 立即发出 `video_play` + `audio_play` 到 `WsHub`；
     6. 启动 `PlayoutClock` 与 `ObsPipeWorker` 线程（取代旧 `_status_cadence_loop` 的半套轮询，保留 `finally` 中按顺序 `stop()` + `join(timeout=1.0)`）。
   - **`WsHub` 并发与关闭竞态修复（`api.py:373-388,696`）**：
     - `WsHub._broadcast()` 在持 `self._lock` 下拷贝 `clients = list(self._clients)`，释放 `_lock` 后再依次发送；
     - `WsHub.publish()` 移除先验 `loop.is_closed()` 检查，改用 `try: asyncio.run_coroutine_threadsafe(...) except RuntimeError: pass` 消除事件循环关闭瞬间 TOCTOU 竞态。
   - **`_on_bundle_activated(version)` 状态同步**：更新 `state.current_bundle_version = version`、同步 `state.indexes = state.bundle_indexes.get(version, state.indexes)`、刷新 `state.active`（及按需调用 `bundle_importer.switch_scene_pointer()` 写回 `active_bundle.json`，保持 `extra.bundle_versions` 完整）。
   - **`play_event` 写入边界与 `state.conn` 线程串行化**：
     - 严格规定**只有外部显式请求路径（`/api/event`、`/api/dyhub/callback`、`/api/stream/force_next`）写入 `play_event` 表**；`lifespan` 内的 `enter_initial_bundle()` 与 `PlayoutClock` 后台自调度轮播**绝不写 `play_event`**（保护 `test_b_api_contract.py:114,133` 等既有契约断言）；
     - 所有跨线程共享的 `state.conn` 读写必须通过 `state.db_lock` 串行保护。
   - **重构 `decide()`（`api.py:1237-1359`）**：
     - 彻底移除 `L1318-1337` 事后 `scheduler.prepare()` / `scheduler.switch()` 及其 12/min 阻塞；
     - 改由 `SceneController` 直接返回局部 `list[ScheduleAction]`，逐个交由 `PlayoutExecutor.execute()` 执行并返回执行结果列表，绝不使用 `BState._action_collector`；
     - 依次串联：`s.gate.state != AI_LIVE` 拦截 → `realism`（若开启） → `s.rules.match()`（若开启） → `SceneController.handle_user_event()`（切 bundle 或同 bundle `intent` 选片） + `handle_global_event()`（全局音频播报） → 若是 `ab_env` 最小空事件（`intent=="" and text==""` 且无命中）回退选播当前 bundle 1 条 `main` 切片；
     - 若执行结果中包含 `play_general_audio` 成功（即使未切视频），落库审计并正常返回 `status="accepted"`，不再误报 `unmatched`；对切出的视频切片继续调用 `scheduler.record_play(...)` 写入 `play_event` 表保证统计与冷却闭环。
   - **全链路 `SAFE` 门禁与 `/api/recover` 漂移补偿**：
     - `decide()`、`PlayoutClock`、`post_stream_start`、`post_stream_force_next` 入口均检查 `s.gate.state != "AI_LIVE"`（接口层返回 `409`）；
     - `_brake()` 进入 `SAFE` 时通知 `PlayoutExecutor.on_paused()` + `streamer.sync_safe_state()`；
     - `post_recover()` 恢复为 `AI_LIVE` 时通知 `PlayoutExecutor.on_recovered()` 全量平移音画/互动音频/冷场时间戳，若 `obs_pipe_state == "OBS_STREAMING"` 则同步重置 OBS 三通道游标并取消静音。
   - **`post_stream_force_next` 阶段与切片校验**：校验 `machine.phase == BundlePhase.MAIN_LOOP`（`OPENING`/`ENDING`/`TRANSITIONING` 返回 `409`），且校验 `req.clip_id` 必须属于当前 bundle 的 `main` 视频切片（否则返回 `400/422`），经 `PlayoutExecutor` 执行后同步重置 `video.started_at_ms`/`duration_ms` 与 `machine.current_clip_id`，并写入 `play_event`。
3. **`src/broadcast_director/dyhub_bridge.py`**：
   - 统一 `to_event_fields()`：`member` → `intent="user_enter"`、`like` → `intent="user_like"`、`gift` → `intent="user_gift"`、`follow` → `intent="user_follow"`（当开启语义推断时与 `realism._infer_intent` 合并，且保障 `intent_to_trigger` 100% 命中全局播报）。

#### 4.2.7 `console` 网关与本地媒体面（`preview.py`、`routes.py`、`shell.py`、`proxy.py`）
1. **`src/console/preview.py`**：
   - 扩展格式支持：`_ALLOWED_SUFFIXES = frozenset({".mp4", ".m4v", ".webm", ".mp3", ".wav", ".aac", ".m4a", ".ogg"})`；
   - 新增精确 MIME 映射 `_MEDIA_TYPES`（`.mp3: audio/mpeg`, `.wav: audio/wav`, `.aac: audio/aac`, `.m4a: audio/mp4`, `.ogg: audio/ogg`, `.webm: video/webm`, `.mp4/.m4v: video/mp4`），`_stream()` 按文件后缀输出正确 `Content-Type` 与完整 Range `206`/`416`；
   - **安全路由匹配顺序**（在 `handle()` 中）：
     1. 列表查询：`suffix in _LIST_SUFFIXES`（`""`/`"clips"`/`"index"`）→ `_list_response()`；
     2. **优先拦截与匹配通用互动音频**：若 `suffix == "general"` 或 `suffix == "general/"` 直接返回 `404`（防空路径落入目录判断）；若 `suffix.startswith("general/")`（格式 `general/{event_type}`），校验 `event_type` 符合单段安全标识符且不含 `/` / `%2F`，按 4.2.2 节统一规则（在 `preview.py` 本地独立读取 `policy` 与 `bundles/v-general-*`，不导入 `broadcast_director` 守 G3）定位音频文件并流式返回；
     3. **两段按版本寻址**：`GET/HEAD /api/preview/{bundle_version}/{clip_id}` → 拒绝原始路径含 `%2F` 穿越及多于两段路径，校验 `bundle_version`（`^[A-Za-z0-9_.\-]+$`）与 URL 解码后的 `clip_id`（`_CLIP_ID_RE` 含中文字符），定位 `bundles_root / bundle_version / manifest.json`，解析媒体后校验 `resolved.is_relative_to(bundle_dir.resolve())` 与 `resolved.is_file()`（防目录碰撞）并流式输出（**完全解除对 `active_bundle.json` 的依赖，确保切 bundle 过渡或并行预览不断流**）；
     4. **向后兼容单段路径**：`/api/preview/{clip_id}` 沿用 `_active_bundles()` 扫描。
   - `_clip_entry()` 补全 `"clip_type"`、`"clip_phase"`、`"duration_ms"`、`"mime_type"`，并将 `"url"` 设为 `f"/api/preview/{bundle_version}/{clip_id}"`。
2. **`src/console/routes.py`**：
   - 在 `_RULES` 中新增 `_Rule("/api/scene/", "B")`（`allow_retry=False`），以支持 `PATCH /api/scene/{scene}/config`（前缀长 11，与 `/api/scene/switch` 17 清晰区分）。
3. **`src/console/shell.py` & `src/console/proxy.py`**：
   - `shell.py` 新增 `@app.websocket("/ws")`：优先从 `shell.bases["B"]` 解析上游（若未注入则回退 `shell.cfg.get("backend_b_url", "http://127.0.0.1:8766")`），将 `http(s)://` 转换为 `ws(s)://` + `/ws`，使用环境中已安装的 `websockets==17.4` 建立上下游连接并运行双向转发任务（任一端断开或异常立即 `cancel` 对侧协程并关闭连接，防任务泄漏）。
   - `proxy.py` 在 `RequestsTransport`（`L107`）与 `UrllibTransport`（`L136,145`，含正常响应与 `HTTPError` 分支）中统一采集并按 `_RESPONSE_HEADER_WHITELIST` 过滤返回响应头，确保 `x-request-id` / `cache-control` / `content-range` 完整透传。

#### 4.2.8 `web/` 前端纯镜像改造
1. **`web/vite.config.ts`**：`server.proxy` 增加 `'/ws': { target: 'ws://127.0.0.1:8766', ws: true }`，支持 Vite 开发模式直连同源 `/ws`。
2. **`web/src/lib/api.ts`**：新增 `export function patch<T>(path: string, body?: unknown): Promise<T>` 统一处理非 2xx 错误为 `ApiError`。
3. **`web/src/types.ts` & `web/src/pages/playback.ts`**：
   - 为 `status`、`video_play`、`audio_play`、`audio_duck`、`audio_restore`、`general_audio`、`alert` 建立强类型收窄守卫（禁止 `any`/`!`）。
4. **`web/src/pages/ConsoleB.tsx`**：
   - **WS 地址**：连接同源 `${scheme}://${window.location.host}/ws`（不再硬编码 `:8766`）；
   - **解除推流对预览的耦合**：删去 `L606-612` `streaming === false` 时 `video.pause()` 逻辑与 `L1112-1114` 误导性提示；修复 `L1189` “开始推流”按钮禁用条件（改为 `disabled={busy || !sceneConfigured || stream?.streaming === true}`，解决初始 `streaming === null` 无法点击问题）；
   - **独立双 `<audio>` 轨 + 自动播放降级**：新增 `bgmAudioRef`（承接 `audio_play` / `audio_duck` / `audio_restore` / `status.audio`）与 `generalAudioRef`（承接 `general_audio`）；音量按 `10 ** (duck_db / 20)` 计算（`-12dB ≈ 0.251`）；新增 `audioBlocked` 状态标志，当调用 `audio.play()` 捕获浏览器 `NotAllowedError` 时置为 `true`（在 `audioBlocked === true` 时禁止后续 `1s` `status` 心跳重复触发 `play()` 报错），并在页面顶部展示非阻断“点击开启声音”按钮；用户点击解锁后清除 `audioBlocked`，并按最新收到的 `status.audio` 立即同步加载并 seek 至 `audio_cursor_ms / 1000` 及应用 `duck_db`（**绝不影响静音 `<video>` 实时镜像**）；
   - **手动选片过滤器**：`#clip-select`（`L1084`）过滤 `clip.clip_type !== 'music'`，禁止将音频喂入 `<video>`；
   - **URL 与游标校时**：`playVideoClip` 与 `playAudioClip` 统一请求 `/api/preview/${encodeURIComponent(bundleVersion)}/${encodeURIComponent(clipId)}`；收到首帧 `status` 或 `1s` 心跳发现 `Math.abs(element.currentTime * 1000 - cursorMs) > 1500` 时自动 `seek` 对齐；
   - **切场景清理**：`switchScene()`（`L767-786`）同时重置两个 `<video>` 与 `bgmAudioRef`、`generalAudioRef`；
   - **冷场配置保存**：`updateColdSceneConfig` 改调 `patch()` 暴露真实异常，界面增补 `cold_scene_trigger_ms` 与 `cold_scene_min_interval_ms` 数值输入项。

---

### 4.3 WebSocket 统一协议规范（`/ws`）

所有服务端推往客户端的帧均采用统一 JSON 信封：`{"kind": string, "data": object, "ts": number}`（毫秒时间戳）。

#### 4.3.1 握手首帧兼容策略
当客户端连入 `/ws` 时，服务端**立即单播一帧 `kind: "status"`**，同时保留 `"ready": bool`（确保既有单测 `tests/unit/test_ws_play_log.py::test_ws_receives_status_on_connect` 零改动通过）并内嵌完整 `PlayoutSnapshot` 状态，使前端无需额外握手帧即可直接定位当前视频、BGM 及游标。

#### 4.3.2 全量消息类型与载荷契约

| `kind` | 触发时机 & 发送范围 | `data` 字段契约 | Web Preview 消费者行为 |
|---|---|---|---|
| `status` | 1. `/ws` 连接握手成功（单播首帧）<br>2. 每 `1.0s` 常驻心跳（**始终推送**）<br>3. `start`/`stop`/切场景/刹车/恢复时立即广播 | `ready`, `streaming`, `obs_pipe_enabled`, `mode`, `scene`, `bundle_version`, `phase`, `compliance_state`, `current_clip`, `media_cursor_ms`, `bgm_clip_id`, `audio_cursor_ms`, `video: {bundle_version, clip_id, clip_type, url, cursor_ms, duration_ms} \| null`, `audio: {bgm_clip_id, bundle_version, url, audio_cursor_ms, duration_ms, duck_db, bgm_ended} \| null`, `rtmp_endpoint_redacted`, `started_at_ms`, `restart_count`, `seq` | 1. `compliance_state !== "AI_LIVE"` 时暂停音视频并显示合规状态；<br>2. 若当前未加载 `video.clip_id` 则按 `video.url` 加载并在 `cursor_ms/1000` 起播；已加载则仅当漂移 `>1500ms` 时校时；<br>3. 若 `audio.bgm_clip_id` 且 `!audio.bgm_ended`，按 `audio.url` 与 `audio_cursor_ms` 同步 BGM 并应用 `duck_db`；<br>4. 更新推流状态灯，**绝不因 `streaming===false` 暂停画面** |
| `video_play` | `play_clip` 或 `queue_ending` 执行时（常开广播） | `bundle_version`, `clip_id`, `clip_type` (`opening`/`main`/`ending`), `url`, `cursor_ms` (`0`), `duration_ms`, `muted` (`true`), `reason`, `event_id`, `seq` | 切入 standby `<video>`（静音），`currentTime = 0` 起播后瞬时切 `activeSlot` 并暂停旧槽 |
| `audio_play` | `play_music` 执行时（常开广播） | `bundle_version`, `clip_id`, `url`, `audio_cursor_ms` (`0`), `duration_ms`, `loop` (`false`), `fade_in` (`bool`), `duck_db` (`0.0`), `reason`, `event_id`, `seq` | 在独立 BGM `<audio>` 加载 `url` 从 `0` 播放（遇 `NotAllowedError` 弹出开启声音提示按钮） |
| `general_audio` | `play_general_audio` 执行时（常开广播） | `event_type`, `url`, `duration_ms`, `duck_db` (`-12.0`), `event_id`, `seq` | 将 BGM `<audio>.volume` 设为 `10**(-12/20)`，并在独立互动 `<audio>` 播放 `url` |
| `audio_duck` / `audio_restore` | 显式鸭降或 `PlayoutClock` 检测到播报结束恢复时 | `target` (`"bgm"`), `duck_db` (`-12.0` 或 `0.0`), `fade_ms` (`120`), `seq` | 将 BGM `<audio>.volume` 平滑过渡到目标增益 |
| `alert` | 合规刹车告警、OBS 推流异常、未知动作 | `kind`, `request_id`, `error` / `latency_ms` / `action_type` | 写入界面告警日志，不影响常开本地预览逻辑（`SAFE` 除外） |

#### 4.3.3 关键帧负载 JSON 示例
```json
{
  "kind": "status",
  "ts": 1796555078123,
  "data": {
    "ready": true,
    "streaming": false,
    "obs_pipe_enabled": false,
    "mode": "unconfigured",
    "scene": "talent",
    "bundle_version": "v-talent-qiansi_xi-20261206181254",
    "phase": "main_loop",
    "compliance_state": "AI_LIVE",
    "current_clip": "talent-牵丝戏-1-20261206181254",
    "media_cursor_ms": 2340,
    "bgm_clip_id": "talent-牵丝戏-music-20261206181254",
    "audio_cursor_ms": 14500,
    "video": {
      "bundle_version": "v-talent-qiansi_xi-20261206181254",
      "clip_id": "talent-牵丝戏-1-20261206181254",
      "clip_type": "main",
      "url": "/api/preview/v-talent-qiansi_xi-20261206181254/talent-牵丝戏-1-20261206181254",
      "cursor_ms": 2340,
      "duration_ms": 12000
    },
    "audio": {
      "bgm_clip_id": "talent-牵丝戏-music-20261206181254",
      "bundle_version": "v-talent-qiansi_xi-20261206181254",
      "url": "/api/preview/v-talent-qiansi_xi-20261206181254/talent-牵丝戏-music-20261206181254",
      "audio_cursor_ms": 14500,
      "duration_ms": 180000,
      "duck_db": 0.0,
      "bgm_ended": false
    },
    "rtmp_endpoint_redacted": null,
    "started_at_ms": null,
    "restart_count": 0,
    "seq": 18
  }
}
```

---

### 4.4 HTTP API、Preview 路由顺序与前端行为边界

1. **System B 接口语义对齐**：
   - `GET /api/status`：返回包含 `obs_pipe_enabled`、`playout_snapshot`（当前视频、音频、游标）、`bundle_state` 及 `general_audio` 可用事件清单。
   - `POST /api/stream/start`：`AI_LIVE` 校验（非则 `409`）→ 读取 `PlayoutExecutor.snapshot()`（无视频则 `422`）→ 同步 OBS 三通道并 `StartStream` → 原子置 `obs_pipe_enabled=True` → 广播 `status`。
   - `POST /api/stream/stop`：原子置 `obs_pipe_enabled=False` → `StopStream` → 广播 `status`（`obs_pipe_enabled=False`）；Web 与调度器继续运行。
   - `POST /api/stream/force_next`：校验 `compliance_state == "AI_LIVE"`、`phase == "main_loop"` 且 `req.clip_id` 属于当前 bundle 的 `main` 视频切片（否则 `400/409/422`），交由 `PlayoutExecutor` 执行 `play_clip` 重置视频游标并写入 `play_event`（禁止直接插队覆盖 `opening` 或 `ending`）。
   - `PATCH /api/scene/{scene_key}/config`：Console 8765 通过新增 `_Rule("/api/scene/", "B")` 正确透传至 B 核心（8766）。
2. **`console/preview.py` 严格匹配顺序（防路由歧义）**：
   1. `""` / `"clips"` / `"index"` → 列表清单（含 `clip_type` 与真实音频格式信息）
   2. `general` / `general/`（空参数拦截 `404`）及 `/api/preview/general/{event_type}` → 通用互动音频流（支持 Range `206`）
   3. `/api/preview/{bundle_version}/{clip_id}` → 跨版本精确资源流（支持视频 + 音频，防 `%2F` 穿越与目录碰撞，支持 URL 解码后的中文 `clip_id`）
   4. `/api/preview/{clip_id}` → 兼容单段查询（扫描 `active_bundle.json` 指针）

---

### 4.5 测试债清理与新增契约/集成测试设计

1. **既有测试债务清理与阶段适配清单**：
   - `tests/unit/test_bundle_playback_state.py`：保留 `require_all_roles=True` 的 4 条缺角报错断言；同时明确 `L82, L208-210, L307-309, L317-330, L377` 因改造为“停驻 `OPENING` 态 + 异步等待 `ending` 结束再切 bundle”必须在 Phase 1 同步升级；新增 `require_all_roles=False`、重入复位 `IDLE`、完整周期与同 bundle `intent` 选片测试。
   - `tests/unit/test_ws_play_log.py`、`tests/unit/test_b_playback_dispatch.py`、`tests/unit/test_dyhub_bridge.py` & `tests/unit/test_ws_dispatch_results.py`：
     - `test_ws_play_log.py` 保持首帧 `status` (`ready`) 不变，其余断言升级匹配 `video_play` / `audio_play`，且在测试中关闭或延长 1s 心跳周期防止插队 `status` 帧干扰日志断言；
     - `test_b_playback_dispatch.py:29-35` 与 `test_dyhub_bridge.py:87-93,118` 需在 Phase 2 同步将“切 bundle 同步返回 3 帧”调整为“先仅发 `queue_ending` 1 帧”，并对齐 `video_play`/`audio_play`；
     - `test_ws_dispatch_results.py:62-84` 在移除 `decide()` 内 `scheduler.switch` 限流后，于 Phase 2 调整或迁移为接口/执行层限流契约测试。
   - `tests/unit/test_global_audio_ducking.py` & `tests/test_ducking_strategy.py`（`L72, 116-125`）：统一修正 `-0.2` 为 `-12.0` dB；去除对 `_crossfade_audio(source, fade_ms=120)` 的错误 Mock 断言，改为断言 `BGM_AUDIO_SOURCE` 与 `GENERAL_AUDIO_SOURCE` 双源独立操作及资产缺失防卡鸭降、重叠播报重置到期时间。
   - `tests/test_video_audio_rules.py`：补全全部空 `pass` 占位用例的真实断言（验证双视频槽全程 `SetInputMute(True)` + `-60.0 dB` 且不被 `_switch_dual_buffer` 反静音）。
   - `tests/unit/test_stream_live_media.py`（`L182-246, L308-326, L353-406`）：适配显式闸门 `obs_pipe_state`、移除隐式 `StartStream` 与新静音视频槽行为，并在 `FakeObs.query` 补齐 `GetInputMute`。
   - `tests/test_bundle_state_machine.py`、`tests/unit/test_streamer_switch_bundle.py`、`tests/test_p0_scheduling_core.py`（`L277-289,319-349,411,584,593-615`）& `tests/test_smooth_transition.py`：清理空用例与旧 `streamer.switch_bundle`/`0.0 dB` 视频假设，对齐 `SceneController` 与 `PlayoutExecutor` 新边界。
2. **核心新增测试套件**：
   - `tests/unit/test_playout_executor.py`：无 OBS 时验证 `PlayoutClock` 按 `duration_ms` 推进 `opening → main_1 → main_2 → ending → switch_bundle`、`duration_ms <= 0` 兜底 `8000ms`、`bgm_ended` 封顶、`SAFE` 冻结与 `recover` 漂移补偿、无锁序死锁。
   - `tests/unit/test_obs_three_channel.py`：以传输层 Fake OBS Client 验证 `媒体-A`/`媒体-B` 强制静音、`BGM音频` 与 `互动音频` 独立加载、`_set_scene_transition` 拆分调用、`start_streaming` 精确 `SetMediaInputCursor` 音画同步及失败原子回滚。
   - `tests/unit/test_ws_mirror_protocol.py`：验证 WS 首帧 `status` 含 `video`/`audio`/游标、停流后 WS 仍连续推送 `video_play` 与 `1s` 心跳。
   - `tests/unit/test_preview_media.py`：验证 `.mp3/.wav` 正确 `Content-Type`、`/api/preview/{bundle_version}/{clip_id}`（含中文 `clip_id`）、`/api/preview/general/{event_type}` 与路径穿越拦截。
   - `tests/unit/test_console_scene_config_proxy.py`：验证 Console `8765` 对 `PATCH /api/scene/{scene}/config`（非 404）与 `/ws` 双向代理。
   - `tests/integration/test_streaming_pipe_e2e.py` & `tests/ab_support.py`：拆除对 `streamer.switch_clip`/`play_music_clip` 的旁路桩，仅桩底层 OBS v5 传输层，端到端贯通《5 个核心执行阶段》。

---

## 5. 分阶段实施路线图、依赖顺序、风险控制与验证门禁

> **前置声明**：以下 Phase 0–5 为经确认启动代码改造后的分阶段执行计划。每个阶段必须通过对应的客观验证门禁后，方可推进下一阶段。

### Phase 0：配置、契约、时长探测与静态资产对齐（前置基线）
- **改动文件**：`src/shared_core/manifest.py`、`src/shared_core/content_contract.py`、`src/broadcast_director/media_probe.py`（新）、`src/broadcast_director/bundle_importer.py`、`config/scenes.json`、`bundles/active_bundle.json`、仓库既有 `bundles/*/manifest.json`。
- **依赖与风险控制**：
  - 修改 `shared_core` 必须严格遵守 `G1`（零 I/O）与 `G6`（`ai_label_required=false` 拒绝且不回填）；
  - `media_probe.probe_duration_ms()` 面对 `test_manifest_fields.py` 中的假字节 `"AAAA"` 或缺失 `ffprobe` 时，必须安全回退默认值（`8000` ms）；
  - **四方磁盘资产一致性**：修改仓库 `bundles/*/manifest.json` 时必须同步更新对应目录的 `indexes.json`、`CHECKSUMS`、`contracts/*.json`（满足 `verify_bundle_dir_b` 全量校验，且 `test_scene_media_end_to_end.py` / `test_b_scene_switch.py` 会直接复制 `bundles/`）以及 `bundles/active_bundle.json` 的 `content_sha256`；
  - 对齐 `config/scenes.json` 的 `default_scene`（如 `talent` 或补充有效 `ecommerce` bundle），确保冷启动存在可用资产。
- **客观验证门禁**：
  1. `PYTHONPATH=src .venv/bin/python scripts/guard_all.py` → 退出码 `0`（G1–G7 `ALL PASS`）
  2. `PYTHONPATH=src .venv/bin/python -m pytest -q tests/contract/ tests/unit/test_content_contract_extensions.py tests/test_manifest_fields.py` → `0 failed`

### Phase 1：单一调度器状态机闭环修复
- **改动文件**：`src/broadcast_director/bundle_playback_state.py`、`src/broadcast_director/bundle_state_machine.py`、`src/broadcast_director/selector.py`、`src/broadcast_director/scene_registry.py`、`tests/unit/test_bundle_playback_state.py`（含 `L82, L208-210, L307-309, L317-330, L377` 同步升级）。
- **依赖与风险控制**：依赖 Phase 0 的 `clip_type` / `duration_ms` 字段。`BundlePlaybackState(..., require_all_roles=True)` 默认保严，防止破坏既有契约测试；重点验证“切出再重入同一 bundle 不死锁”、“`disabled` 策略不触发冷场”、“`last_cold_switch_ms` 最小间隔防抖与仅确定切换后才置 `cold_scene_triggered = True`”。
- **客观验证门禁**：
  - `PYTHONPATH=src .venv/bin/python -m pytest -q tests/unit/test_bundle_playback_state.py tests/unit/test_bundle_selector.py tests/test_cold_scene_strategy.py` → `0 failed`

### Phase 2：执行层 `PlayoutExecutor` + `PlayoutClock` + `ObsPipeWorker` 与统一路由改造（核心解耦）
- **改动文件**：`src/broadcast_director/playout_executor.py`（新）、`src/broadcast_director/state.py`、`src/broadcast_director/api.py`、`src/broadcast_director/dyhub_bridge.py`、`tests/unit/test_ws_play_log.py`、`tests/unit/test_b_playback_dispatch.py`、`tests/unit/test_dyhub_bridge.py`、`tests/unit/test_ws_dispatch_results.py`、`tests/unit/test_playout_executor.py`（新）、`tests/unit/test_ws_mirror_protocol.py`（新）。
- **依赖与风险控制**：
  - 依赖 Phase 1 的 `on_clip_finished` / `on_opening_ended` / `on_ending_ended` 接口；
  - 严格遵守 `G3`：`playout_executor.py` 不得以任何形式（含 `TYPE_CHECKING`）反向导入 `bundle_state_machine` / `api`；
  - 严格贯彻锁序 `SceneController._lock -> PlayoutExecutor._lock -> 释放锁后投递 WsHub 与 ObsPipeWorker`；
  - `lifespan` 必须先建 `WsHub`，修复 `WsHub._broadcast` 锁内复制与 `publish()` `RuntimeError` 捕获，并在 `finally` 中等待 `PlayoutClock` 与 `ObsPipeWorker` 线程退出（`join(timeout=1.0)`）；
  - 保护 `state.conn` 并发锁，且禁止 `enter_initial_bundle()`/`PlayoutClock` 写入 `play_event`；
  - 全入口检查 `s.gate.state != AI_LIVE` 并在 `recover` 时全量平移补偿，同时对未登记在 `scenes.json` 的 `ab_env` 单 bundle 启动兜底 `require_all_roles=False` 控制器。
- **客观验证门禁**：
  - `PYTHONPATH=src .venv/bin/python scripts/guard_all.py` → 退出码 `0`（验证新文件不触发 G3 循环导入）
  - `PYTHONPATH=src .venv/bin/python -m pytest -q tests/unit/test_playout_executor.py tests/unit/test_ws_mirror_protocol.py tests/unit/test_b_api_contract.py tests/unit/test_b_playback_dispatch.py tests/unit/test_dyhub_bridge.py tests/unit/test_b_scene_switch.py tests/unit/test_ws_dispatch_results.py tests/unit/test_ws_play_log.py tests/unit/test_console_contract.py` → `0 failed`

### Phase 3：管道 B（OBS 真三通道 + `obs_pipe_state` 闸门）
- **改动文件**：`src/broadcast_director/obs_client.py`、`src/broadcast_director/streamer.py`、`tests/unit/test_obs_three_channel.py`（新）、`tests/unit/test_stream_live_media.py`、`tests/unit/test_global_audio_ducking.py`、`tests/test_ducking_strategy.py`、`tests/test_video_audio_rules.py`、`tests/test_smooth_transition.py`、`tests/test_bundle_state_machine.py`、`tests/unit/test_streamer_switch_bundle.py`、`tests/test_p0_scheduling_core.py`。
- **依赖与风险控制**：
  - 依赖 Phase 2 的 `PlayoutSnapshot` 契约与 `ObsPipeWorker`；
  - 现场 OBS 实例需具备对应输入源（默认 `"媒体-A"`、`"媒体-B"`、`"BGM音频"`、`"互动音频"`，支持环境变量覆写）；
  - 重点检查：无 `/api/stream/start` 绝不触发 `StartStream`；视频双槽任何切换均保持 `muted=True`；`start_streaming` 并发防重入且任一步失败时静音/停播已加载源并回滚至 `OBS_OFF`；`watch_media` 释放 `_RUNTIME.lock` 后再查询 OBS；7 处 `_crossfade_audio` 与 `-0.2` dB 彻底清零。
- **客观验证门禁**：
  - `PYTHONPATH=src .venv/bin/python -m pytest -q tests/unit/test_obs_three_channel.py tests/unit/test_stream_live_media.py tests/unit/test_global_audio_ducking.py tests/test_ducking_strategy.py tests/test_video_audio_rules.py tests/test_smooth_transition.py tests/test_bundle_state_machine.py tests/unit/test_streamer_switch_bundle.py tests/test_p0_scheduling_core.py` → `0 failed`

### Phase 4：管道 A（Console 网关、Preview 多格式/跨版本寻址与 Web 前端双轨镜像）
- **改动文件**：`src/console/preview.py`、`src/console/routes.py`、`src/console/shell.py`、`src/console/proxy.py`、`web/vite.config.ts`、`web/src/lib/api.ts`、`web/src/types.ts`、`web/src/pages/playback.ts`、`web/src/pages/ConsoleB.tsx`（及重建 `src/console/pages/dist/`）、`tests/unit/test_preview_media.py`、`tests/unit/test_console_scene_config_proxy.py`（新）。
- **依赖与风险控制**：
  - 依赖 Phase 2 的 WS 新消息结构；
  - 严守 `G3`：`src/console/` 绝不导入 `broadcast_director` 或 `content_factory`；
  - `preview.py` 必须先匹配 `general/{event_type}` 再匹配 `{bundle_version}/{clip_id}` 并做严格路径防穿越；
  - 前端捕获浏览器 `NotAllowedError` 时必须友好降级为“点击开启声音”按钮，绝不阻断静音 `<video>` 实时镜像。
- **客观验证门禁**：
  1. `PYTHONPATH=src .venv/bin/python -m pytest -q tests/unit/test_preview_media.py tests/unit/test_console_scene_config_proxy.py tests/unit/test_console_contract.py` → `0 failed`
  2. `cd /Users/marvin/Documents/liveHub/web && npx tsc --noEmit && npm run build` → `0 errors`

### Phase 5：端到端全链路集成验证、Lint 清理与最终交付门禁
- **改动文件**：`tests/ab_support.py`、`tests/integration/test_streaming_pipe_e2e.py` 及相关 `src/`/`tests/` Ruff 静态告警清理。
- **验收要点**：拆除过度的旁路打桩，仅在 OBS v5 传输层使用 Fake 客户端，完整跑通《5 个核心执行阶段》（冷启动常开镜像 → `start` 音画游标同步三通道推流 → 真实/模拟事件互动播报与切 bundle → 无事件轮播与冷场防抖 → `stop` 关 OBS 不影响 Web 镜像），并验证 `SAFE` 紧急制动与 `recover` 漂移补偿。
- **最终整体验收门禁**：
  1. `PYTHONPATH=src .venv/bin/python scripts/guard_all.py` → 退出码 `0`（G1–G7 `ALL PASS` + 自检 `7/7 DETECTED`）
  2. `PYTHONPATH=src .venv/bin/python -m pytest -q` → `0 failed`（新增与修复测试全量通过，跳过项仅限本机缺失真实 GPU/ExifTool/硬件后端之明确声明用例）
  3. `.venv/bin/ruff check src tests scripts` → 退出码 `0`（无残留 `F821`/`F401`/`E501` 等错误）
  4. `cd /Users/marvin/Documents/liveHub/web && npx tsc --noEmit && npm run build` → 退出码 `0`（`0` 类型错误且 `dist/` 同步构建成功）
