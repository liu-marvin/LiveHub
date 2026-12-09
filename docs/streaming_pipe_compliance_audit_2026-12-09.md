# liveHub《单一调度器 + 独立双管道》目标架构符合性审计与残留改造方案

> 审计日期：2026-12-09
> 审计对象：`/Users/marvin/Documents/liveHub` 当前工作树（分支 `streaming-pipe-redesign`，HEAD `19ad008`，含未提交改动）
> 判定基准：`revised_target_architecture.md` + 《单一调度器 + 纯管道流》4 条补充要求 + `teamwork_prompt_1f819e1d-...md` 的 R1/R2/R3 与 Acceptance Criteria
> 审计方式：逐一读取源码符号 + 实际运行只读检查与既有测试；**未主动写入任何既有源码/配置/数据文件**（活跃运行时指针的被动变化见 §1.1 披露）

---

## 0. 结论先行

**总体判定：基本符合（大规模主体已落地），但尚未 100% 完全符合；剩余差异集中在"残留清理"与"边界语义"两类，而非架构主体缺失。**

- 目标架构的 4 条核心原则中，**"单一调度器 + 内部时钟 + 执行层广播 + OBS 闸门 + Web 常开镜像 + OBS 三通道"主体均已实现并有代码/测试支撑**。
- 6 项核心改造动作里，**第 1~4、6 项主体已落地**；第 5 项（状态机复位）部分落地；第 6 项的"多套调度残留"仅剩旁路入口。
- 3 个正交状态机中，**调度器 Bundle 状态机与 OBS 开关状态机已实现**；**"Web Preview MIRRORING 状态机"没有显式状态机实现**（行为上是常开镜像，但不是状态机）。
- 用户补充要求 1~4 **全部有实现支撑**；要求 4（双视频静音 + 独立音频轨）落地最完整。
- 未彻底斩断 `MEDIA_ENDED` 依赖：主链已不依赖，但有 3 处残留引用。
- 既有文档 `docs/streaming_pipe_gap_and_migration_plan.md` 的"现状"章节**已过期**，不能作为当前事实引用（详见 §1.3）。

> 重要背景：本仓库当前工作树并非"未改造的旧系统"。`streaming-pipe-redesign` 分支已包含 `playout_executor.py`、`bundle_playback_state.py`、`media_probe.py` 等新文件及大量测试，说明目标架构已被前序工作大幅实现。因此本报告的定位是**符合性审计 + 残留差距收敛方案**，而不是从零开始的迁移方案。

---

## 1. 审计基线与实测记录

### 1.1 只读约束核验

| 项 | 审计前 | 审计后 | 结论 |
|---|---|---|---|
| `git diff` SHA-256 | `dbd20ffd90ca67ae455db93b6bfc661a9f9f1fb1ae588bbae33f5e87f5c853be` | 见 §6 复核 | 源码/配置未被本次审计主动编辑 |
| `git status --porcelain` SHA-256 | `8dfc945132bff5c2162ed5e1e7cc6a79dc1b74877746351a858368dfb09772d6` | 见 §6 复核 | 仅由本次审计新增本报告一个 Markdown 文件 |

**必须如实披露的运行时副作用**：`bundles/active_bundle.json` 是**被运行中的服务持续改写的活跃运行时指针**。审计期间它的 `activated_at_ms` / `bundle_version` 至少发生 3 次变化（`v-talentda-aab9cdd5684e` → `v-talent-qiansi_xi-20261206181254` → `v-talentda-aab9cdd5684e`，时间戳递增）。变化来源为运行中服务与既有测试的写指针逻辑（`bundle_importer.py:929-988`），**不是本次审计对文件的主动编辑**。因此 `git diff` 整体哈希无法在审计前后保持不变；已核实除该活跃指针外，其余既有源码/配置/数据文件均未被本次审计改动。本次审计未对该文件执行任何写操作；曾尝试恢复但被安全策略正确拒绝，未产生任何写入。

分支/HEAD：`streaming-pipe-redesign` / `19ad008 feat(streaming-pipe): Tickets 12-13 E2E tests for streaming pipe`。
注意：审计开始时工作树已有大量未提交改动（含既有 `M`/`D`/`??` 条目）。这些均非本次审计产生，本报告仅以"当前工作树实际文件内容"为现状依据。

### 1.2 实际执行的命令与观测结果（区分"实测"与"静态核查"）

| # | 命令 | 退出码 | 实测结果 |
|---|---|---|---|
| 1 | `.venv/bin/python -m pytest -q tests/unit/test_playout_executor.py tests/unit/test_bundle_playback_state.py tests/unit/test_scene_controller_cycle.py tests/unit/test_obs_three_channel.py tests/unit/test_ws_mirror_protocol.py tests/unit/test_preview_media.py tests/unit/test_stream_live_media.py tests/unit/test_global_audio_ducking.py tests/integration/test_streaming_pipe_e2e.py tests/test_cold_scene_strategy.py` | 0 | **134 passed, 6 skipped, 1 warning in 2.28s**，0 failed |
| 2 | `.venv/bin/python -m ruff check src tests scripts` | 0 | `All checks passed!` |
| 3 | `.venv/bin/python -m pytest --collect-only -q` | 0 | `792 tests collected in 0.20s` |
| 4 | `cd web && npx tsc --noEmit` | 0 | 无输出，`web/node_modules` 存在，tsc 5.7.3（**实测通过**） |
| 5 | `.venv/bin/python -m compileall -q src tests` | 0 | 无输出，语法检查通过 |
| 6 | `python3 -m pytest --collect-only -q`（系统 python3） | 4 | 失败：`ModuleNotFoundError: No module named 'obsws_python'`；必须使用 `.venv/bin/python` |

