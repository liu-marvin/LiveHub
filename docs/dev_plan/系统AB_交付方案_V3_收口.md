# 系统 A / B 内容工厂与播出导演 — 项目交付方案（V3 收口版）

> 交付角色：全栈架构交付专家团（主理人 高屋建 / 编排汇编）
> 交付日期：2026-11-28
> 状态：**本地 DRY-RUN 开发验收通过；LIVE 上线放行维持 No-Go**
> 口径：本轮不接真实 OBS / DyHub、不 LIVE、不灰度、不做上线放行。R-1 平台规则冲突为「已知并接受」，非「已解决」；`<clip>.aigc.json` sidecar 仅为演练证据，不宣称符合 GB 45438-2025。

---

## 0. 一句话定义与成功标准

**定义**：在既有系统 A 内容工厂之上，扩展系统 B「只读选片调度器」与 console「单一运维壳」，形成「A 产出不可变 bundle → B 只读确定性选片与紧急制动 → console 最小操作面」的全无人预设切片直播链路。

**成功标准（本轮，均为实测）**：

| 标准 | 实测结果 |
|---|---|
| 系统 A 无回归 | 基线 159 passed / 5 skipped，收口后无回退 |
| 全量测试 | **218 passed / 9 skipped / 0 failed** |
| 静态架构护栏 | `guard_all.py` 7/7 PASS + 7/7 DETECTED，`ALL PASS` |
| 全量 lint | `ruff check src tests scripts` → `All checks passed!` |
| 一键门禁链 | `bash scripts/verify.sh 2` 7 步 → `VERIFY OK`，RC=0 |
| A→B 端到端 | 6/6 篡改变体整包拒收、旧 ACTIVE 字节一致、100 次重放仅 1 条 play_event |
| 前后端契约 | console 真实 payload 三例全部 HTTP 2xx 且 `code==0`，D-B15 阻塞已解除 |

**不计入完成度分母**：9 个 `pytest.skip` 全部是 `tests/REAL_VERIFY.md` 的 RV OPEN 真机占位，文档明确 skip 不伪装通过、不计入分母。

---

## 1. 交付总览

| 维度 | 数量 / 内容 |
|---|---|
| 代码规模 | `src/` 55 个 py；`scripts/` 16 个脚本；`tests/` 23 个 py |
| 系统 B 模块 | `src/broadcast_director/` 11 个（state / envelope / audit / obs_client / safe_scene / bundle_importer / event_adapter / selector / scheduler / compliance_gate / api） |
| console 模块 | `src/console/` 6 个 + `pages/` 静态页（envelope / routes / proxy / local_api / shell / pages） |
| 数据库 | `migrations/001_init.sql` 21 张表，按 `@LIB A/B/M/ALL` 切三库（A 14 / B 11 / M 6） |
| CI | `.github/workflows/ci.yml` 11 步（新增 A→B smoke、console+B 契约两步） |
| 运维 | `deploy/runbook.md` §11、`deploy/launchd/README.md`、`run_b.sh` / `run_console.sh` / `stop_b.sh` |
| 真机登记 | `tests/REAL_VERIFY.md` RV-01~RV-20 共 20 项，全部 OPEN |

---

## 2. 需求范围

### 2.1 本轮 MVP（已完成）

- **保留既有系统 A**，不重写：八级 Job、bundle / CHECKSUMS / ACTIVE、自动投产、断点续跑、静态护栏、159 项基线测试全部保留。
- **系统 B 只读选片调度器**：事件归一化与幂等、确定性意图、五索引组合选片、冷却与序列打散、双缓冲 prepare/switch、基线循环与四级 fallback、三态门（AI_LIVE / EMERGENCY_STOP / SAFE）、安全态、紧急制动与一键回退。
- **console 单一壳**：8765 端口，`/api` 最长前缀转发、最小只读操作面、紧急制动顶栏常驻一级操作。
- **契约与门禁**：统一 API 包络、错误双判定、D-B15 前后端契约、A→B 端到端冒烟、契约测试、故障注入、CI 两步、verify.sh 7 步。

### 2.2 后续迭代（未完成，见第 11 章）

真实 OBS / DyHub 接入、LIVE 灰度与 Go 条件第 0 条签核、双层显式标识 z=5、真机性能 SLA、分布式锁替换进程内单例、真实守护与告警外发。

