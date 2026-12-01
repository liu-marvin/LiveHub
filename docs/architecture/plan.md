# liveHub 数字人直播 —— 落地实施计划（plan.md）

> **For agentic workers:** 本计划按阶段组织，每个任务标 `spec`（引用 architecture/ 子文档章节）与 `验收`（可核对判据）。执行前先读 `00_口径与边界基线.md`。
> 生成日期：2026-11-29
> 对接方式：由用户确认后用 superpowers:subagent-driven-development（推荐，逐任务独立评审）或 executing-plans（本会话内联）逐任务执行。

**Goal:** 把 liveHub 从 V1 原型（dh_lab/）落地为 V2.0 契约驱动、可灰度上线的数字人直播系统，并纳入 11-28 新增的生成/模式切换/推流正式范围。

**Architecture:** 三库隔离 + ContentContract v2 + 不可变版本资源包 + 单一 FS ACTIVE 指针；壳 8765 转发 A 8767 / B 8766；只有推理层吃 GPU，其余跑 CPU。开发期 4060、生产期云 4090 只换 `InferenceBackend` 实现。

**Tech Stack:** Python 3.13.12 + FastAPI + SQLite(WAL) + APScheduler + obsws-python + ffmpeg + DyHub(Node/TS)；前端原生 HTML/JS。

**Spec:** `00_口径与边界基线.md` · `01_需求说明.md` · `02_接口契约.md` · `03_数据库表结构.md` · `04_UI与编码规范.md` · `05_边界与决断.md`；原始依据 `系统AB_技术架构设计与任务拆分_V2实施版.md` §7、`功能架构差异报告.md` §8。

## Global Constraints（逐任务隐含遵守）

- 对外排期以 **85–107 人天**（§14 折减后）为准；WBS 逐项 118.5 人天，S0.1.c 复核折减假设，不对外报 118.5。
- 目录名纯英文（G7：`^[A-Za-z0-9_]+$`）；OBS.app 因空格目录名移到项目外 `~/.local/share/liveHub-vendor/`。
- 依赖铁律 §P-1：`shared_core` 不依赖 A/B/console；B 侧禁 import torch；许可证仅备注不作门禁。
- 时间口径：`latency_ms` 用 `time.monotonic_ns()`（CP-09 唯一口径）；`audit_id` 自增为时序真值，不按 `occurred_at` 排序。
- 错误双判定：HTTP 2xx **且** `code==0` 才算成功；统一包络 `{code,message,data,trace_id,ts}`。
- 本期不做 DB 备份；举证为 best-effort；禁止 `cp *.db`（WAL）；禁止线上 VACUUM（仅维护窗口手工）。
- 打标顺序铁律：`渲染→转码→打标→验标→CHECKSUMS→打包`（T-13）；打标后清元数据 / 改 MD5 去重 = CI FAIL。
- 紧急制动当前口径：**SAFE 终态**（不停播/不黑屏/含 AI 标识），CP-09 P99(latency_ms)≤1s、50 样本零容忍、`env='LIVE'`；200ms 是 watchdog 回执阈值；V1.1 的 HUMAN 态/真人 Scene/200ms 切真人是历史口径（见 05）。
- 合规（Go 条件第 0 条、RV-01~20、GB 45438-2025 宣称）本轮降级为备注，不作阻塞；不伪造 LIVE 行。

## Review Focus（spec 未显式覆盖、但最易咬人的输入/边界，各任务测试须钉住）

1. `/api/event` 的 `source` 与 `upstream_event_id|event_id` 二选一：皆空 400、都传且不等 409、服务端绝不 fallback uuid → S2.2.b 四类边界用例。
2. manifest `media` 字符串 vs dict 双形态 + 目录穿越/绝对路径拒绝（P0 推流缺陷 D1）→ S-P0 单测。
3. AI 标识被隐藏/被清元数据：100 次隐藏=0 成功、转码混剪后 read-back 仍在 → S3.2/S11.2.b。
4. 幂等重放：100 次重放零重复、replay 返回首次 decision 且不重新调度 → S2.2.a。
5. NTP 回拨不得产生负 latency；DB 投影失败不得回滚 FS → S2.3.a / S5.4.b。
6. DyHub Cookie 失效/断连、OBS 断连、ffmpeg 退出、断网——任一异常不黑屏不停播 → S8 / 05 异常分支表。

---

## 阶段 S0：决策门（0.5 人天，关键路径起点）

