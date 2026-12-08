# 03: Scheduler Auto-Activate Helper

**What to build:** Add `_ensure_scheduler_active()` in `api.py` (or as a method on `SceneController`):
- If `SceneController.current_machine` is `None` → `enter_initial_bundle()` (plays opening + music, phase → `MAIN_LOOP`)
- If `SceneController.current_machine.phase` is `IDLE` → `enter_initial_bundle()`
- Returns current clip_id from `BundlePlaybackState.context.current_clip_id` (may be `None` if just entered)

**Blocked by:** 01-streamer-pure-pipe-functions

**Status:** ready-for-agent

- [ ] Called from `post_stream_start` before `start_streaming`
- [ ] No-op if already in `MAIN_LOOP` with a current clip
- [ ] Idempotent: safe to call multiple times