### 2.3 明确不做（冻结红线）

- **P-8 预设 100%**：B 侧不存在任何在线生成文本 / 画面的能力；`src/broadcast_director/` 禁止 import `torch` / 渲染 / TTS / LLM。
- A/B 唯一耦合是 **ContentContract v2 + 不可变 bundle + 单一 ACTIVE 指针**；禁止跨系统 import。
- `migrations/001_init.sql` 冻结，本轮未编辑一行。

---

## 3. 系统架构与技术选型

### 3.1 架构图

```mermaid
flowchart LR
    subgraph A["系统 A 内容工厂 (8767)"]
        ORCH["job_orchestrator<br/>八级 Job"]
        BB["bundle_builder<br/>CHECKSUMS / ACTIVE"]
        ORCH --> BB
    end
    subgraph FS["不可变 FS（唯一权威）"]
        BUNDLE["bundles/&lt;version&gt;/<br/>manifest + CHECKSUMS + indexes"]
        ACTIVE["active_bundle.json<br/>单一指针"]
    end
    subgraph B["系统 B 只读选片调度器 (8766)"]
        EVT["event_adapter<br/>归一化 / EVT 幂等"]
        SEL["selector<br/>五索引组合选片"]
        SCH["scheduler<br/>双缓冲 / fallback"]
        GATE["compliance_gate<br/>三态门 / watchdog"]
        IMP["bundle_importer<br/>只读导入 / 唯一 FS 写入口"]
    end
    subgraph C["console 单一壳 (8765)"]
        PROXY["最长前缀转发"]
        LOCAL["本地只读 /api"]
        ESTOP["紧急制动顶栏"]
    end
    BB -->|"render→transcode→label→verify→checksums→pack→activate"| BUNDLE
    BB -.->|"一次 os.replace"| ACTIVE
    ACTIVE -->|"只读"| IMP
    BUNDLE -->|"只读校验 + 索引重建"| IMP
    C -->|"/api/bundle/import 强制转 B"| B
    C -->|"/api/batch 转 A"| A
    PROXY -.->|"原样透传 status/body"| LOCAL
    EVT --> SEL --> SCH --> GATE
    IMP --> SEL
    GATE -.->|"rollback 一次 os.replace"| ACTIVE
```

### 3.2 依赖方向（静态护栏 G3 强制）

```
shared_core  ──(不依赖 A/B)──┐
infra (db/idem/timebase/monitor) ──┤
                                   ├─→ A(content_factory)   ┐
                                   ├─→ B(broadcast_director) ├─ 禁止互相 import
                                   └─→ console(壳)           ┘
                                        console 禁止 import A/B 业务包
```

### 3.3 技术选型表

| 层 | 选型 | 关键理由 |
|---|---|---|
| Web 框架 | FastAPI + uvicorn（`--workers 1`） | 统一包络、Pydantic `extra="forbid"`；B 状态机是进程内单例，禁多 worker |
| 存储 | SQLite 三库（WAL）+ 不可变 FS | FS 为唯一权威，DB 仅投影；`projection_dirty` 不回滚 FS 指针 |
| 时钟 | 单调钟 `mono_delta_ms` + 墙钟 `wall_ms` 分离 | `latency_ms` 用单调钟，禁止两墙钟列相减 |
| 幂等 | `make_key("EVT", source, dedup_id)` + `event_idem` | SQLite `UNIQUE` 对 NULL 不去重，仅靠唯一约束会漏 |
| 审计 | `audit_event` 27 列直插（`INSERT OR IGNORE`） | append-only 双 TRIGGER；`infra/alerter.emit()` 只 16 列、缺双时间戳 |
| console 转发 | 同步 HTTP，`RequestsTransport` / `UrllibTransport` 双实现 | 本轮 venv 未装 `requests`，惰性降级到标准库 urllib |
| console 只读 | `sqlite3.connect("file:...?mode=ro", uri=True)` + `PRAGMA query_only=ON` | `db.connect()` 会 WAL 写 / mkdir / 建空库，破坏只读面 |
| 标识 | ContentContract v2 + `<clip>.aigc.json` sidecar | 仅演练证据，不宣称合规 |

---

## 4. 数据库设计摘要