**Files:** `docs/decisions.md`、`THIRD_PARTY_NOTICES.md`、`docs/label_compliance.md`、`docs/schedule_baseline.md`、`pyproject.toml`、`requirements/*.txt`、`package.json`、`.github/workflows/ci.yml`
**Spec:** 05 §关键决断 · 04 §配置凭据 · 实施版 §7.2 S0

- [ ] **T0.1** 拍板 21 项待确认 + 第 0 条合规风险接受签核（标注"已知并接受"，非"设计合规"）。验收：`docs/decisions.md` 冻结、有签字。
- [ ] **T0.2** `pip-licenses` 冻结依赖版本与来源清单；记录 ffmpeg/OBS 子进程/WS 集成方式；vendor §1.9.6 十个轮子 + 锁定版本（star 极低/停更件源码快照进仓，T-14）。验收：全新 venv 一次装成；ExifTool 可写 MP4 XMP。
- [ ] **T0.3** CI 四条静态护栏：禁 B 侧 import torch / 禁循环依赖 / 身份四列 NOT NULL 断言 / 禁打标后清元数据（T-13）。验收：故意违规即 FAIL。
- [ ] **T0.4** 复核 §14 折减假设（并行度/复用率），确认 85–107 人天唯一口径；法务复核 GB 45438-2025 附录 E 与数字水印结论。验收：`docs/schedule_baseline.md` 人天唯一；`docs/label_compliance.md` 有书面结论。

**Gate:** 开工检查单（实施版 §8.2）全满足。

## 阶段 S1：契约地基（10 人天，关键路径）

**Files:** `src/shared_core/unified_spec.py`、`normalize.py`、`content_contract.py`、`contract_v2/`、`migrations/001_init.sql`、`config/intent_taxonomy.json`、`config/ref_data_registry.json`
**Spec:** 03 §ContentContract v2 / §21表 · 02 §内部接口 · 实施版 §7.2 S1

- [ ] **T1.1** 抽 `UNIFIED_SPEC` 常量（25fps、loudnorm、两 profile、隐式标识字段）→ `normalize.py` 统一 ffmpeg 参数。验收：两 profile 可枚举；同一输入全链路参数唯一。
- [ ] **T1.2** 落契约 v2 schema：`schema_version/spec_profile/semantic.intent/role/topic/ref_versions_json/media.sha256/review_mark/implicit_label`；1.0→2.0 兼容矩阵 + validator registry。验收：`ai_label_required=false`、sha256 不符、fps<24、seam<350ms **拒收**（对着 `01_需求说明.md` 拒收硬条件逐条写测试）。
- [ ] **T1.3** importer 从 `response_key` 前缀物化 intent/role/topic（role 五值）。验收：物化率 100%。
- [ ] **T1.4** 21 表 DDL + PRAGMA(WAL/foreign_keys/busy_timeout) + 索引 + 双 TRIGGER + schema_version + 身份四列 NOT NULL + env/action_kind/channel。验收：三库建表成功；UPDATE/DELETE 被拒（对齐 03 §硬约束）。
- [ ] **T1.5** `intent_taxonomy` 唯一映射源 + `ref_data_registry` 7 类资产版本 + 话术模板/变量槽/表达变体组 + 合规词库。验收：映射无二义、版本可追溯。

**Gate:** v1→v2 importer 跑通、字段完整率 100%（原型见 `prototypes/content_contract_v2.py`，已验证拒收分支）。

## 阶段 S2：持久化与幂等（12 人天，关键路径）

**Files:** `src/content_factory/job_orchestrator.py`、`src/infra/idem.py`、`timebase.py`、`db.py`、`src/shared_core/policy_config.py`、`src/broadcast_director/api.py`
**Spec:** 03 §时间基准/§硬约束 · 02 §通用约定/§event红线 · 实施版 §7.2 S2

- [ ] **T2.1** 八级 Job 状态机 + batch_id 登记。验收：强杀重启从 stage 续跑，attempt≤2。
- [ ] **T2.2** 五类幂等键统一登记 + event_idem；`/event` 红线校验（皆空 400 / 不等 409 / 不 fallback uuid）。验收：100 次重放零重复；四类边界用例全过（Review Focus #1）。
- [ ] **T2.3** 单调钟/墙钟分离 + audit_id 时序。验收：NTP 回拨模拟不出负 latency（Review Focus #5）。
- [ ] **T2.4** 幂等 migration + 启动版本校验（仅 DRY-RUN 窗口执行 DDL）。验收：重复执行无副作用。
- [ ] **T2.5** PolicyConfig 参数层 append 新版本，热更新不重置运行时状态；VACUUM 策略写 runbook。验收：热更新后 cooldown 不清零；线上无 VACUUM 调度。

