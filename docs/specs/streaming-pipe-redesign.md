# Spec: Streaming Pipe Redesign — Single Scheduler, Pure Pipe, Mirror Preview

## Problem Statement

The current System B (Broadcast Director, port 8766) has **two independent scheduling systems** that diverge at runtime:

| Path | Scheduler | Media Output | Clip Selection | Continuity |
|------|-----------|--------------|----------------|------------|
| **Event-driven** | SceneController → BundlePlaybackState | OBS + Web preview | Three-layer fallback, keywords, cold scene | ✅ Continuous |
| **Manual `/api/stream/play`** | **Direct `streamer.play()`** (bypasses SceneController) | OBS only | User-provided clip_id or fallback to last `play_event` | ❌ Stops after one clip |
| **Web preview (no streaming)** | **Frontend `advancePlayback()` + `pickTransitionClip()`** | Browser `<video>` | Local random/cold-field logic | ❌ Independent, diverges from OBS |

**Result**: 
- User clicks "开始推流" → plays one clip → stops (SceneController never activated, `phase` stays `IDLE`)
- Web preview plays different clips than OBS when streaming
- Stopping streaming doesn't stop the scheduler; restarting doesn't resume from scheduler state
- The "streaming pipe" is not a pipe — it's a second player with its own scheduling logic

**Architectural violation**: The "start/stop streaming" intent is a **pipe on/off switch**, but the current implementation treats it as **play/stop a specific clip**. The pipe should not decide *what* plays; the single scheduler (SceneController) should.

---

## Solution

**Single Scheduler + Pure Streaming Pipe + Mirror Preview**

1. **SceneController** is the **only scheduler** — decides *what* plays, *when* to switch, *why* (events, cold scene, keywords, natural end)
2. **Action Executor** (`_on_action_callback`) translates `ScheduleAction` → `streamer.switch_clip()` / `play_music_clip()` / `duck_music()` — **zero scheduling logic**
3. **Streaming Pipe** (`POST /api/stream/start`, `POST /api/stream/stop`) — **only** controls OBS `StartStreaming`/`StopStreaming` and scene visibility; **never selects clips**
4. **Web Preview** — pure WebSocket mirror: receives `play`/`status` frames → renders; **zero local scheduling**

**When streaming starts**: Ensure SceneController is in `MAIN_LOOP` (activate initial bundle if needed), then open pipe.  
**When streaming stops**: Close pipe; SceneController keeps running in `MAIN_LOOP`.  
**When streaming restarts**: Open pipe; SceneController continues from current `current_clip_id` position.

---

## User Stories

### Core: Streaming Pipe
1. As an **operator**, I want to click "开始推流" once, so that OBS starts streaming whatever the scheduler is currently playing (or activates the first bundle if none active), and continues indefinitely through the scheduler's logic.
2. As an **operator**, I want to click "停止推流" to close the output pipe, so that OBS stops streaming but the scheduler keeps running in `MAIN_LOOP` — no clip interruption, no state reset.
3. As an **operator**, I want to click "开始推流" again after stopping, so that OBS resumes streaming from the scheduler's current clip/position — no manual clip selection, no "pick a clip to start" dialog.

### Core: Single Scheduler Authority
4. As a **developer**, I want all clip transitions (event-driven, cold scene, natural end, scene switch, bundle rollback) to flow through `SceneController → ScheduleAction → Action Executor`, so there is exactly one place that decides "what plays next".
5. As a **developer**, I want `streamer.play()` (the old manual entry) removed or repurposed as `force_next_clip` action, so no code path bypasses SceneController.
6. As an **operator**, I want manual clip override (if needed) to be an explicit `POST /api/stream/force_next {clip_id, reason}` that injects a `play_clip` action into the scheduler, not a direct `streamer` call.

### Core: Mirror Preview (WYSIWYG)
7. As an **operator**, I want the Web preview to show exactly what OBS is outputting — same clip, same position, same transition timing — so "what I see is what goes live".
8. As a **developer**, I want the preview to have **zero local scheduling code** (`advancePlayback`, `pickTransitionClip`, `coldFieldTimer`, `queueRef` all removed), so divergence is impossible.
9. As a **developer**, I want the preview to receive `play` frames on every clip switch and `status` frames (1s cadence) with `streaming`, `current_clip`, `media_cursor_ms`, `media_state`, `bundle_version`, `phase` — so it can mirror faithfully.