6 个 skip 均来自 `tests/unit/test_preview_media.py:80,92,103,113,121,129`，原因是真实后端未配置（`MING_TTS_GGUF / FLASHHEAD_MODEL_DIR / FLASHHEAD_RUNNER / EXIFTOOL_BIN / LIVEHUB_BENCH_JSON`），属显式跳过，非通过也非失败。

**未执行/未核实**：全量 792 项 pytest、`guard_all.py`、`npm run build`、端到端真实 OBS/直播间联调。这些不构成失败证据，仅说明本次未实测。

### 1.3 既有文档的时效性交叉验证

- `docs/streaming_pipe_gap_and_migration_plan.md`：其"现状"声称 ruff 286 errors、`default_scene=ecommerce`、active 指向 `v-test-e2e-bundle`、仓库无 `PlayoutExecutor/PlayoutClock`。**均与当前代码/实测不符**（实测 ruff 0 error；`config/scenes.json:3` 为 `talent`；`bundles/active_bundle.json:3` 为 `v-talentda-aab9cdd5684e`；`playout_executor.py:420` 与 `:1251` 存在类定义）。该文档应视为**过期快照**。
- `docs/specs/streaming-pipe-redesign.md`：其"已落地"声称多数有代码与实测支撑（`/api/stream/play` 返回 422 deprecated 于 `api.py:2261-2270`；PATCH 于 `api.py:2065-2109`；三通道与 Web 镜像见 §3）。其 §9 的 tsc/build/全量测试声称本次仅 tsc 得到实测验证。

---

## 2. 对照矩阵总览

图例：✅ 符合｜🟡 部分符合｜❌ 不符合/缺失｜⚪ 未核实

| 基准条目 | 判定 | 关键依据（文件:行 / 符号） |
|---|---|---|
| 原则1：单一调度器启动即运行 | 🟡 | `api.py:729-732` WsHub 先初始化；`api.py:823-833` SceneController 创建；`api.py:857-862` 自动进入初始 bundle **受 `gate.state == "AI_LIVE"` 条件约束** |
| 原则1：外部事件 + 自调度/冷场 | ✅ | `api.py:1410` `/api/event`；`api.py:1414-1442` `/api/dyhub/callback`；`bundle_state_machine.py:604-622` `check_cold_scene`；`selector.py:134-306` `pick_next_bundle_cold` |
| 原则2：执行层内部时钟 | ✅ | `playout_executor.py:1251` `PlayoutClock`；`:1024-1121` `tick()` 按 `duration_ms` 推进并回调 `on_clip_finished`/`check_cold_scene` |
| 原则2：双管道广播、零选片 | ✅ | `playout_executor.py:765-776` `_publish_ws("video_play")` 先于 `:778-793` enqueue OBS 任务；`:834-863` 音频同理 |
| 原则3A：Web 常开镜像 | 🟡 | `ConsoleB.tsx:31-33` 纯镜像声明；`:688-842` 消费 WS；但非 `AI_LIVE` 时暂停（`:785-799`），属合规门控而非 streaming 驱动 |
| 原则3B：OBS 开关闸门 | 🟡 | `api.py:2141-2206` start 同步快照；`:2208-2219` stop 仅停 OBS；但 `streamer.py:1311` `supervise()` 自行 `_start_streaming()` |
| 状态机1：Bundle 状态机 | 🟡 | `bundle_playback_state.py:20-25` `BundlePhase` 五阶段；`reset_to_idle()` 在下一 bundle 激活时才调用（`bundle_state_machine.py:547-548`） |
| 状态机2：OBS 开关状态机 | ✅ | `playout_executor.py:35` `ObsPipeState`；`:573/582/592/602` 状态迁移 |
| 状态机3：Web MIRRORING | ❌ | `src/`、`web/src/` 全库检索 `MIRRORING` 无命中；行为满足但无显式状态机 |
| 5 阶段流程 | 🟡 | 阶段 1/2/3/5 有代码支撑；阶段 4 冷场由内部 1s tick 驱动，但 `MIRRORING` 状态机缺失 |
| 改造动作1：斩断 MEDIA_ENDED | 🟡 | 主链已切断（`playout_executor.py:1024-1121`），但 `streamer.py:1485`、`obs_client.py:902`、`bundle_playback_state.py:303` 残留 |
| 改造动作2：分离广播与闸门 | 🟡 | `switch_clip`/`play_music_clip` 已加闸门（`streamer.py:457/837`）且无 StartStream；但 `supervise()` 旁路 |
| 改造动作3：OBS 三通道 | 🟡 | 主体已落地（`obs_client.py:43-44/448-459/943-946`）；残留单缓冲回退 `:685-686/706-718/920-941`、`_crossfade_audio` 遗留语义 |
| 改造动作4：Web 音频轨 + 去暂停 | 🟡 | 双 `<video>` + 双 `<audio>` 已落地（`ConsoleB.tsx:1397-1414`）；`streaming===false` 暂停逻辑**已不存在**（已核实）；但 `compliance_state!==AI_LIVE` 仍暂停 |
| 改造动作5：状态机复位/指针同步 | 🟡 | 五阶段存在；`reset_to_idle()` 时机偏晚；指针 `state.active` 主路径同步良好（`api.py:689-710`） |
| 改造动作6：唯一入口 + PATCH + 防抖 | 🟡 | `scheduler.prepare/switch` 无调用方；PATCH 存在（`api.py:2065`）；防抖存在（`selector.py:170-172`）；但 `api.py:1315-1338/2243-2250` 仍有旁路 |
| 补充要求1 | 🟡 | 同原则1（启动条件受限） |
| 补充要求2 | ✅ | `playout_executor.py:420` `PlayoutExecutor.execute_action` |
| 补充要求3 | 🟡 | 同原则3（数据一致已满足，Web MIRRORING 显式状态机缺失） |
| 补充要求4 | 🟡 | 视频强制静音 + 独立音频轨已落地；残留 `director.switch("camera")` 写非媒体路径（`streamer.py:1506-1508`） |

