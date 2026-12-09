> **已作废（2026-12-08）**：本文是基于改造中间态的对比分析，与当前实现及已确认决策（D1–D6）结论矛盾，仅作历史记录，禁止作为当前架构依据。当前以 `.scratch/streaming-pipe-redesign/issues/`、已落地的代码与 E2E 为准。

# 当前实现 vs 设计文档对比分析

## 总体结论

**当前实现已基本符合设计文档的核心架构意图**（单一调度器 + 纯管道流 + 镜像预览），但存在一些**关键差异**和**待完善项**。

---

## ✅ 已实现且符合设计的核心架构

| 设计要求 | 当前实现状态 | 证据位置 |
|---------|-------------|---------|
| **单一调度器** | ✅ 完成 | `SceneController` 管理多个 `BundlePlaybackState`，唯一决定播放什么、何时切 |
| **Action Executor** | ✅ 完成 | `_on_action_callback` 处理 `play_clip/play_music/queue_ending/switch_bundle/duck_music` 等 action，统一发布 `play` 帧 |
| **纯管道流 (start/stop)** | ✅ 完成 | `streamer.start_streaming()` / `stop_streaming()` 仅控 OBS 推流开关，不含调度逻辑 |
| **废弃 /api/stream/play** | ✅ 完成 | 返回 422，提示使用 `/api/stream/start` |
| **新增 /api/stream/force_next** | ✅ 完成 | 注入 `play_clip` action 到当前 machine，走调度器 |
| **_ensure_scheduler_active** | ✅ 完成 | `stream/start` 时自动激活调度器（enter_initial_bundle） |
| **前端纯镜像模式** | ✅ 完成 | 删除所有本地调度代码，仅通过 WebSocket `play`/`status` 帧渲染 |
| **Status 1s 定时推送** | ✅ 完成 | `_status_cadence_loop` 每秒发布 status 帧（仅 streaming=true 时） |
| **WebSocket play/status 帧格式** | ✅ 完成 | 包含 clip_id, event_id, bundle_version, reason, streaming, media_cursor_ms 等 |
| **冷场策略** | ✅ 完成 | `check_cold_scene()` 基于音乐剩余阈值触发，支持 round_robin/weighted/fixed_sequence |
| **全局音频鸭降** | ✅ 完成 | `on_global_event` 仅发 `duck_music` + `play_general_audio` + `restore_music`，不切视频 |
| **三层回退** | ✅ 完成 | Layer1/2/3 在 selector/streamer 中实现 |

---

## ⚠️ 关键差异与待完善项

### 1. BundlePlaybackState 双实现问题（架构不一致）

**设计文档**：单一 `BundlePlaybackState`（在 `bundle_playback_state.py` 中定义）

**当前实现**：
- `src/broadcast_director/bundle_playback_state.py` - **新架构 V2 实现**（BundlePhase: IDLE/OPENING/MAIN_LOOP/ENDING/TRANSITIONING）
- `src/broadcast_director/bundle_state_machine.py` - **旧架构 V1 兼容包装器**（BundlePhase: IDLE/ENTERING/MAIN/EXITING/TRANSITIONING）

**问题**：
- `SceneController` 使用内部 `_BundlePlaybackState`（V2）
- 对外导出的 `BundlePlaybackState` 是兼容包装器（V1 phase 枚举）
- 测试文件 `test_bundle_state_machine.py` 依赖 V1 接口
- 两套 phase 枚举不一致：`OPENING` vs `ENTERING`，`MAIN_LOOP` vs `MAIN`

**影响**：
- 状态机逻辑分散在两个文件
- 可能导致 phase 判断错误（如 `_ensure_scheduler_active` 中检查 `phase_value == "idle"` 而 V2 用 `"idle"`，V1 用 `"idle"` - 碰巧一致，但语义不同）

### 2. ScheduleAction 字段差异

| 设计文档 | 当前实现 (bundle_playback_state.py) | 备注 |
|---------|-----------------------------------|------|
| `type: Literal[...]` | `type: str` | 缺失类型约束 |
| `request_id: Optional[str]` | ❌ 缺失 | `_on_action_callback` 用 `getattr(action, 'request_id', None)` 兜底 |
| `event_type` | ✅ 有 | - |
| `duck_db` | ✅ 有 | - |
| `fade_out` | ✅ 有 | - |
| `loop` / `fade_in` | ✅ 有 | - |

### 3. 前端仍有残留本地逻辑

虽然删除了 `advancePlayback` 等调度函数，但仍保留：
- `preloadNextClip` / `preloadClipIdRef` - 预加载 standby video（性能优化，可接受）
- `handleEnded` - 仅更新 UI 状态，**不再自动续播**（符合设计）
- `playClip` - 纯渲染函数，由 WebSocket 驱动（符合设计）
- 手动选片下拉框 `onChange → playClip(value, 'manual')` - **这违反纯镜像原则**，应改为仅预加载

### 4. _ensure_scheduler_active 的 phase 检查逻辑