### Core: State Continuity
10. As an **operator**, I want "紧急制动 → SAFE" to stop streaming and show SAFE screen, and "从 SAFE 恢复" to resume streaming from the scheduler's current state — not restart the bundle.
11. As an **operator**, I want scene switch (`POST /api/scene/switch`) to work identically whether streaming or not — the scheduler handles bundle transition; the pipe just mirrors.
12. As a **developer**, I want `BundlePlaybackState.phase` to be the source of truth for "where we are in the bundle lifecycle" — pipe start/stop never mutates it.

---

## Implementation Decisions

### 1. Module Boundaries (Enforced by Architecture Guards G1–G7)

| Module | Responsibility | Forbidden |
|--------|----------------|-----------|
| `SceneController` + `BundlePlaybackState` | **All scheduling decisions**: event handling, cold scene, keywords, natural end, bundle transition | Calling `streamer.*` directly; mutating OBS; knowing RTMP |
| `_on_action_callback` (Action Executor) | Translating `ScheduleAction` → `streamer` calls; publishing `play` frames | Any `if/else` on clip content, timing, or priority |
| `Streaming Pipe` (`post_stream_start`, `post_stream_stop`) | `StartStreaming`/`StopStreaming`, scene visibility, `status` frame publish | Calling `switch_clip`/`play_music_clip`; reading bundle manifest |
| `WebSocket Hub` | Broadcasting `play`/`status`/`alert` frames | Business logic |
| `ConsoleB.tsx` (Preview) | Rendering `play`/`status` frames; preloading standby | Any `pick*`, `enqueue*`, `advance*`, `coldField*` logic |

### 2. API Contract Changes

#### 2.1 New: `POST /api/stream/start`
```json
// Request
{
  "request_id": "optional",      // idempotency key
  "clip_id": "optional",         // force first clip (injects play_clip action)
  "room_id": "optional"          // DyHub room for callback registration
}

// Response (envelope)
{
  "code": 0,
  "data": {
    "accepted": true,
    "streaming": true,
    "current_clip": "v-scene-A-main-003",
    "bundle_version": "v-scene-A-20240101",
    "phase": "main_loop",
    "rtmp_endpoint_redacted": "rtmp://.../ <redacted>"
  },
  "trace_id": "..."
}
```
**Logic**:
1. If `SceneController` has no current bundle → `enter_initial_bundle()` (plays opening + music, phase → `MAIN_LOOP`)
2. Get current clip from `BundlePlaybackState.context.current_clip_id` (may be `None` if just opened)
3. Configure OBS sources, set scene to `AI_LIVE`
4. `StartStreaming` → wait for `outputActive=true`
5. If `current_clip` exists → `switch_clip(current_clip)` to load it into OBS
6. Publish `status {streaming: true, current_clip, bundle_version, phase, media_cursor_ms: 0}`

#### 2.2 New: `POST /api/stream/stop`
```json
// Request
{ "request_id": "optional" }

// Response
{
  "code": 0,
  "data": { "streaming": false, "stopped": true },
  "trace_id": "..."
}
```
**Logic**:
1. `StopStreaming` → wait for `outputActive=false`
2. Publish `status {streaming: false}`
3. **Do not** call `streamer.stop()` (which clears `current_clip`, `manual_stop=true`)
4. SceneController continues in `MAIN_LOOP`

#### 2.3 Deprecated: `POST /api/stream/play`
- **Keep for backward compatibility** with 422 if called with `clip_id` (legacy clients)
- Internal behavior: redirect to `start` + optional `force_next_clip` action
- **New clients must use `start`**

#### 2.4 New: `POST /api/stream/force_next` (Optional, P2)
```json
// Request
{ "clip_id": "v-scene-A-main-007", "reason": "manual_override", "request_id": "..." }

// Response
{ "code": 0, "data": { "accepted": true, "action": "play_clip", "clip_id": "..." } }
```
**Logic**: Inject `ScheduleAction(type="play_clip", clip_id=..., request_id=...)` into current machine's action queue via `_on_action_callback`.

#### 2.5 WebSocket Frame Contracts (Strict)

**`play` frame** — emitted on **every** clip transition (including opening, music, main, ending, general_audio):
```json
{
  "kind": "play",
  "data": {
    "clip_id": "v-scene-A-main-003",
    "event_id": "evt-123",
    "bundle_version": "v-scene-A-20240101",
    "reason": "main_loop|event|cold|manual_override|scene_switch|opening|music|ending|general_audio",
    "ts": 1704067200000
  },
  "ts": 1704067200000
}
```

