# 09: Frontend — Start/Stop Buttons → New API

**What to build:** In `ConsoleB.tsx`:
- "开始推流" button → `POST /api/stream/start` (no clip_id in request)
- "停止推流" button → `POST /api/stream/stop`
- Remove clip selection requirement from start button

**Blocked by:** 02-api-start-stop-endpoints, 07-frontend-play-frame-mirror

**Status:** ready-for-agent

- [ ] Start button works without selecting a clip
- [ ] Stop button stops streaming but preview keeps showing last clip
- [ ] Start again resumes from scheduler's current position