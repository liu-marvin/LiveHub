# 05: Status Frame 1s Cadence

**What to build:** Emit `status` WebSocket frame at 1s cadence while streaming:
- Trigger: on streaming state change + periodic timer (1s)
- Payload: `{streaming, mode, current_clip, media_cursor_ms, media_state, bundle_version, phase, rtmp_endpoint_redacted, started_at_ms, restart_count}`
- Use `streamer.snapshot()` for media cursor/state

**Blocked by:** 02-api-start-stop-endpoints

**Status:** ready-for-agent

- [ ] `status` frame every 1s while `streaming=true`
- [ ] Includes `media_cursor_ms` and `media_state` from OBS
- [ ] Includes `bundle_version` and `phase` from SceneController