# 内容工厂 MVP 开发 · 决策记录（decisions.md）

> 对应实施版 §7.2 S0.1.a「决策记录冻结」。本轮仅本地开发与 DRY-RUN，不含 LIVE 上线签核。
> 日期：2026-11-27｜主理人：首席交付架构师｜依据：`系统AB_设计基线V2_全无人预设切片直播.md`（唯一现行产品基线）+ `系统AB_技术架构设计与任务拆分_V2实施版.md` V1.2

---

## 1. 用户本轮四项裁决（Phase 0 已确认）

| # | 决策点 | 终值 |
|---|---|---|
| U-A | 本轮「先规划再动手」的动手边界 | 规划 + 内容工厂 MVP 代码（同一轮交付方案与可运行代码/单测） |
| U-B | 内容工厂首版范围 | 八级 Job 全链路闭环：S1 契约地基 + S2 编排幂等 + S3 合规/隐式标识 + S5 打包 + S10 扩容矩阵/自动投产 |
| U-C | 代码基线与依赖 | 按 V1.2 纯英文目录树从零新建；V1 原型 `dh_lab/` 只作参考；允许纯 Python 依赖；ffmpeg 真调；ExifTool/GPU/TTS/渲染走 provider 抽象 |
| U-D | 合规口径 | §20 的 21 项按 §0.4 默认基线全部通过；本轮仅本地开发/DRY-RUN，不接真实平台、不 LIVE；R-1 平台规则冲突维持「已知并接受」；Go 条件第 0 条签核留作上线前单独动作 |

## 2. §20 的 21 项待确认：按默认基线通过

用户裁决 U-D 明确「按 §0.4 默认基线全部通过」，此处逐项留痕，**不重开复议**：

| 编号 | 默认基线（生效值） | 编号 | 默认基线（生效值） |
|---|---|---|---|
| 1 | 全无人 7×24、预设 100%、单一运行形态、不引入值守态 | 12 | shared-core + A/B 两进程 + 单一壳；不合并、不引入 Celery/K8s |
| 2 | 抖音带货、知情接受风险、双层标识 + 平台声明全做 | 13 | intent/role/topic 显式字段为运行时真值；intent_taxonomy 单一映射源 |
| 3 | 播出侧严格只读片库（P-8） | 14 | 不可变版本目录 + 单一 ACTIVE + 7 天保留 |
| 4 | 全规则化扩容，不引入生成式模型（U-5） | 15 | 本期不做备份；举证 best-effort |
| 5 | APScheduler 定时投产 + 投产前审核门 | 16 | 告警现成件优先（supervisord/launchd + healthchecks.io + Alertmanager） |
| 6 | 起步 200 条 + 日更轮换；每片日重复约 54 次为已知风险 | 17 | `N_max = 16524 / T_success`，显式 `C=1`；`T_success≤82s` 可承诺 |
| 7 | 紧急制动终态 = 安全态画面、不停播 | 18 | FlashHead≤7000MB / TTS Q8≤2500MB；物理硬顶 <8GB |
| 8 | 25fps + `loudnorm=I=-16:TP=-1.5:LRA=11`；两 profile | 19 | 720 未过：halt → 换云卡/API → 重定日更承诺 |
| 9 | 接受契约 1.0→2.0 breaking change + 双写兼容 + importer | 20 | 授权撤销 hard_offline；弹幕日志按采纳/播放事件 + 昵称脱敏 |
| 10 | 存量 30fps 标 `legacy-v1-30fps`；禁新产、禁跨 spec 拼接 | 21 | 8s/条作为容量计算常量入库 |
| 11 | 本期不做多直播间，仅预留 `room_id="default"` | | |

U-1～U-11（基线 §0.7 用户已拍板 11 项）维持冻结，不再复议。

## 3. 主理人裁决 D-1～D-7（Phase 1 → Phase 2 生效）

