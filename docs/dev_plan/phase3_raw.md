# 内容工厂开发规划 · Phase 3 产出原文与主理人裁决（留痕）

> 团队：content-factory-v2｜日期：2026-11-27
> Phase 3 成员：测试验收工程师「凌无缺」(qa-engineer)、部署运维工程师「陆上线」(devops-engineer)
> 完整产出原文见本文件附件 A / 附件 B；主理人裁决见附件 C。

---

## 附件 A：测试验收工程师（qa-engineer）产出原文

### 1. 测试策略（五层金字塔裁剪）

| 层 | 本轮范围 | 自动化目标 | 本轮是否做 |
|---|---|---|---|
| 单元 | 纯逻辑内核：unified_spec 两 profile、compliance_guard 三类规则、expansion_matrix、idem 五键、label_payload 七要素、normalize_params、timebase | 关键分支 100%，parametrize 全量入 pytest | ✅ 做，主力层 |
| 契约 | validate_v2 拒收 10 条、importer 物化、dry/real 共用纯函数一致性、统一包络 | 10 条硬条件参数化 100% | ✅ 做 |
| 集成/端到端 | 20 条 batch 八级 DRAFT→PUBLISHED、断点续跑、API、调度器、bundle/ACTIVE | 主成功标准 1 条 E2E 全绿 | ✅ 做 |
| 故障注入 | 强杀重启、provider 不可用、DB 投影失败、篡改、并发读错配、连续失败暂停 | 6 类本地可注入子集；告警触达/断网/≤2min 不做 | ⚠️ 裁剪：仅本地确定性注入 |
| 压测 | 720 真规 / T_success≤82s / 日更≥200 / 显存 RTF / FPS 实时门禁 | — | ❌ 不做（删实时 FPS，V14 全挂【待真机】） |

- 回归与冒烟集：`smoke`（`-m smoke`）= V1 未审零入库 + V2 幂等重放 + V4 拒收 10 条 + V8 篡改检出 + 静态护栏 7 条，须 <60s、每次 commit 跑；`full` = 全量 + E2E（ffmpeg 真调）每日/CI 跑。E2E 与单测共用 `conftest.py` fixture。
- 测试数据与环境：A 库用 `tmp_path` 内独立 SQLite 文件（每用例一库，PRAGMA 6 条逐连接重放）；`registry.bind("dry_run")` + `FakeClock` + `httpx.ASGITransport` TestClient 为固定 fixture；ffmpeg lavfi 8s/25fps 占位媒体一次生成复用；bundles 落 `tmp_path/bundles`；`env` 恒 `DRY_RUN`、`provider_mode` 服务端注入。
- CI 门禁：`ruff check` + `pytest -m smoke` 为硬门禁；`pytest` 全绿 + 7 条静态护栏 + 缺陷无 P0/P1 未闭环 为合并门禁。

### pytest 目录结构与测试文件清单

```
tests/
├── conftest.py                          # fixtures: dry_run registry / A库 / FakeClock / ffmpeg媒体 / TestClient / bundles
├── unit/                                # 单元（零 I/O 纯逻辑）
├── contract/                            # 契约拒收 / importer / 双实现一致性
├── integration/                         # 八级 E2E / 续跑 / API / 调度 / bundle+ACTIVE
├── label_verify/                        # 打标顺序 / T-13 / 验标
├── fault_injection/                     # 强杀 / provider降级 / projection_dirty
├── guard/                               # 7 条 AST 静态护栏 + ast_guards.py 工具
└── fixtures/violations/                 # 违规样例（护栏自测：必须被检出）
```