| 库 | policy key | 表数 | 关键表 |
|---|---|---|---|
| A | `db_path` → `data/content_factory_a.db` | 14 | `content_batch` / `content_job` / `content_contract` / `cost_ledger` |
| B | `db_path_b` → `data/broadcast_director_b.db` | 11 | `session_state` / `cooldown_state` / `clip_policy` / `broadcast_event` / `play_event` |
| M | `db_path_m` → `data/monitor_m.db` | 6 | `alert_event`（仅 M 库） |

**关键约束**：

- `@LIB ALL` 5 表（`bundle_version` / `event_idem` / `clip_hash_archive` / `audit_event` / `schema_version`）每库各一份独立副本。
- `audit_event` 恰 27 列，列名为 `occurred_at` / `created_at`（**无 `_ms` 后缀**）；`env` NOT NULL 无 DEFAULT；`action_kind` 仅 `emergency_stop | legacy_takeover | other`；`actor_role <> 'scheduler'`；`event_type IN('takeover','ai_label_change','output_guard_block')` 时 `actor_role IN('operator','gate')`。
- `ux_bundle_single_active` 保证单一 ACTIVE；append-only 双 TRIGGER 禁止 UPDATE / DELETE 审计行。
- **三库隔离陷阱**：`infra/db.py::connect()` 的 `db_path` 缺省回落到 A 库路径。B/M 必须显式传 `db_path_b` / `db_path_m`，否则 `assert_schema()` 会因 A 库已有 `schema_version=001` 而**假阳性通过**，三库被悄悄合并。`state.py::build_default_state` 已强制显式路径。

---

## 5. 前后端与智能体实现要点

> **本轮未调度智能体应用工程师**：项目是确定性预设切片调度，P-8 冻结红线明确禁止在线生成式能力，不涉及大模型 / Agent / RAG / Prompt 编排。

**系统 B**

- `PIPELINE_STEPS` 顺序铁律：`render(write) → transcode(write) → label(write) → verify_label(read) → checksums(read) → pack(read) → activate(fs_pointer)`；`label` 必须是最后一个 `write_media`。
- `verify_bundle_dir_b()` 用标准库 `hashlib` 自算摘要，并以 `build_five_indexes` 重建与包内 `indexes.json` 的 5 个 primary 键归一化比对，篡改即整包拒收。
- `import_bundle()` **零 FS 写**、不调 `activate_stub()`、不置 `state='active'`；`rollback_bundle()` 是 B 侧唯一 FS 写入口，目标版本只读 FS `active_bundle.json.prev_version`，一次 `os.replace`。
- 事件幂等：`dedup_id = upstream_event_id or event_id`，`idem_key = make_key("EVT", source, dedup_id)`；重放返回首次 decision，不重新选片、不写 `play_event`。
- 三态门：`AI_LIVE → EMERGENCY_STOP → SAFE →(/api/recover)→ AI_LIVE`；watchdog `threading.Timer(180ms)` + 硬顶 200ms；Scheduler 仅 propose，gate 决策。
- 紧急制动审计：`request_ts_ms` / `effective_ts_ms` = 墙钟，`latency_ms = mono_delta_ms(start_mono_ns)`，`elapsed_ms` 同值；成功写 `after_json.target_state=SAFE`，失败写实际 error 结果、**不含** target_state。

**console**

- 16 条路由规则按 `-len(prefix)` 稳定排序；`/api/bundle/import`、`/api/bundle/rollback` **强制转 B**，不被 `/api/bundle` 前缀截走；`/api/status?profile=B` 是唯一 query 分流。
- 转发**原样透传**上游 HTTP status 与 body，不吞错、不重写 `code`；写操作不重试，只读 GET 重试 1 次。
- 冷启动库不存在时 `/api/audit` / `/api/alerts` / `/api/debug/active-bundle` / `/ready` 返回 **503 而非静默降级**；`/api/debug/ratelimit` 保持 `code=0` 但三重 `available/wired/enforced=False`。
- `/api/preview/*` 明确 404 且零上游调用；紧急制动按钮常驻、不置灰、不设额外授权门槛，`aria-live` 播报。

**D-B15 契约（本轮硬阻塞，已解除）**

console 前端真实 payload：`/api/event → {kind, source, text, event_id}`、`/api/emergency_stop → {reason, source, operator, request_id}`、`/api/recover → {request_id}`。B 侧 `extra="forbid"` 原请求模型不认这些字段，导致 422 / 400。修正为 `_resolve_identity()` 三形态优先级：旧三列 verbatim → console `operator`（`actor_role` 服务端定死、`actor_source` 六值 clamp）→ 从 `session_state` / `audit_event` 恢复上次制动真实身份。**绝不造 `system` / `unknown` 占位**。

