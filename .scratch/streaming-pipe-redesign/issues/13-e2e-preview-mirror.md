# 13: E2E Tests — Preview Mirror

**What to build:** Playwright tests (or extend existing):
- Start streaming → verify preview plays same clip as OBS
- Clip transition → both OBS and preview switch within 100ms
- Stop streaming → preview pauses
- Restart → preview resumes same clip

**Blocked by:** 08-frontend-status-frame-mirror, 12-e2e-streaming-pipe

**Status:** ready-for-agent

- [ ] WYSIWYG verified automatically