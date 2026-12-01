# Runbook — System A Content Factory (V2.0) · LOCAL DRY-RUN

> 运维手册 / Operations Runbook. Owner: 部署运维工程师「陆上线」(devops-engineer).
> 对应 `config/policy_config.yaml`（YAML 1.2 的 JSON 子集，D-12，用 `json.load()` 读）为参数单一真值。

## 0. 红线声明（MUST READ / 不得混淆）

- **本轮只做本地 DRY-RUN**：单进程 A(8767)、单机、`.venv`、`data/content_factory_a.db` 一个 A 库、`bundles/` 目录。不 LIVE、不灰度、不接真实平台、不启用任何守护/告警外发。
- **「本轮开发验收通过 ≠ LIVE 上线放行」**：CI/护栏/一键验证全绿只代表开发交付可验收，**不是**上线许可。
- **Go 条件第 0 条合规签核未完成、当前仍 No-Go**（R-1 知情接受签字 + AI 双层标识范围 + 平台侧主动声明归属）。
- **R-1 平台规则冲突是「已知并接受」，不是「已解决」**；任何「已合规/已通过上线」的表述均不成立。
- **DRY-RUN 的 `<clip>.aigc.json` sidecar 只是演练证据**，不宣称符合 **GB 45438-2025** 合规交付；真容器写入与转码后 read-back 见 `tests/REAL_VERIFY.md`（全部 OPEN）。
- `env` / `provider_mode` **服务端写、禁客户端传**（`config` + 启动脚本强制 `ENV=DRY_RUN PROVIDER_MODE=dry_run`）；密钥经 `pydantic-settings` 注入、**不入库、`.env` 不进仓**（本轮零生成式模型、无真实 API Key）。

## 1. 环境与变量

三态 `ENV=DRY_RUN|GRAY|LIVE`，**本轮只用 DRY_RUN**；GRAY/LIVE 由服务端写死拒绝。端口：A=8767（本轮唯一进程）、B=8766（不启）、console=8765（空包不启，`CONSOLE_API_BASE` 恒 8765）。三库互不共享 DB 文件：本轮只连 A 库，B/监控库仅留 `001_init.sql` DDL 不建连接（D-4）。

关键变量（默认取自 `config/policy_config.yaml`，全部服务端写、客户端禁传）：
`env=DRY_RUN`、`provider_mode=dry_run`、`provider_overrides={}`、`provider_fallback=false`（real 不可用即 halt）、`db_path=data/content_factory_a.db`（D-20 以此为准，可由进程环境白名单覆盖）、`bundles_dir=bundles`、`cron_expr=0 2 * * *`、`auto_publish_pause_threshold=3`（N=3，D-15）、`production_window_hours=6`（`window_floor_ms` 下取整）、`active_bundle_retention_days=7`、`label_carrier=sidecar`。

## 2. 脚本清单（scripts/，均 `set -euo pipefail`）

| 脚本 | 职责 | 触发方式 |
|---|---|---|
| `bootstrap.sh` | 建/复用 .venv、装 base+web+worker+dev（**不装 gpu.txt / obsws-python**）、校验 ffmpeg/ffprobe、拒绝非 DRY-RUN 配置 | `bash scripts/bootstrap.sh` |
| `check_env.sh` | 只读打印三态/端口/provider/ffmpeg/A 库唯一性/ACTIVE，附 No-Go 声明 | `bash scripts/check_env.sh` |
| `run_content_factory.sh` | 前台起 A(8767)，强制 `ENV=DRY_RUN`，`exec uvicorn content_factory.api:app` | `bash scripts/run_content_factory.sh` |
| `stop_a.sh` | 优雅停机：SIGTERM→lifespan 关 scheduler/在途 event→关 DB；**禁 kill -9** | `bash scripts/stop_a.sh` |
| `migrate.sh` | **仅维护窗口显式触发**：`001_init.sql` + `schema_version` 校验，启动期禁隐式迁移 | `DRY_RUN_MAINTENANCE_WINDOW=1 bash scripts/migrate.sh` |
| `verify.sh` | 一键：guard_all + pytest + 进程内 /health+/ready + 20 条 DRAFT→PUBLISHED + verify_bundle + CHECKSUMS | `bash scripts/verify.sh [COUNT]` |
| `guard_all.py` | 7 条静态护栏 + 违规样例自检（CI 第 5 步），任一 FAIL 退出 1 | `PYTHONPATH=src .venv/bin/python scripts/guard_all.py` |
| `rollback_active.sh` | **本轮唯一回退**：`bundle_builder.rollback` 同等语义回指旧包 | `bash scripts/rollback_active.sh <version> --yes` |
| `smoke_pipeline.py`（已存在） | 一次性八级链路→bundle→ACTIVE 冒烟 | `PYTHONPATH=src .venv/bin/python scripts/smoke_pipeline.py --count 2` |

