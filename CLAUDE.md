# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**liveHub** — Digital human livestreaming system with two core subsystems:
- **System A (Content Factory)**: Port 8767 — AI content generation, bundle import, material processing
- **System B (Broadcast Director)**: Port 8766 — Clip scheduling, OBS scene control, real-time playout
- **Console Shell**: Port 8765 — Operations face, Web UI iframe for DyHub, read-only probes

Architecture docs: the historical `docs/architecture_v2/` tree is no longer present in this worktree. Key decision: **V2 = functional-first, compliance as fallback**. FS pointer (`active_bundle.json`) is the sole authority; DB is a projection.

## Development Commands

### Environment Setup
```bash
# Bootstrap venv + install deps + verify ffmpeg + check real backend config
./scripts/bootstrap.sh

# Or manually:
python3 -m venv .venv
.venv/bin/pip install -r requirements/base.txt -r requirements/web.txt -r requirements/worker.txt -r requirements/dev.txt
```

### Run Services (all require GRAY/LIVE + provider_mode=real in config/policy_config.yaml)
```bash
# Console shell (port 8765) + DyHub (8757)
./scripts/run_console.sh

# System B - Broadcast Director (port 8766)
./scripts/run_b.sh

# System A - Content Factory (port 8767)
./scripts/run_content_factory.sh
```

### Testing
```bash
# All tests (689 passed / 103 skipped)
PYTHONPATH=src .venv/bin/python -m pytest -q

# Specific test file
PYTHONPATH=src .venv/bin/python -m pytest tests/test_bundle_state_machine.py -v

# Architecture guards (7 static guards + anti-false-green self-test)
PYTHONPATH=src .venv/bin/python scripts/guard_all.py

# Lint
.venv/bin/ruff check src tests scripts

# Type check
.venv/bin/mypy src
```

### Database & Migrations
```bash
# Run migrations (idempotent)
./scripts/migrate.sh

# Policy config validation
.venv/bin/python -c "import json; print(json.load(open('config/policy_config.yaml')))"
```

## High-Level Architecture

### Three-Library Separation (no shared DB files)
| Library | DB Path | Responsibility |
|---------|---------|----------------|
| **A** (Content Factory) | `data/content_factory_a.db` | Bundle import, generation, job orchestration |
| **B** (Broadcast Director) | `data/broadcast_director_b.db` | Scheduling, state machine, OBS control, audit |
| **M** (Monitor) | `data/monitor_m.db` | Alerts, idempotency, audit projection |

Shared tables (`audit_event`, `event_idem`, `bundle_version`, `schema_version`, `clip_hash_archive`) exist in **ALL** three libraries (`@LIB ALL` in migrations).

### Key Source Modules

**System A (`src/content_factory/`)**
- `api.py` — FastAPI endpoints (`/api/generate`, `/api/import`, `/api/status`)
- `bundle_builder.py` — Bundle manifest construction, version naming (`v-{scene}-{code}-{timestamp}`)
- `generation_provider.py` — Real vendor backends (Vidu, Kling, etc.)
- `job_orchestrator.py` — Eight-stage pipeline with bench gate
- `bundle_importer.py` — Material import → manifest + XMP labeling

**System B (`src/broadcast_director/`)**
- `api.py` — FastAPI endpoints (`/api/stream/*`, `/api/scene/*`, `/api/event`, `/api/dyhub/callback`, `/api/status`, `/ws`)
- `bundle_playback_state.py` — V2 bundle state machine: `BundlePhase` (`IDLE → OPENING → MAIN_LOOP → ENDING → TRANSITIONING → IDLE`), `ScheduleAction`
- `bundle_state_machine.py` — `SceneController` (single scheduler coordinating bundle switches & cold-scene ticks)
- `playout_executor.py` — Execution layer: `PlayoutExecutor`, `PlayoutClock`, `ObsPipeWorker`, `PlayoutSnapshot`, WS mirror fan-out & OBS pipe gate
- `media_probe.py` — Media duration probing (`duration_ms`) for internal playout clock
- `streamer.py` — Pipe B OBS execution adapter: dual muted video slots (`MEDIA_SOURCE_A/B`) + independent audio sources (`BGM_AUDIO_SOURCE` / `GENERAL_AUDIO_SOURCE`), `start_streaming`/`stop_streaming`, `apply_transition`, `sync_from_snapshot`
- `selector.py` — Clip selection from current bundle only (isolation enforced)
- `obs_client.py` — OBS WebSocket v5 control (dual muted video slots + independent BGM/general audio sources)
- `compliance_gate.py` — Emergency brake: SAFE terminal state, 200ms watchdog
- `bundle_importer.py` — Bundle activation (writes `active_bundle.json`)