---

## 3. R1 逐项差异分析

### 3.1 核心架构原则（4 条）

#### 原则 1：单一调度器（`SceneController`）服务启动即自动启动、永续调度
- **现状（已核实）**：
  - `src/broadcast_director/api.py:729-732`：`lifespan` 中第一步 `hub = WsHub(); hub.bind_loop(); app.state.ws_hub = hub`。
  - `api.py:743-757`：构造 `PlayoutExecutor(... ws_hub=hub, obs_adapter=streamer ...)`。
  - `api.py:823-833`：创建 `SceneController(...)`，绑定 `on_action`/`on_scene_switch`/`on_bundle_activated`。
  - `api.py:857-862`：自动进入初始 bundle 的条件是 `state.scene_controller and state.gate.state == "AI_LIVE" and get_current_machine() is None`，即**合规闸门非 `AI_LIVE` 时不自动进入**。
  - `api.py:891-894`：`executor.start_worker()` + `PlayoutClock(...).start()`。
  - 补充入口：`api.py:633-660` `_ensure_scheduler_active`，被 `/api/stream/start`（`api.py:2162`）调用以补激活。
- **差异程度**：🟡 轻微。调度器确实在启动时创建并永续运行，但"启动即按默认场景开始调度"受 `state.gate.state == "AI_LIVE"` 条件约束，与"服务启动即启动、无条件按默认场景调度"的表述有偏差。
- **差异点**：冷启动且合规态为 `SAFE`/等非 `AI_LIVE` 时，只有闸门对象与控制器在内存，未进入初始 bundle；必须由合规恢复/start 接口触发。

#### 原则 1（续）：外部事件 + 无事件自调度/冷场
- **现状（已核实）**：
  - `api.py:1410-1412` `POST /api/event` → `_handle_event`；`:1398` `event_adapter.normalize`；`:1400` `event_adapter.ingest(... decide)`。
  - `api.py:1414-1442` `POST /api/dyhub/callback`：验签 → `parse_payload` → `to_event_fields` → `_handle_event`；`dyhub_bridge.py:184-214` `register_stream_callback` 订阅 chat/gift/member/like/follow；开关 `dyhub_bridge.py:22-23` `DYHUB_INTEGRATION_ENABLED` 默认 `"false"`。
  - `api.py:1293-1313` `decide()` 内调用 `scene_controller.handle_user_event`/`handle_global_event`。
  - `bundle_state_machine.py:604-622` `SceneController.check_cold_scene`；`bundle_playback_state.py:201-226` 冷场判定与触发；`selector.py:134-306` `pick_next_bundle_cold`（`:170-172` 防抖）。
  - 触发源为内部 tick：`playout_executor.py:1082-1085` 每秒置 `need_status`，`:1114-1119` 调 `check_cold_scene`。
- **差异程度**：✅ 符合。
- **注意**：直播间真实互动依赖 `DYHUB_INTEGRATION_ENABLED`，默认关闭时该入口不可用；Web 手动模拟事件始终可用。

#### 原则 2：执行层统一状态 + 内部时钟、零选片、双管道广播
- **现状（已核实）**：
  - `playout_executor.py:1024-1121` `tick()`：按 `snap.video.duration_ms` 推进 `cursor_ms`（`:1046-1056`），到期置 `finished_clip` 并回调 `sched.on_clip_finished`（`:1107-1112`）；BGM 游标与到期（`:1059-1067`）；通用音频到期自动恢复并广播 `audio_restore`（`:1069-1100`）；每秒 1s 节拍触发冷场检查（`:1114-1119`）。
  - `playout_executor.py:1251` `PlayoutClock`，`:1282-1287` `_run` 每 0.1s 调 `tick()`；仅由 `api.py:893-894` 启动。
  - 选片在 `SceneController`：`bundle_state_machine.py:582-602` `on_clip_finished` 按 phase 派发；执行层只读处理结果。
  - 双管道广播：`playout_executor.py:765-776` 先 `_publish_ws("video_play", ...)`，`:778-793` 再 enqueue `_ObsPipeTask`；音频 `:834-846` → `:848-863` 同理。
- **差异程度**：✅ 符合（主体）。
- **残留**：见 §3.4 改造动作 1 的 `MEDIA_ENDED` 残留。