## 阶段 S3：离线合规与紧急制动（13 人天，关键路径，必须先于 S10）

**Files:** `src/shared_core/compliance_guard.py`、`src/content_factory/bundle_builder.py`、`implicit_label.py`、`src/broadcast_director/obs_client.py`、`compliance_gate.py`、`safe_scene.py`
**Spec:** 01 §验收 · 05 §决断/§异常 · 04 §代码规范 · 实施版 §7.2 S3、§8 T-10/T-13

- [ ] **T3.1** `compliance_check()` 三类规则 + 无跳过路径 + 审核标记写 manifest。验收：未审切片零入库。
- [ ] **T3.2** 隐式标识现成件组合（cntc260 → ExifTool XMP uuid → gtkit/aigc 音轨 → C2PA 仅国际补充）；打标固定流水线最后一步；dsh-ai-label-verify 逐条验标入 CHECKSUMS。验收：100% 抽样合规、转码混剪后 read-back 仍在（Review Focus #3）。
- [ ] **T3.3** 用 `obsws-python` 替换半自研 ObsV5Client（完整 v5 握手+鉴权）；ComplianceGate 状态机 `AI_LIVE/EMERGENCY_STOP/SAFE` + 双 client 白名单（Scheduler 无 OBS 写权限）；watchdog ≤200ms 强制硬切安全态。验收：**真连 OBS 成功**（非 dry-run）；CP-09 P99≤1s 可测、`env='LIVE'`。
- [ ] **T3.4** 安全态画面（含 AI 标识）+ 周期自检 + `/api/recover`；双时间戳打点 + audit_event（takeover + action_kind）。验收：100 次隐藏=0；不黑屏。

## 阶段 S4：组合功能修复（5 人天）

**Files:** `src/shared_core/dispatch_index.py`、`src/broadcast_director/context_policy.py`
**Spec:** 03 · 实施版 §7.2 S4

- [ ] **T4.1** role 五值物化 + 五索引（by_intent/by_role/by_topic/by_intent_role/by_clip_id）。验收：五索引非空。
- [ ] **T4.2** 修复 `_pick_composed()` 退化 single；语气连贯预设组 + 缺值边界（索引整体缺 role 拒收 / 单切片缺 role 物化 single+告警）。验收：**240 表达复现 ≥200 种**。

## 阶段 S5：原子热加载（12 人天，关键路径）

**Files:** `src/content_factory/bundle_builder.py`、`src/shared_core/dispatch_index.py`、`src/infra/db.py`
**Spec:** 03 §唯一流转通道 · 05 §决断(FS权威) · 实施版 §7.2 S5

- [ ] **T5.1** 不可变版本目录 + CHECKSUMS 覆盖媒体 + verify + 单一 `os.replace` 切 ACTIVE + read-copy-verify。验收：媒体篡改可检出；replace 瞬间读错配=0。
- [ ] **T5.2** 审核标记/隐式标识逐条复核 + 未审包整包拒收。验收：未打标包拒收。
- [ ] **T5.3** 引用计数延迟删除（retained_until 7 天）+ prev_version 一键回退。验收：在播包不删、回退可用。
- [ ] **T5.4** FS 唯一权威 + DB 投影 projection_dirty 后台补偿，**绝不回滚 FS**。验收：DB 失败注入后 FS 不变（Review Focus #5）。

## 阶段 S6：离线压测门禁（7 人天）

**Files:** `scripts/bench_payload_flashhead.py`、`bench_payload_mingtts.py`、`src/content_factory/bench_gate.py`、`reports/perf_720.md`
**Spec:** 01 §非功能 · 实施版 §7.2 S6、§8 T-3

- [ ] **T6.1** 补两处真推理占位（`run_one_step()` / `synthesize()`）+ 删实时 FPS/RTF 门禁。验收：非占位、显存读数真实。
- [ ] **T6.2** 720×1280/25fps + bake/alpha 真规复测（512/256 仅脚手架不作放行依据）。验收：FlashHead≤7000MB、TTS Q8≤2500MB。
- [ ] **T6.3** Mac 24h 稳定性 + C=1 显式标注 + T_success≤82s 真数。验收：日更 ≥200 条有真数支撑；不过线则换后端并重定承诺。