## 3. 启动 / 健康检查 / 停机顺序

1. `bootstrap.sh` → `check_env.sh`（确认 env=DRY_RUN、ffmpeg/ffprobe 在位、No-Go 提示）。
2. 首次/维护窗口：`DRY_RUN_MAINTENANCE_WINDOW=1 bash scripts/migrate.sh`（版本不符 fail-fast、拒绝启动）。
3. `run_content_factory.sh`（前台）。lifespan 顺序：`db.connect+migrate(窗口)+check_schema_version → registry.bind → ready=True`；`schema_version` 不匹配 **fail-fast 拒绝启动、不隐式迁移**。
4. 健康：`/health` = liveness（进程活即 200，不查依赖）；`/ready` = readiness 逐探 `db/ffmpeg/ffprobe/provider_bind/schema_version/active_bundle`，任一 false→503（`infra/monitor.probe`）；统一包络 `{code,message,data,trace_id,ts}`，**HTTP 2xx 且 code==0 才算成功**。
5. 停机 `stop_a.sh`：`SIGTERM` → scheduler.shutdown → 在途 `run_stage` 落 `job_stage_event` → 关连接；强杀会破坏断点续跑事件链，故禁用 `kill -9`。

## 4. bundles/ 与 FS 权威（不可变 / 指针）

- 版本目录 `bundles/<version>/` 写完 `chmod` 去写位（0o444/0o555），**永不复用**；`PIPELINE_STEPS` 中 `label` 是**最后一个 `write_media`**，其后仅 `read_only`/`fs_pointer`（T-13）。
- `CHECKSUMS` 覆盖 clips 媒体 + `.aigc.json` sidecar + contracts + manifest + indexes + `label_verify_report`，**排除自身与 `active_bundle.json`**；改任一字节 `verify_bundle_dir` FAIL→整包拒收。
- **ACTIVE 指针不得手改**：唯一写入口 = 同目录 `tmp + fsync → read-copy-verify → 一次 os.replace`；DB 投影失败 `projection_dirty=1` 补偿，**绝不回滚 FS**。
- staging 清理：禁止对已存在 staging 直接 `rmtree`；旧包保留 7 天、`ref_count>0` 不删。
- 日志：每 batch 一个 `trace_id` 贯穿 `job_stage_event`/`audit_event`；stdout + 本地文件，**不含密钥、不含媒体字节**；本轮不接集中日志/APM/链路追踪。告警为 DRY-RUN 静默桩，只写 audit 流水、不外发。

## 5. PRAGMA / 数据库边界

6 条 PRAGMA：`journal_mode=WAL; foreign_keys=ON; busy_timeout=5000; synchronous=NORMAL; wal_autocheckpoint=1000; temp_store=MEMORY`（后 5 项 **per-connection 每次 connect 重放**）。**WAL 下禁 `cp *.db`**；`VACUUM` + 30 天滚动 DELETE 仅维护窗口、禁线上调度；append-only `audit_event`/`alert_event` 双 TRIGGER 禁 UPDATE/DELETE（清理走单事务 `DROP TRIGGER→DELETE→CREATE TRIGGER`，D-10）。本期**不做备份**，`audit_event` 举证 best-effort（R-8 已接受）。

