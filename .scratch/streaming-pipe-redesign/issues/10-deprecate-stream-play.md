# 10: Deprecate /api/stream/play

**What to build:** In `api.py`:
- `post_stream_play` returns 422 with migration hint: `"use POST /api/stream/start instead"`
- Keep backward compat for 1 release cycle, then remove

**Blocked by:** 02-api-start-stop-endpoints, 09-frontend-start-stop-buttons

**Status:** ready-for-agent

- [ ] Calling `/api/stream/play` returns 422 with clear message
- [ ] Existing tests updated to use `/api/stream/start`