| # | 冲突/待裁决点 | 裁决 | 理由 |
|---|---|---|---|
| D-1 | 实施版 §7.5 / §8.2 建议「S1 契约地基试点」vs 用户裁决「八级 Job 全链路闭环」 | 以用户裁决为准：S1 不单独试点，作为全链路第一段 | 文档试点建议是默认推荐而非冻结约束 |
| D-2 | 五索引口径二选一（基线 §7.2 `by_keyword/by_intent/by_kind/by_role/by_intent_role` vs 实施版 §6.5 `by_intent/by_role/by_topic/by_intent_role/by_clip_id`） | 主索引按实施版 §6.5，另保留基线 §7.2 的 `by_keyword`/`by_kind` 作兼容派生索引，共 7 个索引 | 实施版是工程落地口径且显式 intent/role/topic 为运行时真值；基线是唯一现行产品基线，不得丢其索引。两者均为 manifest 派生视图，不引入新组件、不违 P-7 |
| D-3 | 增补 `shared_core/provider_ports.py` 与 `content_factory/providers/{registry,dry_run,real}.py` | 批准 | 属 V1.2 目录树的落地展开：不新增顶层包、不改依赖方向、不改三库/接口/契约口径 |
| D-4 | 本轮只实例化 A 生产库 + schema_version | 批准 | 符合「优先内容工厂、仅本地 DRY-RUN」边界；`001_init.sql` 仍完整落 21 表 DDL，B 库/监控库仅留 DDL 不建连接，三库不共享 DB 文件约束未破 |
| D-5 | v1→v2 importer 深度（产品策略师列 P1、架构师列核心接口） | 本轮实现最小可用 importer：物化 intent/role/topic + 拒收硬条件 + MAJOR>2 无 validator 整包拒收；完整兼容矩阵（legacy 归类、双写兼容期）留后续 | 保住 V13（物化率 100%）与 V4（拒收），又不过度扩张本轮范围 |
| D-6 | dry-run 产物真值级别 | 必须真实落盘、可哈希、可读回；禁止纯 no-op | 保住 V5/V10/V11 的 dry-run 可判定性，符合架构师「零契约环节缺失」论证 |
| D-7 | ffmpeg 真调能力 | 两 profile 归一化真调，作为 DRY-RUN 唯一真实媒体锚点 | 本机 ffmpeg 9.0.2 已实证支持 loudnorm / libx264 / libvpx-vp9 |

## 4. 主理人裁决 D-8～D-11（Phase 2 数据建模冲突）

| # | 数据建模工程师提出的口径冲突 | 裁决 | 理由 |
|---|---|---|---|
| D-8 | `job_stage_event` 冻结口径同时要求 `idem_key PK = H(job_id\|stage\|attempt)` 与 `UNIQUE(job_id,stage,attempt,event_type)`；严格按前者则同 stage 只能 1 行，两约束互斥 | **批准默认方案**：物理 PK `idem_key = H(job_id\|stage\|attempt\|event_type)`，另设 `stage_idem_key = H(job_id\|stage\|attempt)` 承载阶段级幂等决策并与 `event_idem.JOB` 对齐 | 同时保留「enter/success/fail/skip 多事件留痕」与「阶段级幂等」两条冻结约束，且不新增第 22 表。字面口径会导致留痕能力丢失，故不采纳 |
| D-9 | `audit_event` 27 列计数：基线 §8.3 列 25 具名列 + env/action_kind = 27，未计 `audit_id` PK | **批准默认方案**：27 列 = 25 具名列 + `audit_id`(AUTOINCREMENT PK) + `elapsed_ms`（三量口径，与 latency_ms 同源同值）；`e2e_ms` 不入库 | 基线明确 `elapsed_ms` 同源同值仅面板、`e2e_ms` 前端观测不参与 SLA；这样既凑齐 27 列又不多加语义字段 |
| D-10 | `alert_event` 双 TRIGGER 禁 DELETE 与「30 天清理」冲突 | **批准默认方案**：严格保留双 TRIGGER；清理走维护窗口单事务 `DROP TRIGGER → DELETE WHERE occurred_at<cutoff → CREATE TRIGGER`（与 VACUUM 同窗口，不在业务路径） | append-only 是冻结红线，不得为清理放宽；本轮 A 库不建该表（@LIB M），无运行期冲突 |
| D-11 | 是否追加 `qc_result`/`expansion_matrix`/`hash_archive` 兼容视图 | **批准默认方案**：不追加 CREATE VIEW，`001_init.sql` 只按基线 §8.1 冻结的 21 表名落表；代码层用常量映射别名 | P-7 不过度设计；避免把「派生视图」误当第二事实源。代码内部统一使用 `qc_review`/`ref_data_registry`+`intent_taxonomy`/`clip_hash_archive` |