#### 原则 3A：Web Preview 常开镜像、不受推流开关影响
- **现状（已核实）**：
  - `ConsoleB.tsx:31-33` 注释明确"预览专用调度逻辑已移除（Ticket 06）…纯镜像模式…所有调度逻辑已下沉至 B-core"。
  - `ConsoleB.tsx:506-512` `handleEnded` 纯镜像、不自动续播。
  - `ConsoleB.tsx:688-842` 全量消费 WS 帧：`video_play|play`（`:688`）、`audio_play`（`:703`）、`audio_duck|audio_restore`（`:725`）、`general_audio`（`:736`）、`status`（`:759`）、`alert`（`:844`）。
  - 服务端每次新连接（含重连）主动推 `status` 首帧：`api.py:938-947`；快照结构 `playout_executor.py:160-189`。
  - `/api/preview` 本地分发不查 OBS：`shell.py:211-220`。
- **差异程度**：🟡 轻微。
- **差异点**：`ConsoleB.tsx:785-799` 在 `compliance_state !== 'AI_LIVE'` 时暂停所有 `<video>` 与两条 `<audio>`。这是合规门控，语义上"非 `streaming` 驱动"，但客观上造成"非常开"。是否需要保留属业务决策，不应直接删除；但需在验收口径中明确区分"合规暂停"与"推流开关暂停"。

#### 原则 3B：OBS 闸门仅受 start/stop 控制、不反向控制调度
- **现状（已核实）**：
  - `api.py:2141-2206` `post_stream_start`：校验合规 → `_ensure_scheduler_active` → `executor.try_begin_obs_sync()` → `executor.snapshot()` 传入 `streamer.start_streaming(..., snapshot=snap)` → `commit_obs_streaming()`；并注册 DyHub webhook。
  - `api.py:2208-2219` `post_stream_stop`：仅 `executor.disable_obs_pipe()` + `streamer.stop_streaming()`，无 WS 断开、无调度器停止。
  - `streamer.py:447-458` `switch_clip` / `:827-838` `play_music_clip` 开头均有 `if not _is_obs_pipe_streaming(): return {"accepted": True, "skipped": "obs_pipe_off"}`，函数体内无 StartStream。
  - **旁路**：`streamer.py:1311` `supervise()` 在自动重连时调用 `_start_streaming()`；`streamer.py:994` `stop()` 由 lifespan 关闭清理 `api.py:915` 调用。
- **差异程度**：🟡 轻微。
- **差异点**：`supervise()` 是 OBS 内部自愈，不经过 `/api/stream/start`；若严格按"仅受 start/stop 控制"判定，则属偏差；但它不反向控制调度器，符合"不反向控制"的核心约束。

### 3.2 三个正交状态机

#### 状态机 1：调度器 Bundle 状态机
- **现状**：`bundle_playback_state.py:20-25` 定义 `BundlePhase = IDLE / OPENING / MAIN_LOOP / ENDING / TRANSITIONING`。
  - `:138-180` `on_enter_bundle`：非 IDLE 直接返回；`:145` 置 OPENING；`:177-178` 无 opening 时直接 `on_opening_ended()`。
  - `:182-199` `on_opening_ended`：`:187` OPENING → MAIN_LOOP 并起播首个 main，符合"OPENING 播完再进 MAIN_LOOP"。
  - `:391-407` `on_main_clip_ended`：自然播完自动下一片。
  - `:319-341` `request_switch` → ENDING；`:343-365` `on_ending_ended` → TRANSITIONING 并 `switch_bundle`，**不在此时置 IDLE**。
  - `:367-374` `reset_to_idle()` 由 `bundle_state_machine.py:547-548` `_activate_new` 在激活新 bundle 时调用。
- **差异程度**：🟡 轻微。`TRANSITIONING → IDLE` 的复位发生在"下一 bundle 激活时"而非"ending 结束瞬间"，与目标状态图的时序不同；但在切换完成后状态确实复位，功能等价。

#### 状态机 2：OBS 推流开关状态机
- **现状**：`playout_executor.py:35` `ObsPipeState = Literal["OBS_OFF", "OBS_SYNCING", "OBS_STREAMING"]`；`:573` `try_begin_obs_sync` → OBS_SYNCING；`:582` `commit_obs_streaming` → OBS_STREAMING；`:592`/`:602` rollback/disable → OBS_OFF。`streamer.py:124-128` `set_obs_pipe_enabled` 同步置 `obs_pipe_enabled` 与 `obs_pipe_state`；`:147-149` `_is_obs_pipe_streaming()` 判定。
- **差异程度**：✅ 符合。状态机与调度器正交，stop 不干扰调度。

#### 状态机 3：Web Preview `MIRRORING` 常开状态机
- **现状**：`src/`、`web/src/` 全库检索 `MIRRORING|mirroring` **无命中**。`web/src/types.ts:1` `Mode = 'unconfigured' | 'live'`；`playout_executor.py:174` `"mode": snap.get("mode", "unconfigured")`。前端行为是常开镜像，但没有以 `MIRRORING` 命名的显式状态机或状态字段。
- **差异程度**：❌ 明确差异。
- **差异点**：若验收要求"3 个显式状态机"，需新增前端/契约层的 `MIRRORING` 状态定义；若只要求行为，则当前满足。

### 3.3 五个执行阶段（时序图）

