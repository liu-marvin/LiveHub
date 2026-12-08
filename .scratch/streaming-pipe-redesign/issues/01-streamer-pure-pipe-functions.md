# 01: Streamer Pure Pipe Functions

**What to build:** Add `start_streaming()` and `stop_streaming()` in `src/broadcast_director/streamer.py` — pure pipe operations that:
- `start_streaming(first_clip_id?, bundles_dir, active, request_id)`: Configure OBS sources, set scene `AI_LIVE`, `StartStreaming` → wait `outputActive=true`, load `first_clip_id` via `switch_clip()` if provided. Returns `{accepted, streaming: true, current_clip, bundle_version, phase, rtmp_endpoint_redacted}`.
- `stop_streaming(request_id)`: `StopStreaming` → wait `outputActive=false`. Returns `{streaming: false, stopped: true}`. **Does not clear** `_RUNTIME.current_clip` or set `manual_stop=true`.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] `start_streaming` with no active bundle returns error (bundle must be activated first)
- [ ] `start_streaming` with `first_clip_id` loads clip into OBS and starts streaming
- [ ] `stop_streaming` stops OBS streaming but leaves `_RUNTIME.current_clip` intact
- [ ] Existing `streamer.play()` / `streamer.stop()` unchanged (backward compat)