| 文件 | 负责 V / 内容 |
|---|---|
| `conftest.py` | 全局 fixture；不承载断言 |
| `unit/test_unified_spec.py` | 两 profile、25fps+loudnorm、未知 profile→ValueError |
| `unit/test_compliance_guard.py` | 三类规则各命中 + **无跳过开关**证明（V1） |
| `unit/test_expansion_matrix.py` | expand 纯函数、容量余量≥3×、<3× 告警不阻断（V6） |
| `unit/test_idem.py` | 五类幂等键各 100 次重放、键冲突 409（V2） |
| `unit/test_label_payload.py` | 七要素齐 / Label=1 / content_digest==媒体 sha256（V11） |
| `unit/test_normalize_params.py` | 两 profile 参数、冲突→SpecError；alpha 降级标注 |
| `unit/test_timebase.py` | monotonic_ns 差值、NTP 回拨不出负 latency、audit_id 时序 |
| `contract/test_validate_v2.py` | **拒收硬条件 10 条**参数化 + 不补 1 + 不落库（V4） |
| `contract/test_importer_v1_v2.py` | intent/role/topic 物化率 100%、MAJOR>2 无 validator 整包拒收、7 索引非空（V13） |
| `contract/test_provider_parity.py` | dry/real 共用 `build_label_payload`/`assert_label_fields` 逐字一致 |
| `integration/test_eight_stage_e2e.py` | **主成功标准**：20 条 DRAFT→PUBLISHED、八级 event 齐备、GATE 在 SCRIPTED 后 TTS 前、单一 ACTIVE、CHECKSUMS 覆盖实际媒体 |
| `integration/test_resume.py` | 强杀重启续跑、STARTED 无 DONE 注入（V3） |
| `integration/test_api.py` | 统一包络 / HTTP2xx 且 code==0 才成功 / 错误码 / env 客户端注入被拒 / 静态路由在前 / lifespan ready |
| `integration/test_scheduler.py` | FakeClock 7 天 0 重复、batch_id=window_floor 非 now、连续 N 批失败暂停（V7/V15） |
| `integration/test_bundle_active.py` | CHECKSUMS 字典序/覆盖/排除项、改 1 字节、os.replace 并发读错配=0、rollback、整包拒收维持旧 ACTIVE、projection_dirty |
| `label_verify/test_label_order_t13.py` | 打标为最后写媒体步、T-13 静态护栏、sidecar 篡改、媒体改 1 字节、重复打标被拒、逐条验标报告 |
| `fault_injection/test_provider_degrade.py` | provider 不可用绝不 passed=True、real 六类 ProviderUnavailable、registry.bind fail-fast 运行期不变 |
| `guard/test_static_guards.py` | 7 条护栏 + 违规样例自测 |
| `guard/ast_guards.py` | AST 检查脚本接口（非用例） |

### 非功能与 AI 专项裁剪

| 类型 | 目标 | 通过标准 |
|---|---|---|
| 性能 | 本轮不设 QPS/延迟承诺；仅证实八级链路可闭环、媒体 8.000s/25fps/200 帧 | 八级序列完整、fps/时长达标；V14 不进门禁分母 |
| 兼容 | 两 profile 分参数 + QC；alpha/vp9 yuva420p 降级 | 参数可枚举；降级显式标注【待真机】不判 FAIL |
| 安全 | env/mode 禁客户端传、DB 注入防护、错误双判定 | 注入即 4xx/422；pydantic extra=forbid 生效 |
| 可靠性 | 强杀续跑、降级不误判、DB 投影失败不回滚 FS、单条失败不拖垮批次 | 见 V3/V9/TC-PRV-* |
| **AI 专项** | **不适用**：本轮零生成式模型、无智能体自主环节 | 不设评测集/幻觉率/Prompt 回归；合规拦截改按「关键负例 100% 零容忍」硬门禁 |

### 完整测试用例清单（判定：A=dry-run 可自动，R=【待真机验证】）

