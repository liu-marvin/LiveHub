# 内容系统（System A / 内容工厂）运行配置与启动指南

> 适用范围：以**真实后端**运行内容工厂进程（端口 8767）。
> 对应脚本：`scripts/run_content_factory.sh`（前台启动，日志前缀 `[run_content_factory]`）。
> 原则：**无 fallback、无 fake success**。任一真实后端未配置即明确中止，不用占位值骗绿。

---

## 1. 前置条件

| 项 | 要求 | 当前仓库状态 |
|---|---|---|
| Python 环境 | `.venv`（Python 3.13），已装 `requirements/base.txt` + `web.txt` + `worker.txt` + `dev.txt`；GPU 相关包在 GPU 主机侧安装 | 由 `scripts/bootstrap.sh` 创建/复用 |
| 系统工具 | `ffmpeg`、`ffprobe` 在 `PATH` | 本机 `ffmpeg` 在 `/opt/homebrew/bin/ffmpeg` |
| 策略配置 | `config/policy_config.yaml` 中 `env` ∈ {`GRAY`,`LIVE`} 且 `provider_mode=real` | 已满足（`env=GRAY`, `provider_mode=real`） |
| 端口 | A=8767；不启动 B(8766)、console(8765) | 脚本硬约束 |
| 密钥 | 只通过进程环境注入；`.env` 不进仓、不写死在脚本/plist 中 | 模板见 `config/.env.example` |

---

## 2. 启动门禁：5 个必须配置的真实后端变量

`scripts/run_content_factory.sh` 逐一检查下列变量**非空**，缺任一即 `exit 3`：

```text
[run_content_factory] ABORT: real backends unconfigured: ... (no fallback, no fake success).
```

| 变量 | 格式 | 实际用途与校验 | 提供方 |
|---|---|---|---|
| `MING_TTS_GGUF` | 文件路径 | Ming-TTS Q8 GGUF 模型。`RealTTS.synthesize()` 要求 `is_file()`，再由 `LLAMA_BIN`（默认 `vendor/llama/llama-cli`）执行推理 | GPU 主机上的真实模型文件 |
| `FLASHHEAD_MODEL_DIR` | 目录路径 | FlashHead 模型目录。`RealRender.render()` 要求 `is_dir()` | GPU 主机上的真实模型目录 |
| `FLASHHEAD_RUNNER` | 可执行文件路径 | FlashHead 推理入口，调用形式：`RUNNER --model-dir DIR --audio A --out O --text T` | GPU 主机上的推理程序 |
| `EXIFTOOL_BIN` | 可执行文件路径 | MP4 XMP uuid 盒写入/读回（Appendix-E 七元素）。`RealLabelWriter` 要求 `is_file()`；读回由 `RealLabelReader` 完成 | 本机安装的 ExifTool 二进制 |
| `LIVEHUB_BENCH_JSON` | JSON 文件路径 | 720p 实测压测结果。`RealGate.bench()` 读取 `observed` 与 `passed` 字段 | 由 `scripts/bench/` 真实跑出的结果文件 |

> 变量只做非空检查；**路径真实存在**由 provider 在具体调用时校验并抛 `ProviderUnavailable`。填不存在的路径能过启动门禁，但会在真实调用时失败——这不是"配置成功"。

---

## 3. 其余配置：哪些跟内容系统有关、哪些无关

`config/env.schema.json` 描述的是**整个直播系统（A + B + console + 监控）**的真实环境契约；`scripts/verify_real_env.py` 是全系统核验，而 `run_content_factory.sh` 的门禁只检查第 2 节 5 项。两者口径不同，不能把全系统清单当成内容工厂的必填项。

### 3.1 内容系统 A 自身的可选配置

| 变量 | 是否必填 | 本机 / 云端 | 用途与触发条件 |
|---|---|---|---|
| `LLAMA_BIN` | 否 | 本机 | llama.cpp CLI 覆盖；默认 `vendor/llama/llama-cli` |
| `GENERATION_BASE_URL` + `GENERATION_API_KEY`（+ `GENERATION_MODEL`） | 否：仅 `POST /api/generate` 要用真模型时 | **云端**（OpenAI 兼容 `chat/completions`，默认模型 `gpt-4o-mini`） | 不配则 `bind_generation()` 返回 `LocalGeneration()`：确定性离线模板，代码注释明确「绝不宣称自己是模型」 |
| `VIDU_API_KEY` / `VIDU_ENDPOINT` | 否：仅选 vidu profile | **云端**（Vidu 渲染 API，默认 `https://platform.vidu.cn`） | 不配不影响默认的本机 FlashHead 渲染 |
| `KLING_API_KEY` / `KLING_ENDPOINT` | 否：仅选 kling profile | **云端**（Kling 渲染 API，默认 `https://api.klingai.com`） | 同上 |
| `CNTC260_BIN` / `GTKIT_BIN` / `DSH_AI_LABEL_VERIFY_BIN` | 否：真实验证阶段 | 本机 | 真实验标工具，不是模型 |
| `ALERT_WEBHOOK_URL` / `ALERTMANAGER_URL` / `HEALTHCHECKS_URL` | 本地跑可缺；**生产至少一项** | 外发（非模型） | 内容工厂 `job_orchestrator` / `production_scheduler` 会发告警；未配置时写 `unconfigured` 审计行（`delivered=0`），不阻断主流程 |
| `LIVEHUB_ENV` | 不需要手填 | — | 脚本从 `policy_config.yaml` 读取并 export |

