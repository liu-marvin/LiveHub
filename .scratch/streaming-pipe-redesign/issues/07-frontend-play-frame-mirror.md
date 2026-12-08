# 07: Frontend — WebSocket Mirror (Play Frame)

**What to build:** In `ConsoleB.tsx` WebSocket handler:
- On `play` frame → call `playClip(data.clip_id, 'mirror')`
- `playClip` loads clip into standby video, switches on `canplay`
- No local clip selection logic

**Blocked by:** 06-frontend-remove-local-scheduling, 04-action-executor-play-frames

**Status:** ready-for-agent

- [ ] Web preview plays exactly the clip from `play` frame
- [ ] No `pickTransitionClip`/`pickColdFieldClip` called
- [ ] Works whether streaming or not