---

## 6. 里程碑与排期

> **假设前提**：1 名主理人编排 + 8 名专业角色按需并行；以 AI 辅助交付计，不含真机采购、平台侧签核、灰度观测等待时间。工期为**相对阶段与依赖**，不确定天数标注【待确认】，不拍脑袋给确定数字。

| 里程碑 | 内容 | 依赖 | 状态 | 关键路径 |
|---|---|---|---|---|
| M0 现状核验 | 实测 159 passed / 5 skipped；确认「保留现有库，扩展 B 与 console」 | — | 已完成 | ✅ |
| M1 需求与架构 | PM 范围 / 架构规格 / 数据模型核实（并行） | M0 | 已完成 | ✅ |
| M2 专项实现 | B-core 11 模块 / console 壳 / 三库隔离修正（并行） | M1 | 已完成 | ✅ |
| M3 交付保障 | QA 6 交付物 + DevOps 运维脚本 / CI / runbook（并行） | M2 | 已完成 | ✅ |
| M4 契约收口 | D-B15 前后端兼容 + takeover 别名兜底（10 例契约测试） | M3 | 已完成 | ✅ 关键路径 |
| M5 全量门禁 | ruff / guard / pytest / verify.sh 7 步 / CI 两步 | M4 | 已完成，RC=0 | ✅ 关键路径 |
| M6 真机与签核 | RV-01~RV-20 真机验证、Go 条件第 0 条签核、灰度 72h | M5 + 平台侧资源 | **未开始**【待确认】 | ⛔ 阻塞上线 |

**关键路径**：M0 → M1 → M2 → M3 → **M4（D-B15）→ M5（门禁）** → M6（真机）。M4 是本轮实际最长阻塞点。

---

## 7. 部署上线方案

**本轮 DRY-RUN 运行形态**（`deploy/runbook.md` §11）：

| 进程 | 端口 | 入口 | 状态 |
|---|---|---|---|
| System A | 8767 | `content_factory.api:app` | 既有，不动 |
| System B | 8766 | `broadcast_director.api:app` | 本轮启动，`--workers 1` |
| console | 8765 | `console.shell:app` | 本轮启动，`--workers 1` |
| DyHub adapter | 8757 | 外部适配器 | **本轮不接** |
| OBS / obs-websocket v5 | WS 4455 | 外部二进制 | **本轮不接** |

- 三个 web 进程一律 `--host 127.0.0.1`，`env=DRY_RUN` / `provider_mode=dry_run` 服务端写、客户端禁传，启动脚本 fail-fast（`exit 2` ABORT）。
- console 是**运维操作面不是播出数据面**：壳挂不影响 A/B 播出；`/ready` 从不探测 A/B 上游。
- 启动脚本不创建业务 DB、不跑 migrate；B/M 库未实例化时 `/ready` 返回 503 是**设计行为**，不要手工 `touch` 造库。
- 一键回退入口 `scripts/rollback_active.sh`（ACTIVE 一次 `os.replace`）。
- `deploy/launchd/` 刻意保持空目录：未注册 plist、未启用 supervisord/launchd、未接 healthchecks.io / Alertmanager 外发、未做灰度。README 只列未来接入要点，不编造配置项。

**上线阶段单独动作**（本轮不实施）：解单进程约束 → 守护配置 → 密钥注入 → 告警外发 → 回滚演练 → 灰度 72h → Go 条件第 0 条签核。

---

## 8. 测试与验收清单

| 门禁 | 命令 | 结果 |
|---|---|---|
| 静态护栏 | `python scripts/guard_all.py` | 7/7 PASS + 7/7 DETECTED，ALL PASS |
| 全量 lint | `ruff check src tests scripts` | All checks passed! |
| 全量单测 | `pytest -q` | **218 passed / 9 skipped / 0 failed** |
| 契约测试 | `pytest tests/unit/test_b_api_d_b15.py -q` | 10 passed |
| console + B 契约 | `pytest tests/unit/test_console_contract.py tests/unit/test_b_api_contract.py -q` | 25 passed |
| 一键门禁 | `bash scripts/verify.sh 2` | 7 步 VERIFY OK，RC=0 |
| CI | `.github/workflows/ci.yml` | 11 步（含新增 A→B smoke、契约 smoke） |