**`status` frame** — emitted on streaming state change + **1s cadence** while streaming:
```json
{
  "kind": "status",
  "data": {
    "streaming": true,
    "mode": "live",
    "current_clip": "v-scene-A-main-003",
    "media_cursor_ms": 1500,
    "media_state": "PLAYING",
    "bundle_version": "v-scene-A-20240101",
    "phase": "main_loop",
    "rtmp_endpoint_redacted": "rtmp://.../ <redacted>",
    "started_at_ms": 1704067200000,
    "restart_count": 0
  },
  "ts": 1704067200000
}
```

**`alert` frame** — errors, throttling, degraded:
```json
{
  "kind": "alert",
  "data": {
    "kind": "switch_throttled|ai_label_missing|obs_disconnected|...",
    "message": "...",
    "ts": 1704067200000
  }
}
```

### 3. SceneController / BundlePlaybackState — No Changes to State Machine

The existing state machine in `bundle_playback_state.py` is correct:
- `IDLE → OPENING (play opening + play music) → MAIN_LOOP → ENDING (play ending) → TRANSITIONING → next bundle OPENING`
- `on_main_clip_ended()` → random/sequential next main clip
- `check_cold_scene_trigger()` → music remaining ≤ threshold → `on_cold_scene_trigger()` → `switch_bundle`
- `on_user_event()` → keyword match → `request_switch` → `switch_bundle`
- `on_global_event()` → `duck_music` + `play_general_audio` + `restore_music` (no video switch)

**Only requirement**: Ensure `_on_action_callback` publishes `play` frame for **every** `play_clip`/`play_music`/`queue_ending` action (already implemented in recent fixes).

### 4. Action Executor (`_on_action_callback`) — Publishing Contract

Every action that results in a clip change **must** publish `play` frame:

```python
# play_clip, play_music, queue_ending → after streamer.switch_clip() succeeds:
hub.publish("play", {
    "clip_id": action.clip_id,
    "room_id": "default",
    "event_id": action.request_id or f"auto-{wall_ms()}",
    "bundle_version": current_bundle_version,
    "reason": action.type,  # or more specific: "main_loop", "event", "cold", etc.
})
```

### 5. Streaming Pipe Implementation (`streamer.py`)

Add two new functions (no scheduling logic):

```python
def start_streaming(
    first_clip_id: Optional[str],
    bundles_dir: Path,
    active: dict,
    request_id: str,
) -> dict:
    """
    Pure pipe: configure OBS + StartStreaming + load first clip.
    Does NOT decide what to play next.
    """
    # 1. Configure OBS sources, set scene AI_LIVE
    # 2. StartStreaming → wait outputActive=true
    # 3. If first_clip_id: switch_clip(first_clip_id) [muted per manifest]
    # 4. Return {accepted, streaming: true, current_clip, ...}

def stop_streaming(request_id: str) -> dict:
    """
    Pure pipe: StopStreaming.
    Does NOT clear scheduler state.
    """
    # 1. StopStreaming → wait outputActive=false
    # 2. Return {streaming: false, stopped: true}
```

**Removed from `streamer.play()`**: RTMP config, scene switch, streaming start logic — moved to `start_streaming`.  
**`streamer.play()`**: Deprecated / repurposed as internal helper for `start_streaming` first clip load.

### 6. Frontend (ConsoleB.tsx) — Pure Mirror

**Delete entirely**:
- `advancePlayback()`, `pickTransitionClip()`, `pickColdFieldClip()`, `shouldTriggerColdField()`
- `enqueuePending()`, `enqueuePlay()`, `queueRef`, `lastDispatchAtRef`
- Cold field timer `useEffect` (1000ms interval)
- Manual clip dropdown `onChange` → `playClip()` (replace with preload-only)

**Keep / Add**:
- `playClip(clipId, reason)` — loads clip into standby video, switches on `canplay`
- WebSocket handler for `play` frame → `playClip(data.clip_id, 'mirror')`
- WebSocket handler for `status` frame:
  - `streaming === true` + `current_clip !== currentClipIdRef.current` → `playClip(data.current_clip, 'sync')`
  - `streaming === false` → pause active video, show "推流未开始" overlay
- `preloadNextClip(clipId)` — loads into standby video (performance only)
- UI: "开始推流" → `POST /api/stream/start`; "停止推流" → `POST /api/stream/stop`

**Preview media endpoint**: Unchanged (`/api/preview/{clip_id}` with Range 206/416, zero upstream calls per D-B6).

### 7. Seams for Testing (Highest Possible)