## 6. 发布 / 回滚（铁律：没有回滚不上线）

本轮 **No-Go、不 LIVE、无蓝绿/滚动/金丝雀、无灰度维度、无放量节奏、无 DB 变更发布编排**（DDL 仅维护窗口手动）。唯一可回退点 = FS 权威的 ACTIVE 指针：

- 触发：验标/CHECKSUMS 复核失败，或 ACTIVE 指向包不可读。
- 步骤：`rollback_active.sh` → 校验目标 bundle（打包即自验 `verify_bundle_dir`）→ 一次 `os.replace` 回指上一已验证版本 → `/ready` + `verify_bundle` 复验；预计 <1 分钟；旧包 7 天保留保证目标存在。
- 绝不手改 `active_bundle.json`、绝不改媒体字节、绝不删旧包。
- 本轮不做回滚演练（无 LIVE），纳入上线前单独动作。

## 7. CI 门禁（.github/workflows/ci.yml）

`venv → 依赖(dev.txt, 无 gpu) → ruff check → pytest → python scripts/guard_all.py → PYTHONPATH=src smoke_pipeline.py --count 2`。工作区非 git 仓库时 ci.yml 为随码规格，本地等价入口 = `scripts/guard_all.py` + `scripts/verify.sh`。7 条静态护栏：G1 shared_core purity / G2 B 侧禁 torch / G3 import DAG / G4 T-13 / G5 身份四列 NOT NULL / G6 不补 ai_label_required / G7 纯英文目录名；违规样例必须被判 FAIL。

## 8. 上线检查单（DRY-RUN 裁剪版）

- [ ] 前：`check_env.sh` 全绿；`.env` 未入仓；未装 gpu/obsws；ffmpeg/ffprobe 在位；`schema_version` 匹配。
- [ ] 中：`run_content_factory.sh` 起后 `/health`=200、`/ready` 六项全 true；`registry.bind` 一次成功、运行期 mode 不变。
- [ ] 中：`verify.sh` 一键全绿（7 护栏 + pytest + 20 条到 PUBLISHED + verify_bundle + CHECKSUMS）。
- [ ] 后：`bundles/<version>/` 去写位、ACTIVE 仅一次 os.replace、无 staging 残留、日志含 trace_id 且无密钥。
- [ ] 后：`rollback_active.sh --show` 可见候选，`--yes` 干跑回指可复验。
- [ ] **放行前（本轮不满足）**：Go 第 0 条签核、压测 gate、灰度 72h 无 P0 —— 当前 **No-Go**。

## 9. 本轮不启用

supervisord/launchd 守护、healthchecks.io、Alertmanager、四类业务探针外发、四类告警外发、灰度/LIVE、备份、多直播间、console(8765)/B(8766) 进程、GPU 机、真 ExifTool/gtkit/验标 CLI、OBS/obsws、DyHub 8757、容器化/K8s/Compose、vendor 快照（real provider 未启用，见 `THIRD_PARTY_NOTICES.md`）。

## 10. 告警分级 / 值班 / 复盘（占位，本轮不外发）

本轮告警为 DRY-RUN 静默桩，仅写 audit 流水：无 P0/P1 外发通道、无值班轮值、无 dead-man's switch。故障响应与复盘机制随 LIVE 上线前单独动作一并启用；`tests/REAL_VERIFY.md` 的 RV-06 登记断网/≤2min 触达为 OPEN。任何缺陷定级与放行口径以 QA 缺陷分级（P0 合规失效/标识被抹 一票否决）为准。

---

## 11. System B / console（本轮 DRY-RUN 增量）