**verify.sh 7 步**：[1] guard_all → [2] 全量 pytest → [3] 进程内 /health + /ready → [4] 20 clips DRAFT→PUBLISHED + bundle 校验 → [5] V15 暂停/恢复门 → [6] A→B 端到端 DRY-RUN smoke → [7] console + B 契约。

**第 6 步实证**：2 批 ×2 clip 真产出 PUBLISHED bundle、三库 A=14/B=11/M=6、import 后 ACTIVE 字节不变、100 次重放 `play_event=1`、制动 → SAFE 且 27 列 4 身份列非空、recover → AI_LIVE、rollback → prev_version、**6/6 篡改变体整包拒收**、`WHERE env='LIVE'` 为空（不伪造 LIVE 行）。

**验收结论**：**DRY-RUN 开发验收通过**；**LIVE 上线放行 No-Go**（RV-01~RV-20 全 OPEN、Go 条件第 0 条未签核、R-1 已知并接受未解决）。

---

## 9. 风险清单

| 风险 | 概率 | 影响 | 应对 |
|---|---|---|---|
| 三库路径漏传，B/M 连到 A 库导致静默合库 | 中 | 高 | `state.py` 强制显式 `db_path_b`；runbook §11.2 列为最危险运维陷阱；启动脚本 fail-fast |
| D-B15 前后端契约漂移，制动/恢复不可用 | 高 | 高 | 已修 `_resolve_identity` 三形态；10 例契约测试 + console 真实 payload 硬断言锁死 |
| `session_state` 丢失后别名制动无法恢复身份 | 低 | 中 | 已裁决放宽 audit 兜底为 `IN('emergency_stop','legacy_takeover')`；仅排除 `other`，含防回归用例 |
| 进程内单例被多 worker / 自动拉起分叉 | 中 | 高 | `--workers 1` 固定；launchd README 明确启用守护前须先解单进程约束 |
| 真机性能 / SLA 无法举证 | 高 | 中 | `latency_ms` 明确仅遥测非负、不作 SLA 声明；RV-04 / RV-11 登记 OPEN |
| 双层显式标识与 GB 45438-2025 合规 | 高 | 高 | sidecar 声明为演练证据；RV-08 / RV-15 / Go 条件第 0 条登记 OPEN，不伪造 LIVE 行 |
| R-1 平台规则冲突 | 已知 | 高 | 维持「已知并接受」，非「已解决」；上线前须签核 |
| `requests` 未安装导致转发不可用 | 低 | 低 | `UrllibTransport` 惰性降级；CI 安装 `web.txt` 后由 `RequestsTransport` 覆盖 |
| 真机 OBS / DyHub / GPU 未接入 | 高 | 中 | 本轮明确不接；`obs_client.py` 仅 dry_run 意图桩、零出站连接 |

---

## 10. 决策与权衡（含被否决方案）