| 阶段 | 目标 | 现状 | 判定 |
|---|---|---|---|
| 1 服务启动→调度开跑、Web 有音有画、OBS 关闭 | `Boot→SC→EX→Web` | `api.py:729-732/857-894`；`obs_pipe_enabled` 默认 False（`streamer.py:103`、`playout_executor.py:154`、`state.py:51`） | 🟡 受 `AI_LIVE` 条件约束 |
| 2 start→同步当前音画游标→StartStream | `api.py:2162-2191` + `streamer.py:655-729` `_sync_obs_channels_from_snapshot` + `obs_client.py:1020-1031` `SetMediaInputCursor` | 快照只含视频 + BGM，**未同步 `general_audio_event`** | 🟡 轻微 |
| 3 外部事件→全局音频鸭降或切 bundle | `api.py:1410-1442` → `decide()` → `playout_executor.py:899-906` `general_audio` / `:934-939` `audio_duck` | 双管道并行下发已实现 | ✅ |
| 4 无事件→内部 1s tick 冷场切 bundle | `playout_executor.py:1114-1119` → `check_cold_scene` → `selector.py:134-306` | 已实现，`MIRRORING` 显式状态机缺失 | 🟡 |
| 5 stop→仅关 OBS、调度与 Web 不受影响 | `api.py:2208-2219`；`playout_executor.py:600-608` disable_obs_pipe 仅改状态 + publish_status | 已实现；`user_stopped=True` 阻断 OBS 自愈（`streamer.py:1288-1293`）但属管道内部 | ✅ |

### 3.4 六项核心改造动作

#### 动作 1：建立内部时钟，斩断 OBS `MEDIA_ENDED` 依赖
- 主体已落地：`playout_executor.py:1251` `PlayoutClock` + `:1024-1121` `tick()` 驱动 `on_clip_finished`/`check_cold_scene`。
- **残留（已核实）**：
  1. `streamer.py:1485` `switch_bundle` 的 ending 等待轮询仍以 `if status.get("mediaState") == MEDIA_ENDED: break` 为结束条件（`:1474-1486`）。在 `src/` 内检索 `switch_bundle(` 仅命中定义 `:1412`，未见运行时调用方，故为**死路径残留**。
  2. `obs_client.py:902` `if old_state != MEDIA_ENDED:` 仍按其决定音频交叉淡入。
  3. `bundle_playback_state.py:303` 注释仍写"音量恢复由 MEDIA_ENDED 触发"，与实际实现（内部时钟到期双路 `audio_restore`，`playout_executor.py:1069-1100`）不符。
- 判定：🟡 主体符合，需清理 3 处残留。

#### 动作 2：分离"执行层广播"与"OBS 闸门"
- 已落地：`api.py:729-732` WsHub 先初始化；`switch_clip`/`play_music_clip` 已加 `_is_obs_pipe_streaming()` 闸门且函数体内无 StartStream（`streamer.py:457/837`）。
- 残留：`streamer.py:1311` `supervise()` 旁路 `_start_streaming()`。
- 判定：🟡。

#### 动作 3：OBS 真三通道（2 静音视频槽 + 1 独立音频轨）
- **主体已落地（已核实）**：
  - `obs_client.py:37-38` `MEDIA_SOURCE_A/B` 默认 `"媒体-A"/"媒体-B"`；`:448` `slots` 双槽；`:459` `video_muted: bool = True`；`:467` `dual_buffer = (slots[0] != slots[1])`。
  - 静音：`obs_client.py:943-946` `_enforce_video_mute()` = `SetInputMute(inputMuted=True)` + `SetInputVolume(-60.0)`；`:1082-1086` `load_video_and_seek()` 传 `muted=True, volume_db=-60.0`；`streamer.py:468-479/788-789/912-945` 显式静音。
  - 双缓冲：`obs_client.py:730-731` `standby()`；`:833-918` `_switch_dual_buffer()`（reset_dissolve→显示新槽→MEDIA_RESTART→dissolve_out 旧槽）。
  - 独立音频：`obs_client.py:43-44` `BGM_AUDIO_SOURCE`（默认"BGM音频"）/ `GENERAL_AUDIO_SOURCE`（默认"互动音频"）；`streamer.py:852-857` play_music → BGM 源；`:541-547` duck / `:550-556` restore → BGM 源；`:1710-1722` general_audio → 互动源。音频不复用视频槽。
  - `_crossfade_audio`：`obs_client.py:733` 签名 `(old_slot: int, new_slot: int)`；唯一调用点 `:903` `self._crossfade_audio(old, slot)` 两参数，**签名一致，当前无 TypeError**；且 `video_muted=True` 时该分支（`:890-892`）被跳过，实际不可达。
- **残留**：
  1. `obs_client.py:685-686/706-718/920-941` 保留单缓冲回退（仅两槽同名时触发）。
  2. `obs_client.py:733-759` `_crossfade_audio` 仍对视频槽做音量淡化，属遗留语义（在 `video_muted=False` 时可触发）。
  3. `streamer.py:1506-1508` `switch_bundle` 的 `camera_switch` 分支 `director.switch("camera")` 把字符串 `"camera"` 写入视频槽（`obs_client.py:696-700`），并非 opening/main/ending 媒体文件，违反"视频槽只播 opening/main/ending"。
- 判定：🟡 主体符合，残留需清理。