> 本节为增量规格，**覆盖 §1 / §9 中「B(8766) 不启 / console(8765) 空包不启」的历史记录**——那是 A 侧单系统验收阶段的状态；A 侧运行方式完全不变，仍以 §2 / §3 为准。本节全部内容仍受 §0 红线约束：**仅本地 DRY-RUN，不接真实 OBS/DyHub，不 LIVE，不灰度，不做上线放行**。

### 11.1 五个进程与端口

| 进程 | 端口 | 入口 / policy key | 本轮状态 |
|---|---|---|---|
| System A content factory | 8767 | `content_factory.api:app` / `backend_a_url` | 既有进程，**A 侧不动** |
| System B 只读选片调度器 | 8766 | `broadcast_director.api:app` / `backend_b_url` | 本轮启动，**`--workers 1` 单进程** |
| console 单一壳 | 8765 | `console.shell:app` / `console_api_base` | 本轮启动，**`--workers 1` 单进程** |
| DyHub adapter | 8757 | 设计基线中的外部适配器 | **本轮不接**（无进程、无连接） |
| OBS / obs-websocket v5 | WS 4455 | 设计基线中的外部二进制 | **本轮不接**（`obs_client.py` 仅 dry_run 意图桩、无出站连接） |

三个 web 进程彼此独立、一律 `--host 127.0.0.1`。console 是**运维操作面，不是播出数据面**：**壳挂不影响 A/B 播出**；console `/ready` 从不探测 A/B 上游（D-B2 / D-B6），`/api/*` 仅最长前缀转发。B 侧状态机 / 调度队列 / `ComplianceGate` 是**进程内单例**，禁止多 worker、多副本、禁止守护层自动拉起第二个 B 实例。

### 11.2 三个 DB 文件（绝不共享）

| 库 | policy key | 路径 | 连接方 |
|---|---|---|---|
| A 库 | `db_path` | `data/content_factory_a.db` | A 进程 `db.setup("A", ...)` |
| B 库 | `db_path_b` | `data/broadcast_director_b.db` | B 进程 `db.setup("B", db_path=...)`；console 只读 |
| M 库 | `db_path_m` | `data/monitor_m.db` | console `mode=ro` 只读探测（启动脚本不创建） |

**绝不共享 DB 文件**：`infra/db.py::connect()` 的 `db_path` 缺省回落到 `policy_get("db_path", "data/content_factory_a.db")`。因此**三库首次实例化必须显式传 `db_path_b` / `db_path_m`**；漏传会让 B/M 连到 A 库文件，而 A 库已有 `schema_version=001`，`db.assert_schema()` 会**假阳性通过**，三库被悄悄合并——这是本轮最危险的运维陷阱。`src/broadcast_director/state.py::build_default_state` 已强制显式 `db_path_b`；`src/console/local_api.py` 一律用 `policy_get` 显式路径 + `sqlite3.connect("file:...?mode=ro", uri=True)` 只读连接。

启动脚本**不创建任何业务 DB 文件、不跑 migrate**：由应用启动路径 `db.setup` 负责（§11.4）。console `/ready` 的 `audit_db_b` / `alert_db_m` 是只读文件存在性探测；若 B/M 库文件尚未实例化，`/ready` 返回 503 是**设计行为，不是故障**，不要靠手工 `touch` 造库文件。

### 11.3 启动 / 停止脚本

| 动作 | 脚本 | 说明 |
|---|---|---|
| 起 A | `bash scripts/run_content_factory.sh` | 前台，`PORT` 默认 8767 |
| 停 A | `bash scripts/stop_a.sh` | SIGTERM 优雅停机，禁 `kill -9` |
| 起 B | `bash scripts/run_b.sh` | 前台，`PORT` 默认 8766，`--workers 1` |
| 停 B | `bash scripts/stop_b.sh` | **只针对 8766**，SIGTERM → 等待 → 校验，禁 `kill -9`；不误伤 A / console |
| 起 console | `bash scripts/run_console.sh` | 前台，`PORT` 默认 8765，`--workers 1` |
| 停 console | 前台 Ctrl-C / 对 8765 监听进程发 SIGTERM | 本轮无独立 stop 脚本；壳无在途写事务，停机不影响播出 |

