# 13: E2E Tests — Preview Mirror

**What to build:** 帧级镜像验证已并入 `tests/integration/test_streaming_pipe_e2e.py`；按计划降级为 WebSocket 帧断言，不新增 Playwright（web 无该依赖）。

- start → `play` 帧给出 opening/music/main，前端按帧镜像
- 事件 / 冷 tick / force_next → 每个 action 恰好一帧 `play`，OBS 与预览消费同一帧
- stop → `status` 帧 `streaming=false`，预览暂停
- restart → `status` 帧 `streaming=true` 且 `current_clip` 保持，预览续播同一 clip

**Blocked by:** 08-frontend-status-frame-mirror, 12-e2e-streaming-pipe

**Status:** done（帧级替代）

- [x] `tests/integration/test_streaming_pipe_e2e.py`：5 个场景 5 passed
- [x] 后端 `play`/`status` 帧契约已覆盖（含 `event_id` / `clip_id` / 单帧计数）
- [ ] 浏览器级 WYSIWYG 自动验证：未做（按计划降级为帧级断言）