## 5. 环境实证（2026-11-27 本机核查，非推断）

| 项 | 实测结果 | 对方案的影响 |
|---|---|---|
| 工作区 | `/Users/marvin/Documents/liveHub` 仅 `docs/` 11 份文档，代码 0 行；非 git 仓库 | 从零新建 V2 目录树 |
| V1 原型 | `dh_lab/` 在 `/Users/marvin/Workbuddy/2026-11-26-17-34-27/dh_lab`，22 个 .py，母题为「真人可接管 + 在线生成」 | 与 V2.0 不等价，仅作参考，不复制整体改造 |
| Python | 3.13.12；独立 `.venv` 已建于 `/Users/marvin/Documents/liveHub/.venv` | 与 V1 原型 venv 隔离 |
| 依赖 | fastapi 0.165.0 / uvicorn 0.54.0 / pydantic 2.14.4 / pydantic-settings 2.16.3 / APScheduler 3.11.3 / pytest 9.2.0 / httpx 0.29.0 / ruff 0.17.6 已安装；pip 索引可达 | 满足纯 Python 依赖口径 |
| ffmpeg | 9.0.2；`loudnorm`、`libx264`、`libvpx-vp9` 均可用 | 归一化真调可行 |
| bake/h264 真调 | lavfi 生成 8.000s / 25fps / 200 帧 / H.264 + AAC 48k + loudnorm，ffprobe 复核通过 | 本轮默认 profile，DRY-RUN 真实媒体锚点成立 |
| alpha/vp9 真调 | 可生成 VP9 WebM，但 `-pix_fmt yuva420p` 在无 alpha 源的 lavfi 输入下被降为 `yuv420p` | 本轮 alpha 仅做分 profile 参数与 QC 校验；真 alpha 通道标【待真机验证】，不阻塞主链路 |
| exiftool | **缺失** | 真实 XMP uuid box 写入、gtkit/aigc 音轨、真验标 CLI 全部走 provider 的 real 桩，标【待真机验证】 |
| GPU / torch | 无 | 720 真规压测、`T_success≤82s`、日更 ≥200 条真数全部标【待真机验证】，本轮不承诺 |

## 6. 上线前置状态（不得混淆）

- **本轮 U-D 是「开发授权」，不是「上线授权」**。本轮不含 LIVE；基线 §12.7 的上线前置条件按 U-D 已裁剪出本轮，属上线阶段单独动作。
- 当前状态维持 **No-Go**。R-1 是「已知并接受」，**不是「已解决」**；任何把本设计表述为「已合规」的说法均不成立。
- dry-run sidecar 只是演练证据，**不宣称符合 GB 45438-2025**；真实容器写入与转码后 read-back 需装 ExifTool / 验标工具后另行举证。
- 本期不做备份，`audit_event` 举证能力为 **best-effort**（在 DB 完好期间），R-8（RPO = 全量丢失）已接受。

## 7. 主理人裁决 D-21（Phase 4 收尾：`/ready` 规格偏差与假绿探针）

| # | 事项 | 裁决 | 理由 |
|---|---|---|---|
| D-21 | DevOps 观察到 `src/infra/monitor.py` 的 `checks["ready"]` 六项与 `phase3_raw.md` 附件 B 运维边界所写「db/ffmpeg/ffprobe/provider_bind/schema_version/active_bundle，任一 false→503」不一致：实现以 `ai_label` 替代 `active_bundle`，且 `ai_label` 原为**硬编码 `True`** | **维持六项结构，同时修订规格口径**：① `active_bundle` 保留在 `checks` 中作为**观测项**，明确不进 readiness 硬条件；② 第六项 `ai_label` 改为**真实探测** `_ai_label_contract_intact()`（读 `config/unified_spec.yaml`，校验 `schema_version=2.0.0`、附录 E 七要素齐、`implicit_label_fields` 存在），移除硬编码 `True` 的假绿 | ① 全新 A 库冷启动时不存在 ACTIVE bundle，若纳入硬条件则 `/ready` 恒 503，与「先投产、后产出 ACTIVE」的启动顺序形成死锁；`/api/status` 已提供 `active_bundle` 观测字段，且 D-17 要求不把演练数据混入门禁分母。② `ai_label` 恒真是假绿：护栏 G6 只查源码文本，不证明 UNIFIED_SPEC 真的声明了七要素；改为真实探测后，配置缺失/篡改会真实触发 503。`phase3_raw.md:259` 与 `:267` 的「/ready 六项」口径以本裁决为准修订。 |