## 阶段 S7：可观测与守护（8 人天，与 S6 并行）

**Files:** `deploy/supervisord.conf`、`deploy/launchd/*.plist`、`deploy/alertmanager.yml`、`src/infra/monitor.py`、`alerter.py`、`src/console/shell.py`
**Spec:** 03 §alert_event · 05 §异常 · 实施版 §7.2 S7

- [ ] **T7.1** 六进程守护 + 开机自启；healthchecks.io 死人开关 + Alertmanager grouping/inhibition/route（断网靠心跳消失判定）。验收：杀进程自动拉起；断网时外部判定生效。
- [ ] **T7.2** 四类业务探针（含"切换失败"）+ alert_event 触达流水 + `/api/alerts` 薄封装 + debug 端点（LIVE 关闭）。验收：四类均有指标。
- [ ] **T7.3** 6 类故障注入（含断网/上行中断）≤2 分钟触达、双口径举证。验收：B-core/壳停机仍告警（Review Focus #6）。

## 阶段 S8：降级与主备（6 人天）

**Files:** `src/broadcast_director/event_adapter.py`、`scheduler.py`、`vendor/danmaku_reader/`
**Spec:** 02 §event_adapter · 05 §异常 · 实施版 §7.2 S8

- [ ] **T8.1** DyHub→LiveTap 主备 + Cookie 失效告警 + 游客态；复用 cyber-xiaoya-danmaku 归一化层 + 第三备胎。验收：主挂切备无丢事件；100 次重放零重复。
- [ ] **T8.2** 通用无画面兜底（末帧→过场片→基线循环→安全态）+ 断网切本地安全态（不等人工、不停机）。验收：6 类注入不黑屏（Review Focus #6）。

## 阶段 S9：授权与审计（6 人天，与 S8 并行）

**Files:** `src/content_factory/license_ledger.py`、`src/infra/db.py`、`src/console/shell.py`
**Spec:** 03 §audit_event · 实施版 §7.2 S9

- [ ] **T9.1** license_ledger 到期扫描 + hard_offline 联动。验收：到期违规播出=0。
- [ ] **T9.2** audit_event 27 列 append-only + env 隔离 + `/api/audit`（audit_id 时序）。验收：演练数据不进 CP-09 分母。

## 阶段 S10：内容供给（9 人天，关键路径，A 侧重心）

**Files:** `src/content_factory/expansion_matrix.py`、`production_scheduler.py`、`src/console/pages/`
**Spec:** 01 §P0/P1 · 实施版 §7.2 S10

- [ ] **T10.1** 规则化扩容矩阵（模板×变量槽×表达变体，纯函数零生成式模型；模板合成用 moviepy）；投产前强制 compliance_check。验收：输出可全审、可复现。（注：11-28 新增的 `/api/generate` 图片+主题生成是明确的例外范围，见 T12.3）
- [ ] **T10.2** APScheduler CronTrigger 定时投产 + 连续失败暂停 + 词表容量余量≥3× 监控。验收：连续 7 天无重复投产、余量不足告警。

## 阶段 S11：库存与循环扰动（5 人天）

**Files:** `src/content_factory/inventory_turnover.py`、`src/broadcast_director/context_policy.py`、`tests/similarity_report/`
**Spec:** 05 §已知风险(R-1) · 实施版 §7.2 S11

- [ ] **T11.1** 日更率/老片退役/bundle 版本轮换 + 开场收尾变体 + 序列打散。验收：无"只播旧包"、循环特征抽样通过。
- [ ] **T11.2** 采用 matrix-video 组合配方 + 相似度报告，**禁用其清元数据/改 MD5 去重**（T-13）。验收：相似度上限生效；打标后标识 100% 仍在（Review Focus #3）。

## 阶段 S12：控制台、新范围与灰度上线（11 人天，关键路径终点）

**Files:** `src/console/shell.py`、`src/console/pages/`、`src/content_factory/api.py`、`src/broadcast_director/api.py`、`src/broadcast_director/streamer.py`、`deploy/runbook.md`
**Spec:** 01 §新增范围 · 02 §新增接口/§对外API · 04 §UI · 05 · 差异报告 §8