| Seam | Test Approach |
|------|---------------|
| **SceneController → ScheduleAction** | Unit test: `on_user_event` with keyword match → emits `switch_bundle` action; `on_main_clip_ended` → emits `play_clip` with correct `clip_id` from `main_clip_ids` |
| **Action Executor → streamer** | Mock `streamer.switch_clip`/`play_music_clip`; verify called with correct args for each `ScheduleAction.type`; verify `hub.publish("play", ...)` called with correct payload |
| **Streaming Pipe** | Integration: `start_streaming` with active bundle in `MAIN_LOOP` → OBS `StartStreaming` called, `switch_clip` called with current clip; `stop_streaming` → OBS `StopStreaming` called, no `switch_clip` |
| **WebSocket Frames** | Contract test: every clip transition in SceneController produces `play` frame with required fields; `status` frame 1s cadence includes `streaming`, `current_clip`, `media_cursor_ms`, `bundle_version`, `phase` |
| **Preview Mirror** | E2E (Playwright): start streaming → verify preview plays same clip as OBS (compare `current_clip`); clip transition → both switch within 100ms; stop streaming → preview pauses; restart → preview resumes same clip |

**Existing test infrastructure to reuse**:
- `tests/test_bundle_state_machine.py` — extend for action emission verification
- `tests/test_smooth_transition.py` — extend for pipe start/stop
- `tests/unit/test_ws_play_log.py` — extend for frame contract
- `tests/smoke_test_b.py` — add streaming pipe smoke tests

---

## Testing Decisions

1. **Test external behavior only** — no mocking internal state transitions; verify emitted frames, OBS calls, scheduler state
2. **Highest seam**: SceneController action emission → Action Executor mock → WebSocket frame capture
3. **Property-based**: For any clip transition, `play` frame emitted exactly once with matching `clip_id` and `bundle_version`
4. **Regression**: Existing 295 passed / 103 skipped must stay green; D1/D2/D3 regression tests remain
5. **REAL_VERIFY**: RV-01~20 true-machine tests remain OPEN (not in CI); this spec adds streaming pipe verification to manual runbook

---

## Out of Scope

- **DyHub integration** — unchanged (separate process, port 8757)
- **Content Factory (System A)** — unchanged (port 8767)
- **Compliance gate / SAFE state** — unchanged (emergency_stop/recover still work; pipe start/stop respects SAFE)
- **Bundle import/rollback** — unchanged
- **Scene configuration (cold scene strategy, keywords)** — unchanged
- **General Audio / ducking** — unchanged (handled by SceneController `on_global_event`)
- **AI label / XMP / audit** — unchanged
- **Dry-run removal** — already done (per 00 §1.7)

---

## Further Notes

### Migration Path (Backward Compatible)
1. **Phase 1**: Add `start_streaming`/`stop_streaming` in `streamer.py`; add `post_stream_start`/`post_stream_stop` in `api.py`; keep `post_stream_play` working
2. **Phase 2**: Wire `_ensure_scheduler_active` in `post_stream_start`; verify SceneController enters `MAIN_LOOP` before pipe opens
3. **Phase 3**: Frontend — delete all local scheduling, wire `start`/`stop` buttons, implement `play`/`status` mirror
4. **Phase 4**: Deprecate `post_stream_play` (return 422 with migration hint); add `force_next` if needed

### Risk Mitigation
| Risk | Mitigation |
|------|------------|
| SceneController not in `MAIN_LOOP` when pipe starts | `_ensure_scheduler_active` calls `enter_initial_bundle()` synchronously before `start_streaming` |
| Clip already playing in OBS when pipe starts | `start_streaming` loads `current_clip_id` into OBS via `switch_clip`; dual-buffer ensures seamless |
| Preview position drift | `status` frame 1s cadence with `media_cursor_ms`; preview `syncObsPosition` corrects on each frame |
| `streamer.play()` callers (tests, legacy) | Keep `streamer.play()` as private helper `_play_first_clip()` called by `start_streaming`; mark deprecated |

### Architecture Guard Compliance
- **G1**: No new `subprocess`/`network` in `shared_core` — pipe uses existing `streamer` OBS client
- **G2**: No `torch`/`generative` in `broadcast_director` — unchanged
- **G3**: Import DAG — new functions only in `streamer` and `api`; no cycles
- **G4**: T-13 label last write — pipe doesn't touch media files
- **G5**: Identity columns NOT NULL — no schema change
- **G6**: `ai_label_required=false` rejected — unchanged
- **G7**: ASCII directories — no new directories

---

**Status**: Ready for implementation. Next step: break into 4 PRs per migration path above.