主理人独立复跑（非成员自报）：`ruff check src` 全绿；`scripts/guard_all.py` 7 条护栏全 PASS 且 7/7 违规样例 DETECTED；`bash -n` 7 个 `.sh` 全 OK；`pytest -q` **23 passed / 0 skipped**（成员报告中的「3 passed / 2 skipped」与实测不符，以实测为准）；`smoke_api_scheduler.py` 9 项全过，`/ready` 修复后仍为 `ready=True`。

> 该 23 例是当时的快照（仓库仅收集到 `tests/guard`）；`test-core` 交付后全量套件增至 142 passed / 2 skipped，见第 8 节。

## 8. 主理人裁决 D-22～D-24（Phase 4：测试成员回报的实现不一致）

来源：`test-core` 交付前半用例时附的三项「实现不一致 / 待确认」。均由主理人读实现与规格原文后裁决，`src/shared_core/content_contract.py` 的修复由主理人落地。

| # | 事项 | 裁决 | 理由 |
|---|---|---|---|
| D-22 | `migrate_v1_to_v2()` 标注 `-> dict \| Rejected`，实际 `return validate_v2(out)` 返回 `Validated` dataclass；规格 §2 模块边界表与 §5.2 接口表均写 `→ ContractV2`（dict），按规格当 dict 取键会 `AttributeError` | **判为实现缺陷，已修**：先跑 `validate_v2` 作门禁，仅 `Rejected` 透出，成功返回 `out`（dict）。签名现名副其实 | 生产代码无调用方（全仓仅测试与自身错误文案引用），改动不外溢；仍保留「legacy 不得静默洗白」的门禁语义。规格两处口径一致，无需改规格 |
| D-23 | `validate_v2()` 的 `media.sha256` 只查 `isinstance(str)` + `len==64`，错误消息却声称 "64-char hex digest"，`'z'*64` 仍 `Validated`；另外 `media.implicit_label.content_digest` 与 `media.sha256` 不一致时也不拒收 | **拆分裁决**：① 补 64 位十六进制字符校验（已修）；② `content_digest ↔ sha256` 实值一致性**不进契约层**，维持 D-13 分层 | ① 明确的实现与错误消息不符，且测试基线合同用的是合法 hex，修复不破坏既有用例。② 实值一致性的语义是「打标后媒体是否被改动」，已由 `implicit_label.assert_label_fields()` 与 `bundle_builder.verify_bundle_dir()` 承担；纯逻辑层重复判断既丢语义，也会把构造期占位 digest 误判为篡改。契约层只管结构与格式，V4 ⑩ 的读回校验仍归验标层 |
| D-24 | `compliance_guard.py:81` 丢弃 `_number_mismatch()` 已构造的子规则名（`unknown_product` / `number_not_in_product_db` / `free_text_number`），`matched_rule` 输出 `product_number_consistency:<命中值>` | **不改，维持现状**，记为设计取舍 | 规格 §5.2 只要求「命中 → `passed=False` + `matched_rule`」，未规定格式。命中值（哪个 pid / 哪个数字）比内部子规则名更利于排查；改成 `hit[1]` 需同步改 3 条已通过的断言，收益仅是可读性。若后续确需区分子规则，应新增字段（如 `matched_detail`），不替换现有语义 |

**主理人独立复跑（D-22/D-23 修复后）**：`ruff check src tests scripts` All checks passed；`pytest -q` **142 passed / 2 skipped**（两条 skip 为 RV-01 真 XMP 验标、RV-04 720 真规 GPU 压测，均标 `real_verify` 且写明原因，未伪装通过）；`guard_all.py` ALL PASS；`smoke_pipeline.py --count 2`、`smoke_resume.py --count 3`、`smoke_api_scheduler.py` 全部 exit 0。