- [ ] **T12.1** 单一壳两 profile + 紧急制动顶栏（常驻不置灰）+ env 筛选 + 错误双判定；.env/KMS 注入 + 密钥零入库 + 平台侧 AI 声明 runbook。验收：12 页面可用、扫描无明文密钥。
- [ ] **T12.2（P0 阻断项，必须最先修）** LIVE 推流三缺陷（差异报告 §8）：D1 `_clip_path()` 兼容字符串/dict media + 拒绝目录穿越/绝对路径；D2 stderr 定向日志不用 PIPE；D3 有界自动重连 MAX_RESTART=3。验收：`POST /api/stream/play` accepted=true 且 pid 有值；kill ffmpeg 自动重启≤3；循环 30 分钟不阻塞；`tests/unit/test_stream_live_media.py` 覆盖字符串/dict/穿越/无路径/重连上限。
- [ ] **T12.3** 登记 11-28 新增接口为正式范围：`/api/generate`（图片+主题→Script→八级流水线）、`/api/mode`（GET+POST 进程内切 dry_run/live，注意绕过启动守卫这一事实）、`/api/stream/{status,stop,play}`、Web 入口。验收：四端点按 `02_接口契约.md` 入出参/状态码可用。
- [ ] **T12.4** 灰度小流量 + 一键回退演练 + 十条 Go 条件检查（第 0 条签核）。验收：72h 灰度无 P0。

## 阶段 S13/S14（P1 10 人天 / P2 4 人天，非首上线必须）

- [ ] **T13.1** 能力实现抽 shared_core（双实现合并）；PolicyConfig 参数集中 + A 侧单侧成本账。验收：模块唯一实现、成本归属准确。
- [ ] **T14.1** 策略 A/B 实验归因 + 规则热重载闭环。验收：实验可回放。

---

## 关键路径与并行

```
S0 → S1 ─┬→ S2 ─┬→ S5 ─┬→ S6 ──→ S10 ──→ S12 ──→ LIVE
         │      │      └→ S7 → S8 ─┘        ↑
         │      └────────→ S9 ──────────────┘
         ├→ S3（必须先于 S10）
         └→ S4（非关键路径）
                         S11 依赖 S5+S10
```
并行组：S2∥S3∥S4（S3 先于 S10）；S6∥S7；S9∥S8。不可并行：S1→全部；S5→S8/S11；S6→S10；S10→S12。

## Sprint 排布（1.5 人有效投入，约 7 Sprint × 2 周 ≈ 14 周）

| Sprint | 阶段 | 里程碑 |
|---|---|---|
| 1 | S0+S1 | importer 跑通、字段完整率 100% |
| 2 | S2+S3（并行） | 强杀重启不丢；P99 可测；真连 OBS |
| 3 | S4+S5 | 240 表达≥200；replace 零错配 |
| 4 | S6+S7（并行） | 720 真规真数；6 类注入达标 |
| 5 | S8+S9+S10 | 连续 7 天自动投产 |
| 6 | S11+S12 | 十条 Go 条件满足、72h 无 P0 |
| 7 | S13+缓冲 | LIVE 放行 |

## 第一批可直接开工（Sprint 1，用户审核通过后）

T0.1 决策冻结 → T0.2 依赖清单+vendor → T0.3 CI 护栏 → T1.1 UNIFIED_SPEC → T1.2 契约 v2+兼容矩阵 → T1.3 物化 → T1.4 DDL+TRIGGER → T1.5 taxonomy/registry。

**建议先做 S1 契约地基试点**：它是全部包的前置，且最早暴露 V1 原型→V2.0 的契约不兼容面。

## Self-Review（对照 spec）

- **覆盖**：P0-P3 功能→S1-S12；新增生成/模式/推流→T12.2/T12.3；P0 推流缺陷→T12.2；三库/契约/FS权威→S1/S3/S5；边界与异常→05 + S7/S8。无孤儿需求。
- **类型一致**：role 五值 `ack/core/tail/repeat/single`、status `AI_LIVE/EMERGENCY_STOP/SAFE`、`ai_label_required=false` 拒收、`H(source|dedup_id)` 幂等键，跨任务一致。
- **Review Focus**：6 条各落到 T2.2 / T12.2 / T3.2+T11.2 / T2.2 / T2.3+T5.4 / T7.3+T8.2 的验收。
- **比例**：本计划引用子文档与实施版验收，不重写函数体；比原始 919 行实施版短，符合"计划不是代码转录"。
