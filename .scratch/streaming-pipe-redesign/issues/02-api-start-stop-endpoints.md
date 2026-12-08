# 02: API Endpoints — Start/Stop Streaming

**What to build:** Add two new endpoints in `src/broadcast_director/api.py`:
- `POST /api/stream/start` — request: `{request_id?, clip_id?, room_id?}`; response envelope with `streaming: true, current_clip, bundle_version, phase`
- `POST /api/stream/stop` — request: `{request_id?}`; response envelope with `streaming: false`

Logic in `post_stream_start`:
1. Ensure SceneController is in `MAIN_LOOP` (call `_ensure_scheduler_active()`)
2. Get `current_clip_id` from `BundlePlaybackState.context.current_clip_id`
3. Call `streamer.start_streaming(current_clip_id, ...)`
4. Publish `status {streaming: true, ...}` frame

Logic in `post_stream_stop`:
1. Call `streamer.stop_streaming()`
2. Publish `status {streaming: false}` frame
3. **Do not** call `streamer.stop()` or clear scheduler state

**Blocked by:** 01-streamer-pure-pipe-functions

**Status:** ready-for-agent

- [ ] `POST /api/stream/start` activates SceneController if no bundle active
- [ ] `POST /api/stream/start` loads current clip and starts OBS streaming
- [ ] `POST /api/stream/stop` stops OBS but SceneController stays in `MAIN_LOOP`
- [ ] `POST /api/stream/start` again after stop resumes from current clip
- [ ] WebSocket `status` frames emitted on both start/stop