**当时缺口（已闭合，保留留痕）**：`test-flow` 首轮负责的 `tests/integration|label_verify|fault_injection` 三个目录仍只有 `__init__.py`，无产出、无完成通知；重建团队后由 `test-flow-retry` 交付 3 个文件、20 例（17 passed / 3 skipped），V3/V5/V7/V8/V9/V10/V11/V12/V15 的 pytest 级举证闭合。

## 9. 主理人裁决 D-25（Phase 4 验收冲刺：V15 暂停/恢复门失效）

| # | 事项 | 裁决 | 理由 |
|---|---|---|---|
| D-25 | `test-flow-retry` 报 `src/content_factory/production_scheduler.py` V15 缺陷：`cron_job()` 第 71 行先 `dispatch_batch` 插入一条 `state=RUNNING` 的新 `content_batch`，而第 83 行 `fails = _consecutive_failures(conn)+1` 从最新行倒序数连续 FAILED、遇非 FAILED 即 break，被这条刚写入的 RUNNING 截断 → 实测 3 次连败 `fails=1/1/2`，恒 <3，`paused` flag 永不置位、`audit_event` 零行告警；暂停实际靠 `is_paused()` 的 DB 派生计数兜底。更严重的是 `resume_scheduler()` 只清 `self.paused`，DB 里历史 FAILED 行仍在，`is_paused()` 依旧 True，`cron_job` 继续 skip，无法产生清零计数的成功批 → **暂停后无法显式恢复** | **判为真实缺陷，已修**：门控真值改为调度器显式状态 `_failure_streak`（内存计数）；`cron_job` 成功清 0、失败 +1、达阈值置 `paused=True` 并 emit 一次 `auto_publish_pause`；`is_paused()` 只看显式 `paused`；`resume_scheduler()` 同时清 flag 与 streak；`_consecutive_failures()` 保留为观测辅助，并写进 skip 返回的 `db_consecutive_failures` 供排查对照 | 根因是「用会被自身写入改变的表状态推导门控状态」。两条症状同源：计数被新行截断、恢复无法改写历史行。状态显式化后，`resume_scheduler()` 才可能是唯一且确定生效的恢复入口。`content_batch.consecutive_failures` 列仍逐批留痕（1/2/3），审计不丢 |

**主理人独立实跑（非成员自报）**：新增 `scripts/smoke_pause_gate.py`，退出码 0；`ruff check src scripts/smoke_pause_gate.py` All checks passed；CI 增补 Step 9。

| # | 事项 | 裁决 | 理由 |
|---|---|---|---|
| D-26 | D-25 修复后 `paused` / `_failure_streak` 仍在内存，进程重启会丢失，重启可能变成隐式解除暂停 | **已修**：暂停与显式恢复各写一条 append-only `audit_event`（`auto_publish_pause` / `auto_publish_resume`，`result='restore'`）；`__post_init__` 只在构造时读最后一条事件恢复 `paused`，并用 pause 事件的 `subject_id` 精确回查该批 `consecutive_failures` 恢复 streak。运行期门控仍是内存显式状态 | 否决两个备选：① 新增 `scheduler_state` 表——D-8/D-11 已冻结 21 表、不加视图；② 每次 cron 从表推导门控——正是 D-25 的根因。用现有 append-only 事件流既不动 DDL，又让「重启不隐式 resume」「恢复后重启保持恢复」两条语义可判定。多 Worker 内存态不同步属本轮范围外 |

**D-26 独立实跑**：`smoke_pause_gate.py` 扩为六步，全过——3 连败暂停 + audit 1 行 → 不自动恢复 → 模拟重启仍暂停且 streak 精确恢复为 3 → 显式 resume 后真实投产 `published=2` → 二次重启保持恢复并继续投产 → 成功清 streak 后单次失败不暂停。`pytest -q` 159 passed / 5 skipped（未改挂既有用例）、`ruff check src tests scripts` 全绿、7 护栏 ALL PASS、四个冒烟全过、`bash -n` 7 个 sh 全 OK。

**过程中修掉的一处自身缺陷**：首版 `__post_init__` 按 `ORDER BY created_at_ms DESC, batch_id DESC` 取最新批，`FakeClock` 下所有批 `created_at_ms` 相同、`batch_id` 是哈希而非时间序，streak 误恢复为 2。改为按 pause 事件的 `subject_id` 精确回查；`_consecutive_failures()` 的观测排序同步改用 `rowid`（插入序）。
