# 08: Frontend — WebSocket Mirror (Status Frame)

**What to build:** In `ConsoleB.tsx` WebSocket handler:
- On `status` frame:
  - `streaming === true` + `current_clip !== currentClipIdRef.current` → `playClip(data.current_clip, 'sync')`
  - `streaming === false` → pause active video, show "推流未开始" overlay
  - `media_cursor_ms` → `syncObsPosition()` for position correction

**Blocked by:** 05-status-frame-cadence, 07-frontend-play-frame-mirror

**Status:** ready-for-agent

- [ ] Preview syncs clip when streaming starts/resumes
- [ ] Preview pauses when streaming stops
- [ ] Position drift corrected via `media_cursor_ms`