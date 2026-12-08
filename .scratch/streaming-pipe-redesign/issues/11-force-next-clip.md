# 11: Force Next Clip Endpoint (Optional P2)

**What to build:** `POST /api/stream/force_next {clip_id, reason, request_id}`:
- Injects `ScheduleAction(type="play_clip", clip_id, request_id)` via `_on_action_callback`
- Returns `{accepted: true, action: "play_clip", clip_id}`

**Blocked by:** 02-api-start-stop-endpoints

**Status:** ready-for-agent

- [ ] Manual override works by injecting into scheduler
- [ ] Does not bypass SceneController