| 用例ID | V | 前置 | 操作 | 断言 | 层 | 判定 |
|---|---|---|---|---|---|---|
| TC-V1-01 | V1 | 词表+product_db 就绪 | 投含广告法词/数字不一致/敏感话题各 1 条 | 各条 passed=False+matched_rule、该条 FAILED、不进 TTS、不记 cost、不写 manifest、DB 0 条 | C | A |
| TC-V1-02 | V1 | 合同无 compliance.review | 走 build | 不得进入 COMPOSED，整条丢弃 | I | A |
| TC-V1-03 | V1 | 遍历 mode/env/参数组合 | AST 扫 compliance_guard 无 skip/SKIP_COMPLIANCE 分支 | 不存在任何跳过开关 | G | A |
| TC-V2-01 | V2 | event_idem 空 | **五类键各重放 100 次**：batch_id / H(job_id\|stage\|attempt) / H(source\|dedup_id) / bundle_version+content_sha256 / request_id | 每次命中 replay 且返回首次 decision；表内 1 行；0 重复 | U | A |
| TC-V2-02 | V2 | 键冲突 | 不同 decision 复用同键 | 409，不覆盖首次 decision | U | A |
| TC-V3-01 | V3 | 20 条跑到 NORMALIZED | **注入 STARTED 无 DONE**：provider 在事务A后、事务B前 os._exit/抛 Kill；重启 resume() | 依 input_hash 从该级重跑，不重复扣费，续跑至 PUBLISHED | I/F | A |
| TC-V3-02 | V3 | STARTED/FAILED 且 attempts<2 | resume() | 重跑该级；attempt+1 | I | A |
| TC-V3-03 | V3 | SCRIPTED 后删 gate/review 记录 | resume() | 重跑两道硬卡点，绝不跳过 compliance_check | I | A |
| TC-V3-04 | V3 | attempts>2 | run_stage | 终态 FAILED 旁路 | U | A |
| TC-V4-01~10 | V4 | 合法合同逐条改坏 | **拒收 10 硬条件参数化**：①ai_label_required=false ②sha256 与实文件不符 ③fps<24 ④seam<350ms ⑤speech/product 缺 transcript ⑥缺 produced_by ⑦schema_version 无 validator ⑧license 到期/撤销且 hard_offline ⑨review 缺失或≠pass ⑩implicit_label 缺失或校验失败 | 每条 Rejected(reason) 且 422；不得补 1、不落库 | C | A |
| TC-V4-11 | V4 | 客户端 POST | 请求体注入 env=LIVE / provider_mode=real / 额外字段 | 4xx/422；服务端 env 恒 DRY_RUN | I | A |
| TC-V4-12 | V4 | v1 合同 MAJOR>2 | migrate_v1_to_v2 | 无 validator → 整包拒收 | C | A |
| TC-V5-01 | V5 | 已打标媒体 | verify_label() 读回 | 七要素齐、Label=1、content_digest==当前 sha256、sidecar 真实落盘可哈希 | L | A |
| TC-V5-02 | V5 | bundle_builder 源码 | AST 扫打标后清元数据/改 MD5/再次 transcode（T-13） | 命中即护栏 FAIL；PIPELINE_STEPS 中 label 为最后 write_media 步 | G | A |
| TC-V5-03 | V5 | 真转码后 | 真容器 read-back 仍可核验 | 装 ExifTool/验标 CLI 后举证 | L | R |
| TC-V6-01 | V6 | 词表 | expand()+capacity_headroom() | 组合数 ÷ 200 ≥ 3 | U | A |
| TC-V6-02 | V6 | 人为压缩词表 | expand() | 余量<3× 告警但不阻断 | U | A |
| TC-V7-01 | V7 | FakeClock + cron | advance(days=7) | 0 重复 batch、0 未审切片；batch_id 由 window_floor 下取整（非 now） | I | A |
| TC-V7-02 | V7 | cron 与手工同窗口 | 同 batch_id 两次投料 | 共用 dispatch_batch 单一入口，重放返回原 job_ids[] | I | A |
| TC-V8-01 | V8 | bundle 就绪 | 读 CHECKSUMS | 每行 `<sha256>  <相对路径>` 字典序；覆盖 clips 媒体+sidecar+contracts+manifest+indexes+label_verify_report；排除自身与 active_bundle.json | I | A |
| TC-V8-02 | V8 | bundle 就绪 | 改 clips/ 任一文件 1 字节 | verify_bundle_dir() FAIL | I/F | A |
| TC-V8-03 | V8 | bundle 就绪 | 篡改 CHECKSUMS 自身 / 删 sidecar | verify FAIL，整包拒收 | L/F | A |
| TC-V9-01 | V9 | 新旧两包 | os.replace 瞬间 N 并发读者 | 读错配组合=0；旧包保留不删 | I/F | A |
| TC-V9-02 | V9 | 已 activate | rollback() | 再写一次 os.replace 回到 prev_version | I | A |
| TC-V9-03 | V9 | 注入 DB 投影失败 | activate | projection_dirty=1 补偿，绝不回滚 FS | F | A |
| TC-V10-01 | V10 | 20 条 | 逐条 verify_label | 20/20 出可归档验标报告 | L | A |
| TC-V10-02 | V10 | 真验标 CLI | 逐条出 HTML 报告 | 装 dsh-ai-label-verify 后举证 | L | R |
| TC-V11-01 | V11 | 合法 contract | build_label_payload | 七要素齐、Label=1、digest 对齐 | U | A |
| TC-V11-02 | V11 | 已打标媒体 | 二次 write_implicit_label | 重复打标被拒 | L | A |
| TC-V11-03 | V11 | 真写入栈 | cntc260/ExifTool XMP uuid/gtkit 音轨写入 | 装齐后举证 | L | R |
| TC-V12-01 | V12 | 旧 ACTIVE 有效 | 造 verify 五项判据缺一 | 整包拒收、维持旧 ACTIVE | I | A |
| TC-V12-02 | V12 | 未打标/未审包 | 提交 activate | 整包拒收，不切指针 | I | A |
| TC-V13-01 | V13 | v1 样本集 | importer | intent/role/topic 物化率 100%；7 索引非空 | C | A |
| TC-V13-02 | V13 | 未知 schema_version | validator registry | 整包拒收 | C | A |
| TC-V14-01 | V14 | 真机 GPU/720 真规 | 压测 T_success≤82s / 日更≥200 | 本轮不承诺 | — | R |
| TC-V15-01 | V15 | config 注入 N | 连续 N 批失败 | consecutive_failures 持久化 → paused=True + 静默 emit、不跳过审核 | I | A |
| TC-V15-02 | V15 | 已暂停 | 再次触发 | 不投产；恢复须显式 resume_scheduler() | I | A |
| TC-V15-03 | V15 | 断网/上行中断 | 告警 ≤2min 触达 + dead-man's switch | 本轮监控告警明确不做 | F | R/不做 |
| TC-SEC-01 | 安全 | 客户端 | 越权传 env/mode/trace_id | 拒收 | I | A |
| TC-PRV-01 | 可靠性 | monkeypatch Port 抛 ProviderUnavailable | _call_with_fallback | 降级绝不把不可用当 passed=True | F | A |
| TC-PRV-02 | 可靠性 | registry.bind("real") | 六 Port 调用 | 一律 ProviderUnavailable；未知 mode→ConfigError；运行期不可变 | F | A |
| TC-API-01 | 契约 | 各端点 | 全量请求 | 统一包络；HTTP2xx 且 code==0 才成功；错误码∈{0,400,401,403,409,422,503} | I | A |
| TC-DB-01 | 数据 | A 库 | PRAGMA/迁移 | 6 条 PRAGMA 逐连接重放；单一 active；audit 27 列/env NOT NULL 无 DEFAULT；双 TRIGGER；schema_version 命中同 hash 零副作用、不匹配 fail-fast | C | A |