#### 动作 4：Web 预览支持静音视频 + 独立音频轨
- **主体已落地（已核实）**：
  - `preview.py:34` `_AUDIO_SUFFIXES = (".mp3", ".wav", ".aac", ".m4a", ".ogg")`；`:36-45` `_MEDIA_TYPES` 映射；`:398-424` `_resolve_bundle_clip` 按 `bundle_version` 两段寻址 + 目录逃逸防护；`:448-463` `/api/preview/general/{event_type}`。
  - `ConsoleB.tsx:1397-1412` 两个 `<video>`（真双缓冲）；`:1413-1414` 两条独立 `<audio>`（`bgmAudioRef`/`generalAudioRef`）；`:725-733` duck/restore 落 `bgmAudioRef.current.volume = dbToVolume(duck_db)`；`:744-754` general_audio 播放。
  - **"去掉 `streaming === false` 暂停视频"已落实**：对 `ConsoleB.tsx` 全文 grep `streaming` 仅 9 处（`:167/763/822/1104/1123/1127/1481/1490/1498`），无一处据此暂停；`:822` 是正向 play 条件，`:1481` 仅状态文字。`playback.ts` 全文 251 行无任何 `pause`/`streaming` 判断。
- 残留：`ConsoleB.tsx:785-799` `compliance_state !== 'AI_LIVE'` 时暂停视频与音频（合规门控，非 streaming 驱动）；`ConsoleB.tsx:1019-1029` 切场景时 pause/removeAttribute/load。
- 判定：🟡 符合度较高；`streaming===false` 暂停项**已无对应代码**，验收时应据此更新 checklist。

#### 动作 5：修复状态机死锁与指针脱节
- 五阶段与复位函数均存在（见 §3.2 状态机 1）。
- `state.active` / `active_bundle.json` 主路径同步良好：`api.py:689-710` `_sync_bundle_activated` 写指针并回读 → `bundle_importer.py:929-988` `switch_scene_pointer`（`:952-963` payload 含 `bundle_version`/`prev_version`/`content_sha256`/`state:"active"`；`_atomic_pointer` `:136-145` fsync + 回读 + `os.replace`）；其他写点在 `api.py:1460/1486/1943/2020`、`streamer.py:1513/1569`，均写后回读。`api.py:708-709` 捕获异常时只 warning 不回读，但此时文件也未写，仍一致。
- 残留：`reset_to_idle()` 在下一 bundle 激活时才调用，非 ending 结束瞬间。
- 判定：🟡 轻微。

#### 动作 6：清理多套调度残留与网关缺口
- `scheduler.py:71` `prepare` / `:86` `switch`（含 `MAX_SWITCH_PER_MIN=12`）**定义仍存在**，但 `src/` 全量检索无调用方；`api.py` 只用 `scheduler.reset_runtime()`（`:738`）、`ensure_runtime()`（`:739`）、`record_play()`（`:1368/2257`）。
- PATCH 路由存在：`api.py:2065-2066` `@app.patch("/api/scene/{scene_key}/config")`，`:2084` 校验策略集合，`:2098-2101` 原子写回 `config/scenes.json`，`:2104` 重载 catalog，`:2107-2109` 同步运行中调度器；网关 `routes.py:67` 放行前缀。参数名是 `{scene_key}` 而非目标描述的 `{scene}`（URL 模式语义一致）。
- 冷场防抖存在：`selector.py:170-172`。
- **旁路（已核实）**：
  1. `api.py:1315-1338` `ab_env 最小空事件兜底`：直接 `selector.pick_composed_with_reason(...)` 并构造 `ScheduleAction(type="play_clip")`，绕过 SceneController。
  2. `api.py:2221-2259` `post_stream_force_next`：直接构造 `ScheduleAction(type="play_clip", clip_id=req.clip_id)` 并 `executor.execute_action(...)`（`:2243-2250`）。
  3. `api.py:2056-2057` 场景切换后直接 `execute_action(... switch_bundle ...)`。
- 判定：🟡 主体符合，"SceneController 唯一入口"有 3 处例外。

### 3.5 四条用户补充要求

1. **补充要求 1**（单一调度器启动即跑、外部事件、无事件自调度/冷场）：🟡。已实现，但自动进入初始 bundle 受 `gate.state == "AI_LIVE"` 约束（`api.py:857-862`）；直播间互动入口默认关闭（`dyhub_bridge.py:22-23`）。
2. **补充要求 2**（执行层执行播放）：✅。`playout_executor.py:420` `PlayoutExecutor` + `execute_action`，`:765-863` 双管道扇出。
3. **补充要求 3**（执行层播放直推 Web 镜像；start/stop 只管 OBS；两管道数据一致）：🟡。数据一致性已实现（同一 `PlayoutSnapshot` 扇出，WS 帧先发、OBS 任务后入队）；差异仅为 Web `MIRRORING` 无显式状态机 + 合规态暂停。
4. **补充要求 4**（OBS 双视频静音 + 独立音频轨）：🟡。主体完整落地；残留 `director.switch("camera")` 写非媒体路径与单缓冲回退。

---

## 4. R2 模块与文件级改造方案（仅针对上述残留差异）

> 以下为**建议方案**，本报告未执行任何修改。按"改动面从小到大、风险从低到高"排序。

