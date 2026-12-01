# Third-Party Notices — System A Content Factory (V2.0 DRY-RUN)

> **Scope / status banner (mandatory, read first)**
> - This round is **LOCAL DRY-RUN ONLY**. No LIVE launch, no real platform, no GPU/TTS/ExifTool.
> - **"本轮开发验收通过 ≠ LIVE 上线放行"** (passing the development gate is NOT a release approval).
> - **Go-condition #0 compliance sign-off is NOT done; current state remains No-Go.** R-1
>   (platform-rule conflict) is **「已知并接受」(known-and-accepted), NOT 「已解决」(resolved)**.
> - The DRY-RUN `<clip>.aigc.json` sidecar is **drill evidence only**; it does **NOT** claim
>   conformance with **GB 45438-2025** as a compliance deliverable.
> - Licenses below are **recorded as notes ONLY and are NOT a CI gate** (D-20 / T-11).

## 1. Python runtime dependencies (PyPI, `==` pinned)

`requirements/*.txt` is the single source of truth. `dev.txt` chains `-r base/web/worker`.
`gpu.txt` is a **placeholder only** — never installed this round (no GPU/torch on the host).

| Package | Pinned version | License (note only) | Layer | Purpose this round |
|---|---|---|---|---|
| pydantic | 2.14.4 | MIT | base | contract schema / `BaseSettings` |
| pydantic-settings | 2.16.3 | MIT | base | server-side env injection (no keys in DB) |
| fastapi | 0.165.0 | MIT | web | A process `/api/*`, `/health`, `/ready` (8767) |
| uvicorn | 0.54.0 | BSD-3-Clause | web | ASGI server for A |
| websocket-client | 1.9.2 | Apache-2.0 | web | **installed but NOT activated** (System B / console) |
| requests | 2.34.0 | Apache-2.0 | web | **installed but NOT activated** (System B / console) |
| APScheduler | 3.11.3 | MIT | worker | `CronTrigger` auto-production (S10) |
| pytest | 9.2.0 | MIT | dev | unit/contract/integration/guard tests |
| httpx | 0.29.0 | BSD-3-Clause | dev | `TestClient` / `/ready` probe (D-19) |
| ruff | 0.17.6 | MIT | dev | lint gate (E/F/I/B) |

> `obsws-python` is intentionally **NOT** installed: it only serves the B-side OBS client,
> which is not implemented in this MVP (would bind a pure A-side DRY-RUN env to OBS and
> amplify T-4/T-14). `mypy` / `pip-licenses` are optional tooling, not a CI gate this round.

- License values are best-effort notes for attribution; regenerate a draft with
  `pip-licenses --format=markdown` if a strict SBOM is later required. **Not enforced in CI.**
- Authoritative supply-chain evidence for this round = **package name + pinned version +
  PyPI source + local `pip freeze` snapshot**. No external URL is fetched by CI.

## 2. System binaries (NOT pip, NOT vendored)

| Tool | Version | Source | Note |
|---|---|---|---|
| ffmpeg | 9.0.2 | Homebrew | only real media anchor (D-7); loudnorm / libx264 / libvpx-vp9 |
| ffprobe | 9.0.2 | Homebrew | read-back / QC of generated media |

- ffmpeg/ffprobe license depends on the Homebrew build flags (LGPL/GPL); **recorded as a note
  only**, no redistributed binary, no CI gate.
- **exiftool is ABSENT** → real XMP `uuid` box / `gtkit/aigc` audio track / real verification
  CLI are NOT exercised; they are DRY-RUN provider stubs → `【待真机验证】` (see `tests/REAL_VERIFY.md`).

## 3. vendor/ — no snapshot needed this round (T-14)

T-14 targets small/stalled real-side ready-mades (cntc260 / ExifTool XMP / gtkit / FlashHead /
Ming-TTS / verification CLI). This round the **real provider is not enabled** — all six Ports
are `ProviderUnavailable`, none of those packages are installed, so there is **no snapshot
subject**. Everything installed is a mainstream, actively-maintained PyPI package pinned with
`==`. Risk is covered by version pin + `pip freeze` + `pip-licenses` notes.

**Trigger condition:** when a real provider is enabled or a T-14 item is introduced, snapshot
that item into `vendor/` with a locked commit/version + recorded hash, and append it here.
`vendor/` currently holds only an empty placeholder.

## 4. Dead-link policy (T-11)

If a GitHub/project homepage link referenced in notices/docs becomes invalid or the org moves:
**not a gate, does not block CI, CI never fetches external URLs** (avoids false failures from
network jitter). Keep **package name + pinned version + PyPI source + local `pip freeze`
snapshot** as authoritative; annotate the dead link
`【链接失效·以版本快照为准】 + last-accessed-date`. An org move that keeps package name/version
unchanged requires no action. A dead link never downgrades a verified version snapshot.