| # | 决策 | 被否决方案 | 否决理由 |
|---|---|---|---|
| D-B1 | G3 护栏允许 B/console 复用 `infra` | 原 G3 禁止 `broadcast_director → infra`、`console → infra` | B/console 必须复用 `infra.db/idem/timebase/monitor`，否则第一个文件就 CI FAIL；仅保留跨系统 import 禁令 |
| D-B2 | console 只做最长前缀转发 + 最小只读面 | 完整前端五态、真实媒体流、浏览器体验指标 | 本轮是运维壳不是数据面；真浏览器指标登记 RV-19 OPEN |
| D-B3 | `latency_ms = mono_delta_ms()`，墙钟仅打点 | 用 `effective_ts_ms - request_ts_ms` 两墙钟列相减 | 与单调钟口径互斥，墙钟回拨会产生负值 |
| D-B4 | B 侧组合 `verify_bundle_payload + validate_v2 + build_five_indexes` | 直接调 `activate_stub()` | B 只读、不写 ACTIVE；stub 语义含激活，与 D-B13 边界冲突 |
| D-B5 | 真幂等键 `make_key("EVT", source, dedup_id)` | 依赖 `UNIQUE(source, upstream_event_id)` | SQLite 多个 NULL 不冲突，只传 `event_id` 时完全失效 |
| D-B6 | `audit.write_audit()` 直插 27 列 | 复用 `infra/alerter.emit()` | emit 只插 16 列、无双时间戳、`actor='scheduler'` 占位，违反 DDL |
| D-B7 | rollback 目标只读 FS `active_bundle.json.prev_version` | 读 DB `bundle_version.prev_version` | DB 列指向**后继**，FS 指向**前驱**，同名反义；读 DB 会回退到更新版本 |
| D-B8 | DB 投影失败按 `(version, content_sha256)` upsert 占位并置 `projection_dirty=1` | 照抄 A 侧 `UPDATE ... WHERE bundle_version=?` | 目标行可能不存在导致 UPDATE 0 行，脏标记丢失；FS 权威不回滚 |
| D-B9 | `record_play` 的 `MAX(play_seq)+1` 与 INSERT 同 `BEGIN IMMEDIATE` | 先读 MAX 再 INSERT | WAL 下两个写者会撞 `UNIQUE(room_id, play_seq)` |
| D-B10 | console 只读用 `sqlite3 mode=ro + query_only` | `db.connect()` | 后者执行 WAL PRAGMA（写）、mkdir、库不存在时建空库，破坏只读面与冷启动 503 语义 |
| D-B11 | 降级端点返回 `HTTP 503 + code=503` | 降级返回 `code=0` + 「not a success claim」 | 不可用绝不能当 passed；错误双判定会误判成功 |
| D-B12 | `RequestsTransport` / `UrllibTransport` 双实现惰性降级 | 强制 `requests` | 本轮 venv 未安装；标准库 urllib 保证 DRY-RUN 可跑 |
| D-B13 | A 侧 `activate()` 是 ACTIVE 唯一正常写入口，B 仅 rollback 写一次 | B 侧 `import_bundle()` 也写 ACTIVE | 会造成双写与指针分叉；import 只读 + 重建索引快照 |
| D-B14 | 本轮不启用 launchd / supervisord / 告警外发 | 编造 plist 样例 | 本轮无 A 侧 plist 可参照，凭空编造 Label / ProgramArguments 会误导后续接入 |
| D-B15 | `_resolve_identity()` 三形态 + 从上次制动恢复真实身份 | 只接受旧 `actor/actor_role/actor_source`，或 recover 用 `system/unknown` 占位 | console 真实 payload 会被 `extra="forbid"` 挡成 422；占位身份违反身份四列 NOT NULL 语义与审计可追溯性 |
| D-B16 | audit 兜底 `IN('emergency_stop','legacy_takeover')` | 单条件 `action_kind='emergency_stop'`，或放宽含 `other` | 前者漏掉 `/api/takeover` 别名制动（session_state 丢失时卡 SAFE）；后者会把 recover 行（`other/restore`）误认为其前置制动 |

**主理人显式裁决记录**：D-B3（时钟）、D-B13（ACTIVE 写入边界）、D-B14（审计 27 列）、D-B15 / D-B16（身份）均由主理人裁决，成员产出相互矛盾时以裁决为准，未和稀泥。

---

## 11. 已实现 / 未完成 / 后续迭代建议

### 11.1 已实现

1. **系统 A 完整保留**，无回归（基线 159 passed / 5 skipped）。
2. **系统 B 11 个模块**：只读选片调度器全链路（事件归一化 → 五索引选片 → 双缓冲 → 三态门 → 紧急制动 → 回退），DRY-RUN 假 OBS 双 client 权限隔离，`audit_event` 27 列直插。
3. **console 单一壳**：16 条最长前缀路由、原样透传、只读冷启动 503、紧急制动顶栏、`/api/preview/*` 零上游 404。
4. **D-B15 前后端契约**：三形态身份解析、从 `session_state` / `audit_event` 恢复真实制动身份、takeover 别名兜底，10 例契约测试举证。
5. **数据层**：三库显式隔离、`db_path` 缺省陷阱修正、21 表冻结 DDL 未改一行。
6. **测试**：QA 6 交付物 + 后端 10 例契约 + 3 条故障注入补测（FS 无 ACTIVE / prev_version=NULL / watchdog 回调），合计 218 passed。
7. **运维**：`run_b.sh` / `run_console.sh` / `stop_b.sh`、`verify.sh` 7 步、CI 11 步、runbook §11、launchd README。
8. **静态护栏** G1~G7 全通过（含 G3 调整后 7/7 DETECTED）。