### 3.2 不属于内容系统 A（System B 播出导演在用）

| 变量 | 真实使用方 | 说明 |
|---|---|---|
| `OBS_WS_HOST` / `OBS_WS_PORT` / `OBS_WS_PASSWORD` | `broadcast_director/obs_client.py` | B 的 OBS WebSocket v5 场景控制与授权刹车；内容工厂不连 OBS |
| `DOUYIN_RTMP_URL` | `broadcast_director/streamer.py` | B 的推流端点；内容工厂不推流 |
| `DYHUB_WS` / `LIVETAP_WS` / `LIVETAP_TOKEN` | `broadcast_director/dyhub_adapter.py` | B 的弹幕/礼物事件源与备源；内容工厂不消费直播事件 |

> 所以「只生成切片」的内容系统**不需要**配 OBS、RTMP、DyHub/LiveTap。之前把它们列进 A 的清单，是全系统契约与单进程口径混淆，现予更正。

### 3.3 本机 / 云端速查

- **本机推理与工具**：`MING_TTS_GGUF` + `LLAMA_BIN`、`FLASHHEAD_MODEL_DIR` + `FLASHHEAD_RUNNER`、`EXIFTOOL_BIN`、`ffmpeg`/`ffprobe`、三个真实验标 CLI。
- **本机实测结果（非模型）**：`LIVEHUB_BENCH_JSON` 是 720p 压测产出的 JSON，供 gate 读取。
- **云端调用**：`GENERATION_*`（脚本文本生成）、`VIDU_*` / `KLING_*`（第三方渲染）。只有显式配置后才会发起网络模型调用。
- **非模型的外发/播出**：`ALERT_*`（告警 webhook）、`OBS_*` / `DOUYIN_RTMP_URL` / `DYHUB_*` / `LIVETAP_*`（System B）。

---

## 4. 如何注入配置

### 4.1 本地前台运行（推荐先做只读体检）

```bash
cd /Users/marvin/Documents/liveHub

# 1) 只读检查；缺依赖会明确 NO-GO，不启动任何进程
./scripts/check_env.sh

# 2) 从模板创建本地 .env 并填入真实值（不要提交）
cp config/.env.example .env
# 编辑 .env：至少填第 2 节 5 项；第 3.1 节按需补，第 3.2 节是 B 系统、无需为 A 配置

# 3) 让当前 shell 读取 .env，再前台启动
set -a; . ./.env; set +a
./scripts/run_content_factory.sh
```

> `run_content_factory.sh` **不会**自动 `source .env`。若直接执行脚本，5 个变量必须已在进程环境中。

### 4.2 supervisord / launchd

- `deploy/supervisord.conf` 中 `[program:livehub_a]` 的 `command` 已指向新脚本，但**当前文件未注入环境变量**，直接启动会因门禁中止。需在启动 supervisord 的环境中 `export`，或用 supervisor 的 `environment=` 注入（敏感值建议走部署环境注入）。
- `deploy/launchd/livehub.a.plist` 的 `ProgramArguments` 已指向新脚本，文件里同样没有环境变量；不要把这些值写进 plist。

---

## 5. 启动后验证与停止

- `/health`：liveness，进程存活即 200。
- `/ready`：readiness，逐探 `db` / `ffmpeg` / `ffprobe` / `provider_bind` / `schema_version` / `active_bundle`，任一 false 返回 503。
- 启动日志可见 `[run_content_factory] LIVEHUB_ENV=... PROVIDER_MODE=real PORT=8767 (real providers)`。
- 停止：`scripts/stop_a.sh`（SIGTERM 优雅停机）；**禁止 `kill -9`**，会破坏断点续跑事件链。

---

## 6. 当前本机缺口（实测，2026-11-30）

| 检查项 | 结果 |
|---|---|
| `.env` | 不存在（只有全空的 `config/.env.example`） |
| `*.gguf` | 仓库内无模型文件 |
| `*bench*.json` | 仓库内无压测结果文件 |
| `exiftool` | `command -v exiftool` 未找到，需先在主机安装 |
| `ffmpeg` / `ffprobe` | 已安装 |
| `policy_config.yaml` | `GRAY` + `real`，门禁第一关已通过 |

因此直接运行会命中第 2 节的 `ABORT`（退出码 3），这是预期行为。

---

## 7. 已知文档差异

`deploy/runbook.md` 仍描述早期 DRY_RUN / `provider_mode=dry_run` 的运行方式，与当前 real-only 启动脚本不一致。本次仅同步了其中的启动脚本名称为 `run_content_factory.sh`，其余历史描述未改动；运行口径以本文档和 `scripts/*.sh` 实际代码为准。