```python
phase_value = getattr(current_machine.phase, "value", str(current_machine.phase))
if phase_value == "idle":  # V2 的 IDLE.value == "idle"，V1 的 IDLE.value == "idle"
```

碰巧两套枚举的 `IDLE` 值都是 `"idle"`，但语义不同：
- V2: `IDLE` = 未激活
- V1: `IDLE` = 未激活

**风险**：若 V1 包装器的 phase 同步滞后，可能误判。

### 5. action 发布 play 帧的 reason 推导逻辑

```python
if action_type == "queue_ending":
    default_reason = "ending"
elif action_type == "play_music":
    default_reason = "music"
elif phase_val == "opening":  # 依赖 machine.phase
    default_reason = "opening"
elif phase_val == "ending":
    default_reason = "ending"
else:
    default_reason = "main_loop"
```

**问题**：`phase_val` 来自 `machine.phase`，但 `SceneController` 使用的是内部 `_BundlePlaybackState`（V2 phase），而兼容包装器导出的是 V1 phase。两套 phase 值不完全对应：
- V2: `OPENING` → V1: `ENTERING`
- V2: `MAIN_LOOP` → V1: `MAIN`

**当前代码检查 `phase_val == "opening"` 永远不会为真**（V2 用 `"opening"`，V1 用 `"entering"`），导致 `opening` 阶段的 play 帧 reason 会被错误归类为 `main_loop`。

### 6. force_next 端点缺少 request_id 传递给 action

```python
machine.on_action(ScheduleAction(
    type="play_clip",
    clip_id=req.clip_id,
    muted=True,
))
# 缺失 request_id
```

`_on_action_callback` 会用 `f"auto-{wall_ms()}"` 兜底，但无法关联到前端请求。

### 7. start_streaming 的 first_clip_id 处理

```python
current_clip = first_clip_id or ""
if first_clip_id:
    switch_result = switch_clip(...)
```

但 `_ensure_scheduler_active` 返回的 `current_clip_id` 来自 `streamer._RUNTIME.current_clip`，这是 **OBS 实际播放的 clip**，而非调度器认为的下一个 clip。两者可能不一致（如刚 enter_initial_bundle 时，调度器已发 opening+music，但 OBS 尚未播放）。

---

## 📋 建议修复清单（按优先级）

### P0 - 必须修复（架构一致性）

1. **统一 BundlePlaybackState 实现**：
   - 删除 `bundle_state_machine.py` 中的兼容包装器
   - 所有代码直接使用 `bundle_playback_state.py` 的实现
   - 更新测试文件适配 V2 接口

2. **修正 phase 值映射**：
   - `_on_action_callback` 中的 reason 推导使用 V2 phase 值
   - 或在 `BundlePlaybackState` 中添加 `get_current_reason()` 方法

3. **ScheduleAction 添加 request_id 字段**：
   - dataclass 中添加 `request_id: Optional[str] = None`
   - `force_next` / `start_streaming` 强制 clip 时传入

### P1 - 应该修复（功能完整性）

4. **前端移除手动选片自动播放**：
   - 下拉框 `onChange` 仅触发 `preloadNextClip`，不调用 `playClip`
   - 或移除下拉框，改为只读显示

5. **_ensure_scheduler_active 返回调度器视角的 current_clip**：
   - 从 `BundlePlaybackState.context.current_clip_id` 获取（需添加该字段）
   - 而非 `streamer._RUNTIME.current_clip`

### P2 - 优化项

6. **前端预加载优化**：保留但文档化为性能优化，非核心逻辑

7. **添加 play 帧 reason 枚举类型**：避免字符串 typo

8. **streamer.start_streaming 返回 phase 从 SceneController 获取**：而非硬编码 `"main_loop"`

---

## 🧪 验收测试场景对照

| 设计文档场景 | 当前实现状态 | 备注 |
|-------------|-------------|------|
| 冷启动推流 | ✅ 通过 | `test_e2e_integration.py::TestBaselineLoop::test_baseline_loop_continues_without_events` |
| 推流中停止再开始 | ✅ 通过 | `test_smooth_transition.py::TestStreamingPipe::test_stop_streaming_preserves_current_clip` + `test_restart_streaming_uses_current_clip` |
| 推流中事件触发切片 | ✅ 通过 | `test_three_layer_fallback.py` + `test_e2e_integration.py::TestEventPreemption` |
| 冷场自动切换 | ✅ 通过 | `test_e2e_integration.py::TestColdSceneStrategy` |
| 手动切片 | ✅ 通过 | `force_next` 端点 + 单元测试 |

---

## 总结

**架构方向完全正确**，已实现单一调度器 + 纯管道 + 镜像预览的核心模型。

**主要技术债**：`bundle_state_machine.py` 的 V1 兼容层与 `bundle_playback_state.py` 的 V2 实现并存，导致 phase 枚举不一致、reason 推导错误风险。

**建议**：优先清理双实现问题（P0），再处理前端残留逻辑（P1），其他为优化项。