四个启动脚本均先读 `config/policy_config.yaml`，`env != DRY_RUN` 或 `provider_mode != dry_run` 即 `exit 2` ABORT；`env` / `provider_mode` 由脚本 `export` 服务端写、客户端禁传。建议启动顺序 **A → B → console**（console 的只读探测依赖 B 库已实例化）。服务未起时的等价验证入口 = `bash scripts/verify.sh [COUNT]`（7 步，无需起任何进程；第 6/7 步依赖 QA 产出的 A→B 冒烟脚本与 console/B 契约测试）。

### 11.4 启动 fail-fast（不隐式迁移）

- B 侧 `lifespan`：`build_default_state()` → `db.setup("B", db_path=db_path_b)`（`connect → migrate(lib="B")`，幂等且对已冻结版本拒写 → `assert_schema`）→ `api.py::lifespan` 再调一次 `db.assert_schema(state.conn)` → `gate.bind` → `scheduler.ensure_runtime` → `ready=True`；停机 `finally` 置 `ready=False`。
- `db.assert_schema()` 比对 `schema_version` 与 `EXPECTED_SCHEMA_VERSION="001"`，不匹配即抛 `SchemaMismatch` **拒启 / fail-fast**，不降级启动、不自动改写冻结迁移。
- **不隐式迁移**：运维侧不在启动脚本里补跑 `migrate.sh`、不因版本不符自动升级；DDL 变更只能走显式维护窗口 `DRY_RUN_MAINTENANCE_WINDOW=1 bash scripts/migrate.sh`（该脚本本轮只连 A 库）。启动脚本绝不代替应用建库。

### 11.5 /health 与 /ready 的区别

| 端点 | A | B | console |
|---|---|---|---|
| `/health` | liveness：进程活即 200，不查依赖 | liveness：恒 200（`profile=B`, `dry_run=True`），不查依赖 | liveness：恒 200，不查任何依赖 |
| `/ready` | readiness：`infra.monitor.probe` 六项 + `state.ready` | readiness：`state.ready` + `infra.monitor.probe(conn)` | readiness：`routes_loaded` + 本地只读 B/M 库探测；**从不探测 A/B 上游** |
| 失败 | 503 统一包络 | 503 统一包络 | 503 统一包络（库文件缺失也算 not ready） |

统一包络 `{code,message,data,trace_id,ts}`，**HTTP 2xx 且 `code==0` 才算成功**。三者 `/health` 全绿不代表可服务，必须逐个看各自 `/ready`。

### 11.6 一键回退与 No-Go

- **一键回退入口仍是 `bash scripts/rollback_active.sh --show` / `<version> --yes`（§6）**：回退 FS 权威的 ACTIVE 指针，一次 `os.replace` 回指上一已验证 bundle，不改媒体字节、不删旧包、不触碰 LIVE。本轮不为 B/console 增设独立回退脚本（无独立发布物、无 DB 变更发布编排、无灰度放量）。
- **状态仍为 No-Go**：本轮开发验收通过 ≠ LIVE 上线放行；Go 条件第 0 条签核未完成；**R-1 平台规则冲突是「已知并接受」，不是「已解决」**；dry-run sidecar 不宣称 GB 45438-2025 合规。`env` 恒 `DRY_RUN`、`provider_mode` 恒 `dry_run`，服务端写、客户端禁传。

### 11.7 本轮明确不含（上线阶段才做）

supervisord / **launchd 真实守护**（`deploy/launchd/` 本轮只有 README 说明，不注册、不写 plist）、healthchecks.io、Alertmanager 外发、四类业务探针外发、四类告警外发、**灰度 / 金丝雀 / 蓝绿 / LIVE 上线**、容器化 / K8s / Compose、备份与回滚演练。未来接入要点见 `deploy/launchd/README.md`。