### 4.1 阶段一：纯清理、零行为变更（低风险）

| 步骤 | 文件 | 改动 | 验证方式 |
|---|---|---|---|
| 1.1 | `src/broadcast_director/bundle_playback_state.py:303` | 删除"音量恢复由 MEDIA_ENDED 触发"过期注释，改为指向 `playout_executor.py:1069-1100` 内部时钟恢复 | `ruff check src tests scripts` + 检索 `MEDIA_ENDED` 仅剩 3 处 |
| 1.2 | `src/broadcast_director/streamer.py:1412,1474-1486` | 删除 `switch_bundle` 中已无调用方的 ending `MEDIA_ENDED` 轮询（若确认无外部调用）；如保留则加注释说明为兼容路径 | 检索 `switch_bundle(` 调用方；`pytest tests/unit/test_streamer_switch_bundle.py` |
| 1.3 | `src/broadcast_director/obs_client.py:733-759,890-903` | 在 `video_muted=True` 下彻底跳过 `_crossfade_audio`，或将其重命名为 `_crossfade_video_volume_legacy` 并加弃用注释 | `pytest tests/unit/test_obs_three_channel.py -q` |
| 1.4 | `docs/streaming_pipe_gap_and_migration_plan.md` | 标注为"过期快照"并指向本报告，避免后续被误当现状 | 文档评审 |

**依赖顺序**：1.1 → 1.2 → 1.3 → 1.4（1.2 需先确认无外部调用）。
**风险点**：1.2 若有未检索到的外部/动态调用，删除会破坏兼容；建议先仅加注释、下一阶段再删。

### 4.2 阶段二：OBS 视频槽纯净性（中风险）

| 步骤 | 文件 | 改动 | 验证方式 |
|---|---|---|---|
| 2.1 | `src/broadcast_director/streamer.py:1506-1508` | `camera_switch` 分支不再调用 `director.switch("camera")` 写视频槽；改为 OBS scene 切换专用 API 或显式noop + 日志 | 新增/更新 `tests/unit/test_obs_three_channel.py` 断言视频槽只接收 opening/main/ending 路径 |
| 2.2 | `src/broadcast_director/obs_client.py:685-686,706-718,920-941` | 评估单缓冲回退：若生产配置两槽名恒不同，可删除回退分支；否则保留并在启动日志中显式告警 | `pytest tests/unit/test_obs_three_channel.py tests/unit/test_stream_live_media.py -q` |
| 2.3 | `src/broadcast_director/streamer.py:1311` | `supervise()` 自愈重连改为打日志并要求显式 `POST /api/stream/start`，或保留但写入 `obs_pipe_state=OBS_SYNCING` 走同一状态机 | 新增测试：stop 后 supervise 不自行恢复推流 |

**依赖顺序**：2.1 → 2.2 → 2.3。
**风险点**：2.1 涉及 `camera_switch` 业务语义，需与 owner 确认该转场的预期表现后再改；2.3 改变断线自愈行为，需明确 SLA。

### 4.3 阶段三：状态机与调度入口收敛（中高风险）

| 步骤 | 文件 | 改动 | 验证方式 |
|---|---|---|---|
| 3.1 | `web/src/types.ts`、`web/src/pages/ConsoleB.tsx` | 引入显式 `PreviewPipeState = 'MIRRORING' | 'PAUSED_BY_COMPLIANCE'`，在 status 帧消费处（`:759-842`）维护该状态并暴露到前端可观测层；明确 `PAUSED_BY_COMPLIANCE` 为合规门控而非 OBS 开关 | `npx tsc --noEmit` + 新增 `tests/unit/test_ws_mirror_protocol.py` 用例 |
| 3.2 | `src/broadcast_director/bundle_playback_state.py:343-374`、`bundle_state_machine.py:547-548` | 将 `reset_to_idle()` 提前到 `on_ending_ended()` 末尾（TRANSITIONING 完成即复位），保留 `_activate_new` 的兜底重置 | `pytest tests/unit/test_bundle_playback_state.py tests/unit/test_scene_controller_cycle.py -q` |
| 3.3 | `src/broadcast_director/api.py:1315-1338,2243-2250,2056-2057` | 将 3 处旁路统一改为经 `SceneController` 的 `emit(action)` 或直接调用 `executor.execute_action` 前统一打点，确保"唯一调度入口"可审计（可保留功能但加 `source` 标记） | 新增测试：所有 `play_clip` 动作均带 `scheduler_source` 字段 |
| 3.4 | `src/broadcast_director/scheduler.py:71,86` | 删除无调用方的 `prepare` / `switch`（含 `MAX_SWITCH_PER_MIN`）或标记 `@deprecated` | `ruff check src tests scripts` + 全量 pytest |

**依赖顺序**：3.1 → 3.2 → 3.3 → 3.4。
**风险点**：3.3 涉及事件主链与 force_next，须先确认 `ab_env` 场景（无 scenes.json 登记的单 bundle）是否依赖该兜底，否则会破坏兼容。

### 4.4 阶段四：启动契约与验收口径对齐（低风险）