### 11.2 未完成（如实登记，不伪装通过）

1. **RV-01~RV-20 共 20 项真机验证全部 OPEN**：ExifTool / 验标 CLI / GPU+torch 真规压测 / 真 alpha 通道 / 断网告警 / LIVE P99 / 双层显式标识 z=5 / 真容器写入 read-back / 灰度 72h / 浏览器 LCP·INP·CLS / `os.replace` 真并发读一致性。
2. **Go 条件第 0 条未签核**：R-1 知情接受、AI 双层标识范围、平台侧主动声明归属。
3. **不接真实 OBS / DyHub**，零真实平台地址与密钥；`ObsReceipt.dry_run=True` 仅证明本地意图打点。
4. **不 LIVE、不灰度、不做上线放行**；`env` 恒 `DRY_RUN`，`WHERE env='LIVE'` 分母为空属预期，未伪造 LIVE 行。
5. **watchdog 真实 180ms 时序未强制注入**：本轮只注入超时回调验证 fail-safe 契约，`latency_ms==180` 是记录的常量字段而非实测耗时。
6. **进程内单例限制未解除**：B 状态机 / 调度队列 / ComplianceGate 多实例需换分布式锁。
7. **真实守护 / 告警外发 / 集中日志 / APM / 回滚演练**均未启用。
8. **console 完整前端五态与真实媒体流**未做，真浏览器指标登记 RV-19。

### 11.3 后续迭代建议（按依赖排序）

| 优先级 | 建议 | 前置依赖 |
|---|---|---|
| P0 | 完成 Go 条件第 0 条签核（R-1 + 双层标识范围 + 平台侧主动声明归属） | 平台侧 / 合规 |
| P0 | 真机接入 OBS v5 + DyHub / LiveTap 主备，做断流注入与真实上行切换 | 平台侧资源 |
| P0 | 双层显式标识 z=5 真 OBS 层叠与可见性验证；真容器 XMP uuid box / 音轨写入 + transcode read-back | ExifTool / 写标栈 |
| P1 | A 侧 GPU 720 真规压测（T_success≤82s、日更≥200、显存/RTF/FPS）与 B 联动真值 | GPU 主机 |
| P1 | CP-09 `env='LIVE'` 真实样本求 P99 与 1s SLA；watchdog 真实 180ms 时序注入 | LIVE 环境 |
| P1 | 解单进程约束（分布式锁 / 状态外置），再评估 launchd 守护与自动拉起 | 架构改造 |
| P2 | 告警外发 ≤2min + dead-man's switch、集中日志 / APM / 链路追踪 | SRE |
| P2 | 灰度 72h 观测、回滚判定与演练；真机回滚演练 | 上述全部 |
| P2 | 真浏览器 LCP ≤2.5s / INP ≤200ms / CLS ≤0.1 / 0 黑帧 / WCAG AA；console 完整五态 | 前端 |
| P3 | `requests` 依赖纳入 CI 安装后切换 `RequestsTransport`；`os.replace` 真并发读一致性压测 | 低风险 |

---

## 附：关键文件索引

| 类别 | 路径 |
|---|---|
| 冻结基线 | `docs/系统AB_设计基线V2_全无人预设切片直播.md`、`docs/系统AB_技术架构设计与任务拆分_V2实施版.md` |
| DDL | `migrations/001_init.sql`（冻结，未改） |
| 配置 | `config/policy_config.yaml`（新增 `db_path_b` / `db_path_m` / `backend_b_url`） |
| B 核心 | `src/broadcast_director/`（11 模块） |
| console | `src/console/`（6 模块 + pages） |
| 护栏 | `tests/guard/ast_guards.py`（G3 调整）、`scripts/guard_all.py` |
| 门禁 | `scripts/verify.sh`（7 步）、`.github/workflows/ci.yml`（11 步） |
| 运维 | `deploy/runbook.md` §11、`deploy/launchd/README.md` |
| 真机登记 | `tests/REAL_VERIFY.md`（RV-01~RV-20） |
| 测试 | `tests/unit/test_b_api_contract.py`、`test_console_contract.py`、`test_b_api_d_b15.py`、`tests/integration/test_ab_pipeline.py`、`tests/fault_injection/test_b_failures.py` |
| 端到端 | `scripts/smoke_ab_pipeline.py` |
