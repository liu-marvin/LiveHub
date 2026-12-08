# 06: Frontend — Remove Local Scheduling

**What to build:** In `web/src/pages/ConsoleB.tsx`, **delete entirely**:
- `advancePlayback()`, `pickTransitionClip()`, `pickColdFieldClip()`, `shouldTriggerColdField()`
- `enqueuePending()`, `enqueuePlay()`, `queueRef`, `lastDispatchAtRef`
- Cold field timer `useEffect` (1000ms interval)
- Manual clip dropdown `onChange` → `playClip()` (keep dropdown for preload only)

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] No local scheduling functions remain
- [ ] No cold field timer
- [ ] Clip dropdown only preloads (doesn't auto-play)