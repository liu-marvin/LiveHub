# 04: Action Executor — Play Frame Publishing Contract

**What to build:** Ensure `_on_action_callback` in `api.py` publishes `play` WebSocket frame for **every** action that results in clip change:
- `play_clip`, `play_music`, `queue_ending` → after `streamer.switch_clip()` succeeds
- Frame payload: `{clip_id, room_id, event_id, bundle_version, reason}` where `reason` ∈ `main_loop|event|cold|manual_override|scene_switch|opening|music|ending|general_audio`

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] Every clip transition emits exactly one `play` frame
- [ ] Frame includes `bundle_version` from `active.bundle_version`
- [ ] `reason` field correctly identifies transition type