| 步骤 | 文件 | 改动 | 验证方式 |
|---|---|---|---|
| 4.1 | `src/broadcast_director/api.py:857-862` | 明确并记录"启动自动进入初始 bundle"的条件语义：若目标要求无条件启动，则移除 `gate.state == "AI_LIVE"` 条件并把合规门控下沉到执行层消费；若条件是有意设计，则在 spec 中写明 | 新增启动测试：不同 compliance 初态下 `get_current_machine()` 的期望 |
| 4.2 | `src/broadcast_director/streamer.py:655-729` `_sync_obs_channels_from_snapshot` | start 快照同步补上 `general_audio_event` / `duck_db` 的当前值（目前只同步 BGM），使"两个管道接收数据完全一致"在 start 瞬间也成立 | 扩展 `tests/unit/test_obs_three_channel.py` 断言 start 后 duck 状态一致 |
| 4.3 | `docs/specs/streaming-pipe-redesign.md` + 本报告 | 把 `streaming===false` 暂停项标记为"已消除"；把"MIRRORING 显式状态机"标记为"新增待办"或"行为等价、不建状态机"的决策项 | 文档评审 |

**依赖顺序**：4.1（需 owner 决策）→ 4.2 → 4.3。
**风险点**：4.1 是架构语义决策，必须由 owner 明确"启动即调度"是否真的无条件；不得自行拍板。

### 4.5 关键契约/协议变更清单（供实施时参照）

- **WebSocket 消息类型**（已核实，无需变更）：`video_play` / `audio_play` / `audio_duck` / `audio_restore` / `general_audio` / `status` / `alert`（`playout_executor.py:1136-1139`、`api.py:385-397`）。若做 3.1，建议新增 `preview_pipe_state` 字段到 `status` payload（`playout_executor.py:160-189`）。
- **OBS 通道结构**（已核实）：视频 `MEDIA_SOURCE_A`/`MEDIA_SOURCE_B`（静音 -60dB） + 音频 `BGM_AUDIO_SOURCE`/`GENERAL_AUDIO_SOURCE`。阶段二只做"纯净性"约束，不新增通道。
- **状态机流转**：调度器五阶段 + OBS 三态保持；新增前端 `MIRRORING`/`PAUSED_BY_COMPLIANCE` 可观测态（可选）。
- **`/api/stream/start` 快照同步**：当前同步 video + BGM + cursor；阶段四补 `general_audio`/`duck_db`。

---

## 5. 风险、未核实项与决策请求

### 5.1 未核实项（不得当作事实）
- `switch_bundle()`（`streamer.py:1412`）是否有 `src/` 之外的运行时调用方（动态导入/测试/外部脚本）——只检索到定义。
- 全量 792 项 pytest 与 `guard_all.py` 的结果——本次未执行。
- `npm run build`——本次未执行（`tsc --noEmit` 已实测通过）。
- 直播间真实互动端到端（DyHub webhook 默认关闭）——未联调。
- `bundle_importer.py:680` 附近 media_probe 调用的上下文——仅 Grep 命中，未逐行读。
- 断线重连期间事件帧是否按 `seq` 补发——见到 `seq` 字段但未核实补帧逻辑。

### 5.2 需 owner 决策的 3 个点
1. **启动语义**：`api.py:857-862` 的 `gate.state == "AI_LIVE"` 条件是否保留？"服务启动即按默认场景调度"是否要求无条件？
2. **Web 暂停语义**：`ConsoleB.tsx:785-799` 的合规态暂停是否视为"常开镜像"的违规？若保留，验收口径需改写。
3. **显式状态机**：是否要求新增前端 `MIRRORING` 显式状态机（阶段三 3.1），还是接受行为等价即可。

### 5.3 实施红线（沿用全局研发规范）
- 阶段二 2.1（`camera_switch`）与阶段三 3.3（force_next/ab_env 兜底）涉及既有业务语义，**先确认再改**，不得顺手重构。
- 所有改动必须按 §4 各步骤的"验证方式"执行真实命令并贴结果，禁止口头交付。
- 保留 `.venv/bin/python` 作为唯一可信 Python 运行器（系统 python3 缺 `obsws_python`）。

---

## 6. 只读约束复核（审计结束）

- 本次审计**仅主动新增** `docs/streaming_pipe_compliance_audit_2026-12-09.md` 一个文件。
- 既有源码/配置/数据文件均未被本次审计**主动**写入、删除、重命名或格式化（pytest/compileall 产生的 `__pycache__` 属解释器缓存，非源码变更）。
- 唯一例外是活跃运行时指针 `bundles/active_bundle.json`：它在审计期间被运行中的服务/测试持续改写（详见 §1.1 披露）。本次审计未对该文件执行写操作；曾尝试恢复基线但被安全策略正确拒绝，未产生任何写入。
- 审计结束时 `git status --porcelain` 中与本次审计相关的新增条目只有：`?? docs/streaming_pipe_compliance_audit_2026-12-09.md`。其余 `M`/`D`/`??` 条目均为审计开始前既已存在的工作树状态。

---

## 附：一句话总结

**当前 liveHub 设计已基本符合《单一调度器 + 独立双管道》目标架构：单一调度器、内部时钟、Web 常开镜像、OBS 三通道、事件/冷场自调度均已落地并有 134 项测试通过为证；剩余差异是 `MEDIA_ENDED`/单缓冲/`camera_switch` 等残留、Web 缺少显式 `MIRRORING` 状态机、启动受合规闸门条件约束、以及 3 处调度旁路——按 §4 四阶段收敛即可完全对齐，其中阶段四 4.1 需 owner 先拍板。**
