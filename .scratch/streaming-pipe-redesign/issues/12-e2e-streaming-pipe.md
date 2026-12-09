# 12: E2E Tests — Streaming Pipe

**What to build:** 已落地于 `tests/integration/test_streaming_pipe_e2e.py`（帧级断言，OBS 打桩，真实 lifespan / SceneController / ActionExecutor / WsHub）:
- Start streaming → verify OBS streaming + SceneController in `MAIN_LOOP`
- Stop streaming → verify OBS stopped, SceneController still in `MAIN_LOOP`
- Restart streaming → verify resumes from current clip
- Event / cold tick / force_next → action → play frame

**Blocked by:** 02-api-start-stop-endpoints, 09-frontend-start-stop-buttons

**Status:** done

- [x] All 5 acceptance scenarios from spec pass (`pytest tests/integration/test_streaming_pipe_e2e.py`: 5 passed)
- [ ] Existing 295 tests still pass — 全量基线仍有 25 failed / 80 errors，均为本轮改造前既有失败
