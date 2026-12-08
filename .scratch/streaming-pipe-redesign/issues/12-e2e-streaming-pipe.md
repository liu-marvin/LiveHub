# 12: E2E Tests — Streaming Pipe

**What to build:** Extend `tests/test_smooth_transition.py` and `tests/smoke_test_b.py`:
- Start streaming → verify OBS streaming + SceneController in `MAIN_LOOP`
- Stop streaming → verify OBS stopped, SceneController still in `MAIN_LOOP`
- Restart streaming → verify resumes from current clip
- Scene switch while streaming → verify pipe mirrors

**Blocked by:** 02-api-start-stop-endpoints, 09-frontend-start-stop-buttons

**Status:** ready-for-agent

- [ ] All 5 acceptance scenarios from spec pass
- [ ] Existing 295 tests still pass