### 静态护栏测试规格（7 条，pytest + AST）

接口（`guard/ast_guards.py`，仅 ast/pathlib/re）：
```
collect_imports(path) -> set[str]
build_import_graph(root) -> dict[str, set[str]]
assert_no_cycle(graph) -> list[list[str]]
calls_after(path, sentinel, banned_calls) -> list[str]
check_guard(guard_id, project_root) -> list[str]
```
`test_static_guards.py` 用 parametrize("guard_id", G1..G7) 断言 `check_guard(...)` 为空；并对 `fixtures/violations/` 每个违规样例断言必须被检出。

| # | 护栏 | 检查方式 | 违规样例 |
|---|---|---|---|
| G1 | shared_core 禁 import A/B/console、禁 fastapi/APScheduler/subprocess | collect_imports 对 shared_core/**.py 求黑名单交集 | `import fastapi` |
| G2 | broadcast_director 禁 torch/渲染/TTS | 同上；本轮空包白名单先行 | `import torch` |
| G3 | import 图无环 | build_import_graph + assert_no_cycle | a.py↔b.py |
| G4 | 禁打标后清元数据/改 MD5/再次 transcode（T-13） | calls_after(bundle_builder.py,"write_implicit_label",[...]) + PIPELINE_STEPS label 为最后 write_media | label 步后插 ffmpeg -map_metadata -1 |
| G5 | 身份四列 NOT NULL | 正则扫 001_init.sql 四列 | 去掉 actor_source NOT NULL |
| G6 | ai_label_required=false 拒收不得补 1 | AST 扫 content_contract.py 禁止补 1/True | `c["ai_label_required"]=...or True` |
| G7 | 纯英文目录名 | re 校验 src/** 目录名 ^[A-Za-z0-9_]+$ | `src/中文目录/` |

### 验收清单与通过标准（Go / No-Go）

| 门禁项 | 本轮通过判据 | 状态 |
|---|---|---|
| **G0 合规前置签核（§12.7 第 0 条）** | R-1 知情接受签字 + AI 双层标识范围 + 平台侧主动声明 | ❌ 未完成 → 一票否决 LIVE（No-Go 根因，非本轮范围） |
| G1 15 条验收 | V1~V13、V15 的 A 用例全绿；V5/V10/V11 仅顺序/字段/拒收/护栏子项通过 | 待测 |
| G2 关键负例 100% 拦截 | 未审零入库、false/缺 key 拒收、未打标包拒收、缺 review 不进 COMPOSED | 待测 |
| G3 工程门禁 | pytest 全绿 + ruff 干净 + 7 条护栏 + 违规样例自测 | 待测 |
| G4 主成功标准 | 20 条 POST /api/batch 在 DRY-RUN 下 DRAFT→PUBLISHED、八级 event 齐备、单一 ACTIVE、bundle 不可变且 CHECKSUMS 覆盖实际媒体 | 待测 |
| G5 缺陷 | 无 P0、无未闭环 P1 | 待测 |
| G6 【待真机验证】 | 全部登记 OPEN、不作通过声明、不进 G1 分母 | 待测 |
| **LIVE 上线放行** | §12.7 十条 Go 条件 + G0 签核 + 压测 gate + 灰度 72h 无 P0 | ❌ No-Go（本轮不启动） |

**结论口径**：G1~G6 全过 = 本轮开发交付验收通过（DRY-RUN 代码可交付），≠ LIVE 上线放行；dry-run sidecar 仅为演练证据，不宣称符合 GB 45438-2025；不得出现「已合规/已通过上线」字样。

**【待真机验证】登记**：建 `tests/REAL_VERIFY.md`，每条四列 `编号 | 关联用例 | 依赖真机条件 | 状态=OPEN | 责任人`；pytest 侧 `@pytest.mark.real_verify` + skip，skip 不计入通过率。登记项：TC-V5-03、TC-V10-02、TC-V11-03、TC-V14-01、alpha/vp9 真 alpha、TC-V15-03、CP-09 `WHERE env='LIVE'`、双层显式标识 z=5、循环特征验收。

### 缺陷定级

| 级别 | 定义 | 修复时限 | 放行影响 |
|---|---|---|---|
| **P0** | 合规失效/数据丢失/标识被抹：未审或违规切片入库或打包、false 被补 1、T-13 被破、CHECKSUMS 漏实际媒体或改 1 字节不失败、ACTIVE 并发读错配>0、provider 不可用被当 passed=True、compliance 存在跳过开关、env 客户端可覆盖为 LIVE、dry-run 产物纯 no-op | 立即停工，24h 内修复 + 全量回归 | 一票否决本轮 |
| **P1** | 核心功能失效：八级 event 缺级、强杀续跑丢进度/重复扣费、幂等重放重复、五索引缺项、resume 跳过硬卡点、连续 N 批失败未暂停、attempts>2 未终态、静态护栏任一失效、import 成环、schema_version 不匹配却隐式迁移 | 本轮交付前清零（≤3 工作日） | 阻断本轮通过 |
| **P2** | 体验/非核心：报告格式、目录命名告警、日志可读性、alpha 降级措辞、best-effort 措辞、成本账展示 | 登记 backlog，下迭代 | 不阻断 |

### 风险与【待确认】

| # | 事项 | 影响 | 建议 |
|---|---|---|---|
| RK-1 | 拒收 10 条中 ⑤⑥⑧⑩ 是否均有实现锚点 | 无锚点则用例假绿 | 请确认；未实现者标 BLOCKED（不得静默 skip）并计 P1 |
| RK-2 | 五类幂等键中 bundle_version+content_sha256、request_id 是否落点 | 决定 TC-V2-01 能否跑满 100 次 | 缺落点显式登记，不伪造通过 |
| RK-3 | 连续失败阈值 N 默认值、FakeClock 7 天窗口语义未写死 | TC-V15-01/V7-01 参数不确定 | 主理人给定 N 与窗口口径 |
| RK-4 | alpha/vp9 yuva420p 降级 | QC 断言口径 | 标注不判 FAIL，真 alpha 挂【待真机】 |
| RK-5 | CP-09 WHERE env='LIVE' 而本轮 env 恒 DRY_RUN | 无 LIVE 样本 | 仅校验 SQL 结构 + env 隔离，数值判据登记【待真机】 |
| RK-6 | V14 / 6 类故障注入告警触达本轮不做 | 是否进 Go/No-Go 分母 | 明确不进本轮门禁分母，仅登记 OPEN |

---

## 附件 B：部署运维工程师（devops-engineer）产出原文

### 1. 环境分层与变量清单

三态 `ENV=DRY_RUN|GRAY|LIVE`，本轮只用 DRY_RUN；GRAY/LIVE 服务端写死拒绝。四层环境压缩为「1 台开发机 + 1 个 .venv + 1 个 A 库文件 + bundles/ 目录」。

| 变量 | 默认值 | 写方 | 用途 |
|---|---|---|---|
| ENV | DRY_RUN | 服务端写·客户端禁传 | 三态总闸 |
| PROVIDER_MODE | dry_run | 服务端写·客户端禁传 | registry.bind 启动一次装配 |
| PROVIDER_OVERRIDES | {} | 服务端写·客户端禁传 | 按 Port 覆盖 |
| DB_PATH | ./var/a_prod.db | 服务端写·客户端禁传 | 唯一 A 生产库 |
| BUNDLES_DIR | ./bundles | 服务端写·客户端禁传 | 不可变版本包根 + 单一 ACTIVE |
| CONSOLE_API_BASE | http://127.0.0.1:8765 | 服务端写·客户端禁传 | 恒 8765，console 本轮空包 |
| BACKEND_A_URL | http://127.0.0.1:8767 | 服务端写·客户端禁传 | A 进程地址 |
| CRON_EXPR | 0 * * * * | 服务端写·客户端禁传 | APScheduler 自动投产 |
| AUTO_PUBLISH_PAUSE_THRESHOLD | 3 | 服务端写·客户端禁传 | 连续 N 批失败暂停 |
| PROVIDER_FALLBACK | halt | 服务端写·客户端禁传 | real 不可用即 halt |
| ACTIVE_RETENTION_DAYS | 7 | 服务端写·客户端禁传 | 旧包保留 7 天 |
| DEBUG_ENDPOINTS | false | 服务端写·客户端禁传 | LIVE 关闭 debug |
| SCHEMA_VERSION_EXPECTED | 与 001_init.sql 一致 | 服务端写 | lifespan 校验 |

密钥注入：pydantic-settings BaseSettings 从进程环境 / 未入仓 .env 读取；`.env` 进 .gitignore、密钥不入库、不写入 manifest/CHECKSUMS/audit 明文。本轮零生成式模型 + real provider 未启用 ⇒ 不产生任何 LLM/外部 API Key。

### 2. requirements 5 层与 pyproject.toml

全部 `==` 精确锁版本；CI/本地一律不安装 gpu.txt。

| 文件 | 本轮实际安装内容 | 说明 |
|---|---|---|
| base.txt | pydantic==2.14.4、pydantic-settings==2.16.3 | 全进程 |
| web.txt | fastapi==0.165.0、uvicorn==0.54.0、websocket-client==1.9.2、requests==2.34.0 | 后两者本轮装但不激活 |
| worker.txt | APScheduler==3.11.3 | **本轮不引入 obsws-python**（只服务 B 侧 OBS；引入会把纯 A 侧 dry-run 绑上 OBS 依赖） |
| gpu.txt | 仅注释占位，零安装行 | 任何脚本不得 -r gpu.txt |
| dev.txt | pytest==9.2.0、ruff==0.17.6、httpx==0.29.0（建议补）、mypy、pip-licenses | mypy 本轮不作门禁 |

pyproject.toml：`[build-system] setuptools>=68`；`[project] requires-python=">=3.13"`、dependencies 只放 base 两项；`[tool.ruff] target-version="py313", line-length=100, select=["E","F","I","B"]`；`[tool.pytest.ini_options] testpaths=["tests"], addopts="-ra", markers=[...]`；`[tool.mypy] python_version="3.13", ignore_missing_imports=true, strict=false`。

### 3. CI 静态护栏

顺序：venv → 依赖 → ruff → pytest → guard；`on: [push, pull_request, workflow_dispatch]`、Python 3.13。工作区非 git 仓库 ⇒ ci.yml 本轮作为规格随码交付、纳入 git 后生效；本地等价入口 `scripts/guard_all.py`。

| 步 | 命令 | 门禁 |
|---|---|---|
| 1 | python -m venv .venv | 3.13 |
| 2 | pip install -r base -r web -r worker -r dev（无 gpu） | 安装零报错 |
| 3 | ruff check src tests | 0 error |
| 4 | pytest -m "not guard" | 全绿 |
| 5 | python scripts/guard_all.py | 7 条全 PASS |

7 条护栏接口 `check() -> list[Violation(file,line,msg)]`，非空即 FAIL：

| # | 函数 | 扫描范围 / 手段 | 违规判定 |
|---|---|---|---|
| 1 | guard_shared_core_purity | src/shared_core/** AST | 顶层模块 ∈ {content_factory,broadcast_director,console,fastapi,apscheduler,subprocess,torch,obsws} |
| 2 | guard_b_side_no_torch | src/broadcast_director/** | torch/flashhead/ming/tts/render/diffusers |
| 3 | guard_import_graph_acyclic | 全 src/** 静态 import 图 + Kahn | 有环；或分层方向被破 |
| 4 | guard_no_post_label_media_write (T-13) | bundle_builder.py build() AST + 全 src 文本 | 见下 |
| 5 | guard_identity_columns_not_null | 001_init.sql 正则 | 四列定义缺 NOT NULL |
| 6 | guard_no_ai_label_false_backfill | content_contract.py AST+文本 | 把 false 补成 1/true 而非 Rejected |
| 7 | guard_ascii_paths | src/config/requirements/deploy/scripts/tests/migrations 路径 | 非 ASCII |

T-13 三层：(a) PIPELINE_STEPS 有序常量，label 为最后一个 write_media，其后仅 read_only / fs_pointer，把 transcode/render 移到 label 之后即 FAIL；(b) 只读 finalize 白名单——AST 遍历 build() 中 write_implicit_label 调用之后所有 Call，func 名必须 ∈ {verify_label, sha256, write_checksums, chmod, json_dump_manifest, os_replace_pointer}，出现 subprocess/ffmpeg/open(...,'wb')/transcode/render/hashlib.md5 即 FAIL；(c) 全 src 文本零命中 `-map_metadata -1`、`-map_metadata`、`-fflags +bitexact`。运行时兜底：verify_label 比对 content_digest + CHECKSUMS 覆盖 sidecar。

import 图 DAG：AST 收集 Import/ImportFrom，点分模块映射回 src/ 规范路径，Kahn 拓扑，剩余节点即环；叠加分层方向断言（shared_core 出边仅自身或 stdlib；infra 不得反向指 content_factory；broadcast_director/console 本轮不得有任何项目内出边）。局限：动态 importlib 漏判，由 #1/#2 黑名单与 code review 兜底。

### 4. 本地运行与运维边界

| 脚本 | 职责 |
|---|---|
| bootstrap.sh | 建/复用 .venv、装 base+web+worker+dev（不装 gpu）、校验 ffmpeg/ffprobe |
| check_env.sh | 打印三态/端口/provider bind/ffmpeg/DB 唯一性 |
| run_content_factory.sh | ENV=DRY_RUN uvicorn src.content_factory.api:app --port 8767 |
| stop_a.sh | 优雅停机：SIGTERM→停 scheduler→等在途 run_stage 落 event→关 DB；禁 kill -9 |
| migrate.sh | 仅 DRY-RUN 维护窗口显式触发 |
| verify.sh | 一键验证：guard_all + pytest + /health + /ready + 1 批 20 条 →PUBLISHED + verify_bundle + CHECKSUMS |
| rollback_active.sh | 本轮唯一回退动作 |
| guard_all.py | 本地等价 CI 第 5 步 |

`/health` liveness（进程活即 200）；`/ready` readiness 逐探 db/ffmpeg/ffprobe/provider_bind/schema_version/active_bundle，任一 false→503；lifespan 顺序 db.connect+migrate(维护窗口)+check_schema_version → registry.bind → ready=True；schema_version 不匹配 fail-fast。PRAGMA 6 条；WAL 下禁 cp *.db；VACUUM/30 天 DELETE 仅维护窗口。

bundles/：版本目录写完 chmod 去写位、永不复用；CHECKSUMS 覆盖 clips 媒体+sidecar+contracts+manifest+indexes+label_verify_report，排除自身与 active_bundle.json；**ACTIVE 指针不得手改**，唯一写入口为同目录 tmp+fsync→read-copy-verify→一次 os.replace；DB 投影失败 projection_dirty=1 补偿、绝不回滚 FS；禁止对已存在 staging 直接 rmtree；旧包留 7 天、ref_count>0 不删。

日志：统一包络、每 batch 一个 trace_id 贯穿 job_stage_event/audit_event；stdout + 本地文件，不含密钥、不含媒体字节；本轮不接集中日志/APM。告警为 DRY-RUN 静默桩，只写 audit 流水不外发。dry-run 产物真实落盘、可哈希可读回，仅本机归档、不外发，标注「演练证据、不宣称 GB 45438-2025 合规交付」。

发布/回滚：本轮 No-Go、不 LIVE、无蓝绿/灰度/数据库变更发布编排。唯一可回退点是 FS 权威的 ACTIVE 指针：`rollback_active.sh` 触发条件 = verify_label/CHECKSUMS 复核失败或 ACTIVE 指向包不可读；步骤 = 校验上一版本 CHECKSUMS → 一次 os.replace 回指 → /ready + verify_bundle 复验；<1 分钟；旧包 7 天保留。

上线检查单（DRY-RUN 裁剪版）：前 check_env 全绿、.env 未入仓、未装 gpu/obsws、ffmpeg 在位、schema_version 匹配；中 run_content_factory 起后 /health=200 /ready 六项全 true、verify.sh 一键全绿；后 bundles/<version>/ 去写位、ACTIVE 仅一次 os.replace、无 staging 残留、日志含 trace_id 无密钥、rollback_active.sh 干跑可复验。

本轮不启用：supervisord/launchd、healthchecks.io、Alertmanager、四类业务探针外发、灰度/LIVE、备份、多直播间、console(8765)/B(8766) 进程、GPU 机、真 ExifTool/gtkit/验标 CLI、OBS/obsws、DyHub 8757、容器化/K8s/Compose。

### 5. 依赖冻结与供应链

THIRD_PARTY_NOTICES.md 记录包名 + == 版本 + 许可证 + PyPI 来源 + 分层 + 用途；由 pip-licenses 生成草稿；许可证仅备注、不作 CI 门禁。ffmpeg/ffprobe 9.0.2 作为 Homebrew 系统二进制单列，仅备注、不入 pip。

vendor/ 本轮不需要快照：T-14 针对 real 侧小众/停更现成件，本轮 real provider 未启用、一律 ProviderUnavailable、不安装这些包，无快照对象；所装均主流活跃 PyPI 包且已 == 锁版，由版本 pin + pip-licenses + pip freeze 覆盖。触发条件：一旦启用 real provider 或引入 T-14 名单件才做 vendor 快照。vendor/ 仅留空目录占位。

T-11 链接失效口径：不作门禁、不阻断 CI、CI 不抓外网 URL；以「包名 + 锁定版本 + PyPI 源 + 本地 pip freeze 快照」为权威证据，失效链接标注「【链接失效·以版本快照为准】+ 最后可访问日期」。

### 6. 风险与【待确认】

风险：① T-13 静态护栏对动态 import/字符串拼接 ffmpeg 参数可能漏判 → 黑名单 + verify_label digest 运行时兜底；② import 图仅识别静态 import → 分层方向断言与 code review 兜底；③ 工作区非 git 仓库，ci.yml 无法实跑 → scripts/guard_all.py 本地等价；④ web.txt 的 websocket-client/requests 装而不激活，护栏白名单需显式排除二者以免误判。

【待确认】：
1. 护栏 #5 的 IDENTITY_COLUMNS 四列具体列名需与 001_init.sql 对齐；未定则护栏只能断言通用形式。
2. dev.txt 是否补 httpx==0.29.0（实证已装）；建议补。
3. web.txt 的 websocket-client/requests 本轮「装但不激活」是否可接受；建议装而不激活以对齐铁律清单。

---

## 附件 C：主理人裁决 D-12～D-20（Phase 3 生效）

| # | 事项 | 裁决 | 理由 |
|---|---|---|---|
| D-12 | config/*.yaml 解析方式 | 采用 **YAML 1.2 的 JSON 子集**，代码用 `json.load()` 读取，不引入 PyYAML | 目录树要求 `.yaml` 文件名符合实施版 §2.1；JSON 是合法 YAML 1.2 子集，零额外依赖，符合「纯 Python 依赖」与 P-7 |
| D-13 | QA RK-1（拒收 10 条锚点） | **全部 10 条均有实现锚点**：①③④⑤⑥⑦⑧⑨ 在 `content_contract.validate_v2()`；② sha256 实文件比对在 `bundle_builder.verify_bundle_dir()`；⑩ implicit_label 读回校验在 `implicit_label.verify_label()` + `verify_bundle_dir()` 逐条复核。测试用例按此分落点，不标 BLOCKED | 已落代码可核对；避免用例假绿 |
| D-14 | QA RK-2（五类幂等键落点） | **五类键本轮在 A 库 `event_idem` 均可测**：batch_id→REQ/BND、stage→JOB、H(source\|dedup_id)→EVT、bundle_version+content_sha256→BND、request_id→REQ。`broadcast_event` 表仅留 DDL 不连接，EVT 用例验证重放语义，**不宣称播出事件已入库** | 保住 TC-V2-01 跑满 100 次，又不伪造 B 侧通过声明 |
| D-15 | QA RK-3（N 与 7 天窗口口径） | **N = 3**（`config/policy_config.yaml::auto_publish_pause_threshold`，config 注入不写代码常量）；FakeClock 7 天按 `window_floor_ms(production_window_hours=6)` 下取整；batch_id = H(trigger_source\|window_floor_ms\|template_ref\|room_id) | 给测试确定参数，同时不把常量写死在代码 |
| D-16 | QA RK-4（alpha 降级） | 标注【待真机验证】**不判 FAIL**；本轮分 profile 只校验参数与 QC 路径 | 与 D-7 一致 |
| D-17 | QA RK-5 / RK-6（CP-09 与 V14/告警） | 本轮 env 恒 DRY_RUN，CP-09 仅校验 SQL 结构与 env 隔离、不产生 P99 通过声明；V14 与告警触达/断网**不进本轮门禁分母**，登记 OPEN | 避免演练数据混入分母；不混淆 G0 未完成与 G1 通过 |
| D-18 | DevOps 待确认 1（四列名） | 冻结为 `actor` / `actor_role` / `actor_source` / `occurred_at`（`001_init.sql` 已落 DDL），护栏按此参数化 | 基线 §8.3 身份四列 |
| D-19 | DevOps 待确认 2（httpx） | **批准补 `httpx==0.29.0` 进 dev.txt** | 接口测试与 /ready 探针需要，本机已实证安装 |
| D-20 | DevOps 待确认 3（装而不激活） | **批准** web.txt 保留 websocket-client / requests「装但不激活」；护栏 G1/G2 白名单显式排除二者；DB_PATH 以已落盘的 `config/policy_config.yaml::data/content_factory_a.db` 为准（可由进程环境变量白名单覆盖） | 对齐实施版 §2.4 铁律清单，不为极简破坏定版口径 |