**Console (`src/console/`)**
- `shell.py` — Single-process uvicorn, `/health` (liveness), `/ready` (read-only B/M DB probe)
- `preview.py` — Media preview with Range 206/416 support, zero upstream calls

**Shared Core (`src/shared_core/`)**
- `content_contract.py` — ContentContract v2 (11 hard rejection rules)
- `policy_config.py` — Server-written `env`/`provider_mode` (clients forbidden)
- `dispatch_index.py` — Five indexes for O(1) scheduling

### Configuration
- `config/policy_config.yaml` — **JSON subset of YAML 1.2**, read with `json.load()`. Contains `env` (GRAY/LIVE), `provider_mode` (always `real`), DB paths, service URLs.
- `config/.env` — Real backend secrets (never committed). Required: `MING_TTS_GGUF`, `FLASHHEAD_MODEL_DIR`, `FLASHHEAD_RUNNER`, `EXIFTOOL_BIN`, `LIVEHUB_BENCH_JSON`, `OBS_WS_HOST/PORT/PASSWORD`.
- `bundles/active_bundle.json` — **FS pointer is sole authority** for active bundle. DB is projection (`projection_dirty=1` on failure).

## Critical Invariants (Guard-Rails)

1. **No dry-run / no fake success** — Real providers required; missing config = hard fail
2. **Single process per service** (`--workers 1`) — State machines are in-process singletons
3. **Server-written config only** — `env`/`provider_mode` come from `policy_config.yaml`, never client input
4. **Bundle scheduling isolation** — Selector only picks from current bundle's indexes
5. **Three-layer fallback** — Layer 1 (interruptible + general), Layer 2 (audio only), Layer 3 (natural end + general)
6. **Audio rules** — Video clips muted; music/general_audio audible; music ducks to -12dB on general_audio
6. **SAFE terminal state** — Emergency brake never recovers automatically; human intervention required
7. **OBS dual-buffer** — 120ms audio crossfade + 450ms video dissolve (when A/B sources configured)

## Testing Patterns

- **Smoke tests** (`tests/smoke_*.py`) — Real dependency checks, explicit SKIP when backends missing
- **Unit tests** — Fast, zero-media, mock external deps
- **Integration tests** — Full pipeline with real ffmpeg
- **Architecture guards** (`tests/guard/ast_guards.py`) — 7 static AST checks + violation samples
- **REAL_VERIFY** — GPU/ExifTool/CLI required, always OPEN (not in CI)

## Common Development Tasks

### Add a new API endpoint (System B)
1. Define request/response models in `api.py` with `extra="forbid"`
2. Use `envelope_ok`/`envelope_err` for unified responses
3. Validate `env`/`provider_mode` via `assert_client_safe(request)`
4. Write audit via `write_audit(...)`
5. Add test in `tests/unit/` or `tests/integration/`

### Modify bundle manifest schema
1. Update `shared_core/content_contract.py` (ContentContract v2)
2. Update `content_factory/bundle_builder.py` for generation
3. Update `broadcast_director/bundle_importer.py` for import
4. Run `test_manifest_fields.py` to verify

### Debug OBS connection issues
- Check `OBS_WS_HOST/PORT/PASSWORD` in `.env`
- Verify OBS WebSocket v5 enabled in OBS Settings
- Check `obs_client.py` for `ObsUnavailable` handling

### Run single test with verbose output
```bash
PYTHONPATH=src .venv/bin/python -m pytest tests/test_bundle_state_machine.py::test_on_enter_bundle -v -s
```

## Key Files to Reference

| Purpose | File |
|---------|------|
| Streaming-pipe design issues | `.scratch/streaming-pipe-redesign/issues/` |
| Streaming-pipe spec | `docs/specs/streaming-pipe-redesign.md` (已按当前实现重建) |
| Migration SQL | `migrations/001_init.sql` |
| Active bundle pointer | `bundles/active_bundle.json` |
| Policy config | `config/policy_config.yaml` |

## Notes

- Python 3.13 required (see `pyproject.toml`)
- Frontend: React 18 + TypeScript 5.7 + Vite 6 (`web/` directory)
- DyHub: Node.js/TypeScript v0.3.1 (`vendor/dyhub/`)
- No generative models in V2 scope — functional implementation first
- All timestamps in milliseconds since epoch (wall clock)