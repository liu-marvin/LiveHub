# 内容工厂开发规划 · Phase 1 成员产出原文（留痕）

> 团队：content-factory-v2｜主理人：首席交付架构师｜日期：2026-11-27
> 用途：Phase 2/3 的完整输入；本文件保存成员产出原文，不做摘要改写。

---

## 附件 A：场景产品策略师（许可研 / scenario-product-manager）

# 系统 A「内容工厂」MVP 范围与验收标准（场景产品策略师·许可研 / Phase 1）

## 1. 一句话项目定义与本轮成功标准

**定义**：系统 A 是端口 8767 的独立离线进程——用纯规则话术矩阵（模板×变量槽×表达变体，零生成式模型）批量产切片，每片强制过 `compliance_check()` 离线合规审核、打包最后一步写国标隐式标识并逐条验标，产出「不可变版本目录 + CHECKSUMS（覆盖实际媒体）+ 单一 ACTIVE 指针」的资源包；由八级 Job 幂等编排 + 断点续跑 + APScheduler/手工投料自动投产驱动；本轮以可插拔 provider 的 DRY-RUN 全流程闭环交付。

**本轮成功标准（可度量）**：
1. 一个 `POST /api/batch`（20 条）在 DRY-RUN 下从 DRAFT 跑通到 PUBLISHED，八级 `job_stage_event` 齐备、单一 ACTIVE 更新、bundle 目录不可变且 CHECKSUMS 覆盖实际媒体。
2. pytest 单测全绿，覆盖契约拒收 / 幂等 / 断点续跑 / 合规不可跳过 / 打标顺序 / 篡改检出 / ACTIVE 原子切换。
3. ffmpeg 真调产出可归一化媒体；TTS / 渲染 / ExifTool / 验标经 provider 抽象全程 dry-run，无真实平台与 LIVE 调用。
4. 关键负例 100% 拦截：未审切片零入库、`ai_label_required=false` 或缺 key 拒收、未打标包拒收。
5. 每条验收明确标注「dry-run 可自动验证」或「【待真机验证】」，真机项本轮不作通过声明。

## 2. 本轮 MVP 范围表

| 能力项 | 本轮 | 理由（一句话） |
|---|---|---|
| 契约 v2（schema/spec_profile/semantic 三真值/ref_versions/media.sha256/review_mark/implicit_label + importer + validator registry） | 必须做 | 全链路唯一数据契约入口，S1 地基，其余模块皆依赖它 |
| UNIFIED_SPEC 两 profile（bake/h264、alpha/vp9-yuva；25fps + loudnorm=I=-16:TP=-1.5:LRA=11） | 必须做 | 归一化与 QC 分 profile 校验的基准，参数须可枚举 |
| A 侧 SQLite 表（A 生产库所需表 + schema_version，仅建本轮用到的表） | 必须做 | 八级 Job 续跑、幂等、batch/qc 结果的持久化载体 |
| 扩容矩阵（模板×变量槽×表达变体纯函数，容量余量 ≥3×） | 必须做 | U-5 零生成式模型下话术的唯一来源，S10 |
| 八级 Job（DRAFT→SCRIPTED→TTS_DONE→RENDERED→NORMALIZED→COMPOSED→QC_PASSED→PUBLISHED，先写 event 再推进，attempts≤2，超限 FAILED） | 必须做 | S2 编排主干，本轮「全链路闭环」的主体 |
| 幂等与断点续跑（H(job_id\|stage\|attempt) 等幂等键、重启从 stage 续跑） | 必须做 | 不可跳过的可靠性内核，强杀重启正确性靠它 |
| compliance_check（广告法词库/商品数字一致性/敏感话题黑名单；不过即丢弃、永不入库、无跳过开关、review_mark 写 manifest） | 必须做 | P-4 合规不可绕过，DRY-RUN/LIVE 走同一套 |
| 隐式标识与验标（附录 E 七要素编排 + 流水线最后一步打标 + 逐条验标 + 禁打标后清元数据的静态护栏） | 必须做（provider dry-run 写可验占位） | U-10 P0 门禁，顺序铁律与拒收逻辑必须有代码体现 |
| CHECKSUMS 与不可变 bundle（对 clips/ 实际媒体重算 sha256、版本目录不可变、篡改可检出） | 必须做 | S5 打包，是 bundle 唯一可信凭据 |
| 单一 ACTIVE（一次 os.replace 切 active_bundle.json、FS 权威） | 必须做 | 导入方读一致与一键回退的前提 |
| 自动投产（APScheduler CronTrigger + 手工 POST /api/batch 共用 batch_id、投产前审核门、连续失败暂停） | 必须做 | S10 定时闭环，绝不因调度失败跳过审核 |
| FastAPI 8767（/api/batch、/api/status 等最小端点，独立进程） | 必须做 | 本轮唯一对外服务与投料入口 |
| 单测（pytest，契约/幂等/续跑/合规/打标/打包/ACTIVE） | 必须做 | 用户裁决 1 明确「可运行 MVP 代码 + 单测」 |
| provider 抽象 + ffmpeg 真调 | 必须做 | 本机 ffmpeg 已装，归一化是真验证锚点；外部能力可插拔 |
| 真 GPU / TTS / 渲染（FlashHead/Ming-TTS/720 真规压测 bench_gate 真门禁） | 明确不做 | 本机无 GPU/torch；压测真数属 S6，本轮不承诺日更 ≥200 条真值 →【待真机验证】 |
| 真 ExifTool（MP4 XMP uuid box）/ gtkit-aigc 音轨 / 真验标 CLI | 明确不做 | exiftool 缺失；真实 XMP 写入与转码后 read-back →【待真机验证】 |
| 系统 B（播出导演 8766：选片/紧急制动/OBS/事件接入） | 明确不做 | 用户裁决 1 本轮只做系统 A |
| console 单一壳 8765 | 明确不做 | 用户裁决 1 控制台本轮不展开 |
| 监控告警（supervisord/healthchecks.io/Alertmanager/四类业务探针） | 明确不做 | 用户裁决 1 部署告警本轮不展开；告警仅留占位不外发 |
| v1→v2 双写兼容期 / 存量 30fps 迁移 / 多直播间 / 备份 / 灰度 / LIVE 上线 / Go 第 0 条签核 | 明确不做 | §20 已冻结但非本轮范围；Go 第 0 条为上线前单独动作 |

## 3. 用户故事与验收

1. **作为内容运营**，我希望用扩容矩阵 + APScheduler 定时自动投产一批（20 条）切片，以便日更供给不依赖人工值守。**验收**：模拟时钟触发 1 次 CronTrigger 与手工 `POST /api/batch` 共用同一 `batch_id` 语义，重放返回原 `job_ids[]`、不重复投产。
2. **作为合规负责人**，我希望每片入库前强制过 `compliance_check()` 且无「测试跳过」开关，以便违规/未审切片永不入库、永不打包。**验收**：命中三类规则任一条的切片 FAILED，manifest 与 DB 均无该条；构造无 `compliance.review` 的合同不得进入 COMPOSED。
3. **作为开发/运维**，我希望八级 Job 每级先写 `job_stage_event` 再推进、进程强杀后从 stage 续跑，以便崩溃不丢进度、不重复扣费。**验收**：在 NORMALIZED 强杀，重启续跑至 PUBLISHED，幂等键 `H(job_id|stage|attempt)` 100 次重放零重复。
4. **作为交付验收方**，我希望国标隐式标识固定在打包流水线最后一步打标并逐条验标，以便转码/打包后标识 100% 仍在。**验收**：打标后任何 `ffmpeg -map_metadata -1` 等价清元数据操作被静态护栏判 FAIL，CHECKSUMS 含验标判据、抽样存在率 100%。
5. **作为 bundle 消费方（系统 B 占位）**，我希望资源包为不可变目录 + CHECKSUMS 覆盖实际媒体 + 单一 ACTIVE 一次 replace，以便导入读一致、可回退、篡改可检出。**验收**：改 clips/ 任一字节后 verify 检出；`os.replace` 瞬间并发读错配 = 0；`activate ≡ import`。
6. **作为集成方**，我希望 ContentContract v2 对 `ai_label_required=false` 或缺必填 key 一律拒收，以便不合规合同无法洗白入库。**验收**：`validate_v2()` 对上述输入返回 `Rejected(reason)`，不补 1。
7. **作为本轮开发者**，我希望 TTS/渲染/ExifTool/验标走可插拔 provider 的 dry-run、ffmpeg 真调，以便无 GPU/exiftool 也全链路跑通且未来可换真实现。**验收**：DRY-RUN 下 1 批 20 条跑到 PUBLISHED，替换 provider 为真实现时编排层零改动。

## 4. 可度量验收标准清单（对齐实施版 §7.2 与基线 §12.5/§12.7）

| # | 判据 | 口径 | 验证归属 |
|---|---|---|---|
| V1 | 未审切片零入库 (S3.1.a) | 未过审/无 review_mark 的切片 0 条入库、0 条打包 | dry-run 自动 |
| V2 | 100 次重放零重复 (S2.2.a) | 五类幂等键各重放 100 次，命中 replay 返回首次 decision | dry-run 自动 |
| V3 | 强杀重启从 stage 续跑 (S2.1.a) | 在中间级 kill 进程，重启后从该 stage 续跑至 PUBLISHED | dry-run 自动（故障注入） |
| V4 | `ai_label_required=false` 或缺 key 拒收 (S1.2.b/§7.1) | 返回 Rejected，不补 1、不落库 | dry-run 自动 |
| V5 | 打标后标识 100% 仍在 (S11.2.b/S3.2.a) | 抽样切片标识存在率 100%，护栏拦截清元数据 | dry-run 验顺序+占位；真转码 read-back【待真机验证】 |
| V6 | 矩阵容量余量 ≥3× (S10.3.a/§4.2) | 组合数 ÷ 日更 200 ≥3，余量不足告警 | dry-run 自动 |
| V7 | 连续 7 天无重复投产 (S10.2.a/Go-9) | 模拟时钟加速 7 天，0 重复 batch、0 未审切片 | dry-run 自动（模拟时钟） |
| V8 | 媒体篡改可检出 (S5.1.a) | CHECKSUMS 覆盖 clips/ 实际媒体，改 1 字节即 verify 失败 | dry-run 自动 |
| V9 | replace 读错配=0、回退可用 (S5.2.a/S5.4.a) | `os.replace` 瞬间并发读不一致组合=0，在播包不删 | dry-run 自动 |
| V10 | 100% 切片验标通过、报告可归档 (S3.2.d) | 逐条验标 + 回归报告 | dry-run 出占位报告；真验标 CLI【待真机验证】 |
| V11 | 字段抽样 100% 合规 / Label=1 / 重复打标被拒 (S3.2.c) | 附录 E 七要素齐、重复打标保护生效 | dry-run 验编排；真 cntc260/ExifTool/gtkit 写入【待真机验证】 |
| V12 | 未审包/未打标包整包拒收 (S5.3.a/§7.4) | verify 任一失败即整包拒收、维持旧 ACTIVE | dry-run 自动 |
| V13 | 契约字段完整率/物化率 100% (S1 门禁/S1.2.c) | importer 跑通，intent/role/topic 物化 100% | dry-run 自动 |
| V14 | 720 真规真数 / T_success≤82s / 日更 ≥200 条 (S6.2/S6.3/Go-3) | 显存与吞吐真值 | 全部【待真机验证】，本轮不承诺 |
| V15 | 连续失败暂停自动投产 (S10.2.a/§4.3) | 连续 N 批失败即暂停、告警（占位不外发）、不跳过审核 | dry-run 自动 |

> 口径：**「dry-run 自动」= pytest/CI 可判定并作为本轮通过依据**；**「【待真机验证】」= 必须装 exiftool/GPU/TTS 或接 LIVE 才能举证**，本轮仅保留 provider 接口与桩、登记为未完成，不作通过声明。V5/V10/V11 的「顺序/字段/拒收/护栏」部分本轮可自动验证，仅其「真实元数据写入与转码后读回」子项挂真机。

## 5. 优先级与依赖顺序

- **Must（P0，本轮必做）**：契约 v2、UNIFIED_SPEC 两 profile、A 侧 SQLite 表、扩容矩阵、八级 Job、幂等与断点续跑、compliance_check、隐式标识打标顺序+验标编排+静态护栏、CHECKSUMS 与不可变 bundle、单一 ACTIVE、自动投产、FastAPI 8767、单测、provider 抽象 + ffmpeg 真调。
- **Should（P1，本轮可内含、不阻塞则保留）**：v1→v2 importer 完整兼容矩阵（含 legacy 归类）、qc_result 分 profile 校验、dry-run 验标报告归档。
- **Could（P2）**：成本/授权账本、库存周转 `retired_at`、循环扰动相似度报告（S11.2.b 的度量部分）。
- **Won't（本轮裁剪）**：真 GPU/TTS/渲染、真 ExifTool/gtkit/验标 CLI、720 真规压测真数、系统 B、console、监控告警、灰度/LIVE、备份、多直播间、v1 双写兼容期、Go 第 0 条签核。
- **依赖顺序（裁剪自 §7.3 关键路径）**：`S1 契约地基（UNIFIED_SPEC + 契约 v2 + A 侧表 + config 词表） → [S2 编排幂等 ∥ S3 合规/隐式标识]（S3 必须先于 S10，否则调度器批量产未审内容） → S5 打包（CHECKSUMS + 单一 ACTIVE） → S10 扩容矩阵 + 自动投产（依赖 S1 词表 / S3 审核门 / S5 打包）`；FastAPI 8767 与单测贯穿各阶段，最后做 DRY-RUN 一批端到端贯通。
- **人机/确定性边界**：记账、幂等、权限、合规审核、bundle 哈希与 ACTIVE 切换一律确定性代码；provider 只承载无确定性的外部渲染/打标类能力且本轮 dry-run；本轮无智能体自主环节；唯一人工确认点（Go 第 0 条合规签核）已裁剪出本轮、留上线前单独动作。

## 6. 【待确认】项

**本轮无必须由用户拍板的范围级待确认**：U-1~U-11、P-1~P-8、§0.4 的 21 项默认基线、§20 的 21 项（已按 §0.4 全部通过）、V1.2 两项裁决、以及本轮四项裁决已锁定范围，均不复议。

仅 1 项属「文档未给 dry-run 默认值、影响本轮代码深度」，**已按默认口径处理、不阻塞开工**，供知悉：
- **DRY-RUN provider 的产物真值级别**：文档只定义真机 `cntc260`+ExifTool 写 XMP、`gtkit/aigc` 写音轨与转码后 read-back，未定义 dry-run provider 该产出「可被 compliance/验标/CHECKSUMS 真实消费的可验占位媒体与元数据」还是「纯 no-op 成功标记」。**建议默认（采用则无需拍板）**：dry-run 产出结构完整、可验、可哈希的占位产物，验标验「字段齐 + 顺序 + 哈希一致」；真实 XMP/音轨/read-back 归【待真机验证】、本轮不声明通过。**影响**：选纯 no-op 会令 V5/V10/V11 本轮无法自动判定、且 provider 抽象需预留更多接缝；选占位产物则本轮多写少量桩代码但验收可闭环。

---

## 附件 B：系统架构师（梁承宇 / system-architect）

# 《内容工厂开发方案》· 系统架构与模块契约（Phase 1 / 系统架构师 梁承宇）

> 口径：V2.0 产品基线（21 章）+ V1.2 实施版 §2–§6 骨架；本轮仅 A 侧进程 8767 + shared_core + infra 子集；DRY-RUN、不 LIVE、不接真实平台；§20 的 21 项按 §0.4 默认基线通过，R-1 维持「已知并接受」，Go 条件第 0 条签核留上线前单独动作。

## 1. 架构总览

**一句话定性**：本轮是**单进程、契约驱动、provider 可插拔的分层单体**——八级 Job 线性状态机为骨，`shared_core` 是「零 I/O 纯逻辑内核」，ExifTool/GPU/TTS/渲染全部经 Port 注入；DRY-RUN 只把「不可控物理 I/O」换成「本地确定性等价落盘」，**契约链条（幂等→合规→打标→验标→CHECKSUMS→打包）一个环节都不少**。

```mermaid
flowchart LR
  subgraph TRIG["触发 / 外部"]
    CLI["手工 /api/batch"]
    CRON["APScheduler CronTrigger"]
    FF["ffmpeg/ffprobe 真调（本机已装）"]
  end
  subgraph A["content_factory 进程 8767（本轮唯一实现）"]
    API["api.py 统一包络/错误双判定"]
    SCH["production_scheduler.py"]
    EXP["expansion_matrix.py 纯函数"]
    ORCH["job_orchestrator.py 八级状态机"]
    GATE["bench_gate.py 两道硬卡点之一"]
    LBL["implicit_label.py 薄编排三层"]
    BLD["bundle_builder.py 顺序铁律+CHECKSUMS"]
    PROV["providers/{registry,dry_run,real}.py"]
    LED["cost/license/inventory_turnover.py"]
  end
  subgraph CORE["shared_core（纯逻辑·零 I/O·不依赖 A/B）"]
    SPEC["unified_spec.py 25fps/loudnorm/两profile/标识字段"]
    CT["content_contract.py validate_v2 + importer"]
    CG["compliance_guard.py compliance_check"]
    MF["manifest.py / dispatch_index.py"]
    NRM["normalize.py / variable_template.py / topic_engine.py"]
    PP["provider_ports.py（Protocol 定义）"]
  end
  subgraph INF["infra 子集"]
    DB["db.py A生产库 WAL"]
    IDEM["idem.py 五类键"]
    TB["timebase.py mono/wall/audit_id"]
    MON["monitor/alerter.py DRY-RUN 静默桩"]
  end
  CLI --> API --> ORCH
  CRON --> SCH --> EXP --> CG --> API
  ORCH --> GATE --> CG
  ORCH --> PROV --> LBL --> BLD --> MF
  PROV -.实现.-> PP
  A --> CORE
  A --> INF
  FF -.真调产占位媒体.-> PROV
  BLD -->|不可变目录 + 单一 FS 指针| OUT["bundles/（A→B 唯一耦合：文件/指针，非 import）"]
```

**核心链路**：`cron_job`/手工 `batch_id` → `expand()` 矩阵纯函数产话术 → **两道串行硬卡点 `bench_gate → compliance_check()`**（任一不过该条 FAILED、不进 TTS、不产成本）→ 八级 `run_stage`（每级先写 `job_stage_event`，idem_key=`H(job_id|stage|attempt)`，attempts≤2，重启按 `input_hash` 续跑）→ DRY-RUN 由 ffmpeg lavfi **真调**生成 8s/25fps/seam≥350ms 占位媒体 → `normalize` 参数归一 → **`build_label_payload → write_implicit_label → verify_label`（打包前最后一步）** → `build()` 对全目录实际文件重算 sha256 写 CHECKSUMS → 不可变 `bundles/<version>/` + 单一 ACTIVE 指针。A→B 无 Python import 边，只靠文件与 HTTP 契约。

## 2. 模块边界表（本轮落地文件）

| 文件（相对路径） | 职责 | 对外函数级接口（输入→输出；失败路径） | 依赖方向 |
|---|---|---|---|
| ▸ **shared_core/** |（纯逻辑/契约/纯函数；禁 import A/B/console、禁 fastapi/APScheduler/subprocess）| | |
| `src/shared_core/unified_spec.py` | 编码基线/schema_version/两 profile/隐式标识字段常量 | `get_spec(profile)→Spec`；未知 profile→`ValueError` | 无（最底层） |
| `src/shared_core/content_contract.py` | v2 schema + 兼容矩阵 + validator registry + importer | `validate_v2(dict)→Validated\|Rejected(reason)`、`migrate_v1_to_v2(v1)→ContractV2`；命中拒收硬条件→Rejected，**不得补 1** | unified_spec |
| `src/shared_core/provider_ports.py`【增补】 | 6 个 Port 的 `typing.Protocol` 定义（纯类型、零 I/O） | `TTSProvider/RenderProvider/MediaNormalizer/LabelWriter/LabelReader/ComputeGate`；仅签名 | 无 |
| `src/shared_core/compliance_guard.py` | 三类离线规则、无跳过开关 | `compliance_check(clip,lexicon,product_db)→ReviewResult{passed,matched_rule,review}`；命中→passed=False | ref_data_registry, policy_config |
| `src/shared_core/manifest.py` | 派生视图，逐条审核标记+隐式标识标记 | `build_manifest(contracts,reviews,label_marks)→Manifest`；缺 review/implicit_label→Reject | content_contract |
| `src/shared_core/dispatch_index.py` | 五索引产出 + 打包即自验 + B 侧导入复用面 | `build_five_indexes(manifest)→Indexes`、`verify_bundle(dir)→VerifyResult`；`activate/rollback` 留接口桩；索引整体缺 role→整包拒收 | content_contract, manifest |
| `src/shared_core/normalize.py` | 唯一 ffmpeg 参数归一（只出参数，真调交 provider） | `normalize_params(spec)→list[str]`；参数冲突→`SpecError` | unified_spec |
| `src/shared_core/variable_template.py` | 变量槽填充唯一入口（确定性） | `fill(template,slots)→str`；槽位越界→`SlotError` | ref_data_registry |
| `src/shared_core/topic_engine.py` | L1/L2 展开唯一入口（删 L3 LLM） | `expand(matrix)→list[Script]`；容量余量<3×→告警（不阻断） | variable_template, intent_taxonomy |
| `src/shared_core/render_backend.py` | A 侧单一 batch 后端抽象（委托 Port） | `render_batch(scripts,spec)→list[MediaArtifact]`；provider 不可用→`ProviderUnavailable` | provider_ports, unified_spec |
| `src/shared_core/media_compositor.py` | 离线兼容检查（真合成交 provider） | `check_seam(media)→bool`（≥350ms）；跨 spec→Reject | unified_spec |
| `src/shared_core/ref_data_registry.py` | 资产版本锁定/词表读取 | `load_registry()→Registry`、`resolve(ref_id)→Asset`；版本缺失→Reject | config |
| `src/shared_core/policy_config.py` | 参数层热更新（含 `provider_mode`/overrides） | `get(k)→v`、`reload()`；热更新**不重置**运行时状态 | 无 |
| ▸ **content_factory/** |（唯一 Web/调度/编排汇聚点）| | |
| `src/content_factory/api.py` | FastAPI 唯一 Web 入口：`/api/batch`、`/api/bundle`、`/api/status?profile=A`、`/health`、`/ready` | 统一包络 `{code,message,data,trace_id,ts}` + 错误双判定；依赖不健康→HTTP 503/code=503 | job_orchestrator, bundle_builder, idem, db |
| `src/content_factory/job_orchestrator.py` | 八级 Job 状态机 + 断点续跑 | `run_stage(job_id,stage,attempt)→StageEvent`、`resume()`；attempts>2→FAILED；重启按 input_hash 续跑 | idem, db, timebase, compliance_guard, bench_gate, providers |
| `src/content_factory/production_scheduler.py` | APScheduler `CronTrigger` 自动投产 | `cron_job()→batch_id`；连续 N 批失败→暂停+告警，**绝不跳过审核** | expansion_matrix, compliance_guard |
| `src/content_factory/expansion_matrix.py` | 模板×变量槽×表达变体（纯函数、零生成式模型） | `expand(t,slots,variants)→list[Script]`；余量<3×→告警 | shared_core 纯函数簇 |
| `src/content_factory/bench_gate.py` | 离线四项门禁（显存/RTF/30min/720） | `check(mode)→GateResult`；real 未过→halt；dry_run 返回**结构化占位判定但仍执行** | provider_ports(ComputeGate), unified_spec |
| `src/content_factory/implicit_label.py` | 薄编排三层（见 §3-C） | `build_label_payload(contract)→LabelPayload`、`write_implicit_label(media,payload,writer)→LabeledMedia`、`verify_label(media,reader,contract)→VerifyResult` | provider_ports, content_contract |
| `src/content_factory/bundle_builder.py` | 流水线顺序铁律 + 不可变目录 + CHECKSUMS | `build(job_ids,profile)→BundleVersion`；单条 QC FAIL→单条 FAILED（非整批回滚）；验标失败→拒收 | implicit_label, normalize, dispatch_index, manifest, idem |
| `src/content_factory/providers/registry.py`【增补】 | 启动时工厂绑定（env/config，运行期不变） | `bind(mode,overrides)→Ports`；未知 mode→`ConfigError` fail-fast | provider_ports, policy_config |
| `src/content_factory/providers/dry_run.py`【增补】 | 四类 dry-run 实现（lavfi 占位媒体 / sidecar 打标读标 / 确定性 gate） | 实现 6 个 Port；产物**真实落盘**、可哈希、可读回 | provider_ports, config |
| `src/content_factory/providers/real.py`【增补】 | 四类 real 实现骨架（ExifTool/gtkit/FlashHead/Ming TTS 接口桩，本轮不接真件） | 实现同 6 个 Port；未装配→`ProviderUnavailable` | provider_ports |
| `src/content_factory/cost_ledger.py` `license_ledger.py` `inventory_turnover.py` | A 侧成本账 / 到期扫描 / 日更率 | `record(...)`、`scan()→expired[]`、`turnover()→rate`；均为纯记账 | db, timebase |
| ▸ **infra/ 子集** | | | |
| `src/infra/db.py` | A 生产库连接 + WAL/PRAGMA + 幂等 migration + `schema_version` 校验 | `connect(profile)→Conn`、`migrate()`；版本不符→fail-fast | `migrations/001_init.sql` |
| `src/infra/timebase.py` | 单调钟/墙钟分离 + `audit_id` 时序 | `mono_ms()`/`wall_ms()`/`audit_id()`；NTP 回拨不出负 latency | 无 |
| `src/infra/idem.py` | 五类幂等键统一登记 | `check_and_register(key)→first\|replay`；命中 replay 返回首次 decision | db, timebase |
| `src/infra/monitor.py` `alerter.py` | 本轮 DRY-RUN 静默桩（不外发、写 audit 流水） | `probe()/emit()`；静默 | db |
| ▸ **config/** | `unified_spec.yaml` `intent_taxonomy.json` `compliance_lexicon.json` `ref_data_registry.json` `policy_config.yaml`（含 `provider_mode`/`provider_overrides`）`rules.example.json` | 参数/词表单一真值；热更新不重置运行时状态；只读区由 ComplianceGate 锁 | 被 shared_core 读取 |
| ▸ **tests/** | `unit/` `contract/` `integration/` `label_verify/` `fault_injection/` `fixtures/` `guard/` | 纯函数单测 / 契约拒收与双实现一致性 / 八级全链路+断点续跑 / 三层验标与 T-13 / provider 降级与 `projection_dirty` 注入 / **AST 静态护栏** | pytest + monkeypatch 注入 provider |

## 3. provider 抽象设计（问题 A / B / C 完整答案）

**Port 清单**（`shared_core/provider_ports.py`，Protocol；每个 Port 有 `dry_run`/`real` 两实现，`registry.bind()` 启动时按 `PROVIDER_MODE` + `provider_overrides` 装配，运行期不变）：`TTSProvider.synthesize(script)→AudioArtifact`、`RenderProvider.render(script,audio,spec)→VideoArtifact`、`MediaNormalizer.transcode(src,spec)→MediaArtifact`（ffmpeg 真调，本机已装，不算缺口）、`LabelWriter.write(media,payload)→LabeledMedia`、`LabelReader.read(media)→LabelPayload`、`ComputeGate.bench(spec)→GateResult`。切换粒度按 Port 可单独覆盖（例：ffmpeg=real，其余=dry_run）。

**A｜契约完整性论证**：把「外部能力」与「契约义务」彻底解耦——`compliance_check`、七要素构造、验标断言、sha256、CHECKSUMS、八级状态机、幂等全是**纯逻辑**，不依赖任何外部二进制；provider 只决定「媒体字节从哪来、标识字节写到哪」。故 DRY-RUN 不是「跳过」，而是「等价替换物理 I/O」：
- dry-run 的 `RenderProvider/TTSProvider` 用 **ffmpeg lavfi 真调**生成 8s/25fps/seam≥350ms 的占位媒体文件（有真实字节，`sha256`/`fps`/`seam` QC 均有对象可测）；
- `build_label_payload()` 是 dry/real **共用同一纯函数**，保证七要素逐字一致，只在「写入载体」分支；
- **dry-run 产物仍逐条验标与哈希校验**：`LabelWriter` 的 dry-run 实现把 XMP/JSON 字节**真实物化成 sidecar 文件** `<clip>.aigc.json`（非内存 mock、非 `return`）；`LabelReader` 从 sidecar 读回，与 real 从容器读回**共用同一个 `assert_label_fields()`**（七要素齐、`Label=1`、`content_digest == 当前媒体 sha256`）；`BundleBuilder` 对 bundle 目录内**所有实际文件**（媒体+sidecar+contracts+manifest）重算 sha256 写 CHECKSUMS——sidecar 即「被打标产物」的物理证据。因此两种模式下验标与哈希都针对真实落盘字节，T-13 的「转码后 read-back 仍可核验」在 DRY-RUN 下可被真正验证。

**B｜依赖铁律在只有 A 侧代码时不被破坏**：① **A 与 B 之间根本没有 import 边**（跨进程、靠 FS 指针与 HTTP 契约），因此「只有 A 侧代码」天然不产生反向依赖，只需保证 `shared_core ⇏ content_factory`；② `shared_core` 只放纯 Protocol/纯函数/契约，禁 import `fastapi`/`APScheduler`/`subprocess`（Web 只汇聚于 `api.py`，调度只汇聚于 `production_scheduler.py`），保证 B 侧未来可安全复用；③ **静态护栏先行**（即使 B 侧本轮空包）：AST 扫 import（`shared_core` 禁 A/B/console；`broadcast_director` 禁 `torch`/渲染/TTS）、import 图 DAG 校验、纯英文目录名；④ **为 B 预留但不实现的调用边**：`dispatch_index.verify_bundle()` 作为共享校验函数由 A 侧「打包即自验」调用、B 侧未来导入直接复用（单一真值，不重复实现）；`activate()/rollback()` 与 `active_bundle.json` 读侧留接口桩；导入复核判据（sha256 重算、review=pass、implicit_label 可读、ai_label_required=true、role/topic/intent 物化）固化在 shared_core。

**C｜缺 ExifTool 的可验证降级（三层可分别测、且不打标之后清元数据）**：
| 层 | 实现 | 可测断言 |
|---|---|---|
| ① 字段构造 | `build_label_payload(contract)` 纯函数，按 GB 45438-2025 附录 E 七要素（Label/ContentProducer/ProduceID/ReservedCode1/ContentPropagator/PropagateID/ReservedCode2）映射 `media.implicit_label{issuer,generated_at_ms,content_digest}`+`contract_id` | 给定 contract 断言取值/枚举/`Label=1`/`content_digest==媒体 sha256`；零外部依赖 |
| ② 容器写入 | `LabelWriter` Port：dry-run 写 sidecar（真实落盘）；real=`subprocess` ExifTool 写 MP4 XMP `uuid` box + `gtkit/aigc` 写音轨 | 断言目标文件存在、字节可反序列化、与 payload 一致；双实现跑**同一套契约测试** |
| ③ 读回验标 | `LabelReader` + `assert_label_fields(payload,contract)`：dry-run 读 sidecar、real 读容器，共用断言 | 篡改 sidecar / 篡改媒体字节 / 字段缺失 → 断言 FAIL（`digest==当前 sha256` 直接检出改 MD5/清元数据） |

打标后不清元数据 = **双保险**：`bundle_builder.build()` 用显式有序步骤列表把 `write_implicit_label` 固定为 CHECKSUMS 前最后一个写媒体步骤，打标后媒体路径进入只读 `finalize`（只 hash/verify/checksums，类型上无写媒体入口）；CI 静态护栏扫到打标后 `ffmpeg -map_metadata -1`/改 MD5/再次 transcode 即 FAIL；运行时 `verify_label` 的 digest 比对兜底，即使绕过护栏改了字节→验标/CHECKSUMS FAIL→整包拒收。

## 4. 内部接口契约表

统一响应包络 `{code,message,data,trace_id,ts}`；**HTTP 2xx 且 `code==0` 才算成功**；错误码最小集 `0/400/401/403/409/422/503`；API 层 `ts` 用 ISO8601、持久化统一 INTEGER 毫秒（API 层转换）。

| 函数 | 输入 → 输出 | 同步/异步 | 失败路径 / 错误码 |
|---|---|---|---|
| `validate_v2` | contract dict → `Validated\|Rejected(reason)` | 同步纯函数 | `ai_label_required=false`/sha256 不符/fps<24/seam<350ms/缺 review 或 ≠pass/缺 implicit_label → 422 拒收，不得补 1 |
| `migrate_v1_to_v2` | v1 dict → `ContractV2` | 同步纯函数 | `response_key` 前缀物化 intent/role/topic 失败 → 422；MAJOR>2 无 validator → 整包拒收 |
| `compliance_check` | clip + lexicon + product_db → `ReviewResult` | 同步纯函数 | 命中三类规则 → `passed=False`+`matched_rule`，**无「测试跳过」开关**，该条永不入库/打包 |
| `expand` | 模板×变量槽×变体 → `list[Script]` | 同步纯函数 | 词表余量 <3× → 告警（不阻断）；槽位越界 → 422 |
| `write_implicit_label` | (media, payload, writer) → `LabeledMedia` | 同步 I/O（经 Port） | writer 不可用 → 503 `ProviderUnavailable`；写入后字节校验不符 → 422 |
| `verify_label` | (media, reader, contract) → `VerifyResult` | 同步（经 Port） | 七要素缺/`Label≠1`/digest 与当前 sha256 失配 → 422 FAIL，整包拒收 |
| `build` | (job_ids, profile) → `BundleVersion` | 同步编排 | 单条 QC FAIL → 单条 FAILED（非整批回滚）；验标失败 → 422；DB 投影失败 → `projection_dirty=1` 补偿，**不回滚 FS** |
| `check_and_register` | 幂等键 → `first\|replay` | 同步（事务） | 命中 replay → 返回首次 decision，不重调度；键冲突 → 409 |
| `run_stage` | (job_id, stage, attempt) → `StageEvent` | 同步（先写 event 再推进） | attempts>2 → FAILED；输入变化(input_hash) → 从该级重跑；重启从 SQLite 断点续跑 |
| `cron_job` | CronTrigger → `batch_id` | 异步触发（进程内） | 连续 N 批失败 → 暂停投产 + 告警；**绝不因调度失败跳过 compliance_check**；batch_id 命中 → 返回原 `job_ids[]` |

## 5. 技术选型表

| 领域 | 选定 | 被否决备选 | 否决理由 | 适用前提 |
|---|---|---|---|---|
| Web 框架 | FastAPI + uvicorn + pydantic v2 | Flask / Django | Flask 无原生 pydantic 校验/异步/自动 OpenAPI，与统一包络+参数校验契合低；Django 全栈过重，违 P-7 | 单进程 8767、纯 API 无模板渲染 |
| 编排器 | 自研八级线性状态机 + APScheduler 触发 | Prefect / Dagster | 八级 Job 是**线性状态机非 DAG**，重编排器引入独立调度服务/DB/UI，与「单机·三库·DRY-RUN」过度工程（V1.2 §1.9.3/§6.5 已定） | 批内 C=1 串行、单进程断点续跑 |
| 存储 | 原生 `sqlite3` + 参数化 SQL + `001_init.sql` | SQLAlchemy ORM / Alembic | ORM 隐藏 PRAGMA/WAL/双 TRIGGER/append-only 约束；Alembic 与 SQLite「建表→拷贝→rename」迁移重复造轮子 | 21 表固定、单机、DDL 仅 DRY-RUN 窗口执行 |
| 定时 | APScheduler `CronTrigger`（进程内） | 自建 while+sleep / Celery beat / K8s CronJob | 无 cron 语义/幂等/崩溃恢复；P-7 明确不引入 Celery/K8s | 窗口与批次由 `policy_config` 配置，不写代码常量 |
| 打标 | **现成件组合经 Port 封装**：cntc260 字段 + ExifTool 写 XMP + gtkit/aigc 音轨 + 验标工具；dry-run 用 sidecar 等价实现 | 全自研 / dry-run 直接跳过打标 | V1.1「必须自研」已作废（附录 E 有现成库）；跳过打标破坏 P0 与演练意义 | 本轮仅验证编排与字段逻辑，real 容器写入留上线前 |
| 测试框架 | pytest（fixture/monkeypatch 注入 provider、参数化） | unittest / hypothesis | unittest 的 fixture/参数化弱，双实现契约测试冗长；本轮纯函数边界有限，不加 hypothesis 依赖 | dev.txt 隔离、纯 Python 依赖 |

## 6. 非功能性设计与本轮边界

| 维度 | 目标 | 实现手段 | 验证方式 |
|---|---|---|---|
| 性能 | 八级 Job 单批 20 条 DRY-RUN 端到端闭环（**不设 QPS/延迟承诺，【待确认】不编造指标**）；占位媒体真实 8s/25fps | ffmpeg lavfi 真调；耗时 `monotonic_ns` 差值、事件时刻 `time.time_ns`、审计排序 `audit_id` | integration 断言八级 stage 序列 + 每级 `job_stage_event` 落库 |
| 可用性 | provider 不可用有降级；重启不丢；单条失败不拖垮批次 | `ProviderUnavailable` 结构化降级 dry-run；`job_stage_event`+`input_hash` 断点续跑；`projection_dirty=1` 后台补偿、绝不回滚 FS；attempts≤2 | 强杀重启、DB 失败注入、provider 不可用注入 |
| 安全 | `env` 服务端写（禁客户端传）；DRY-RUN 包不得 activate 为 LIVE；`ai_label_required=true` DB CHECK 强制 | 统一包络 + 错误双判定；密钥经 pydantic-settings 注入、不入库（本轮无真实密钥）；越权 capability 预留 | 单测 env 篡改被拒、包络断言、CHECK 约束 |
| 成本 | 本轮零外部计费（无 GPU/TTS/商用 API，ffmpeg 本地）；`cost_ledger` 结构化记账 | real provider 预留**超时 / 指数退避重试 / 失败降级本地 / 单批成本上限截断**接口，本轮不触发；模型调用成本上限【待确认】 | cost_ledger 落库断言、real 分支不启用校验 |

**本轮边界**：仅 DRY-RUN、仅 A 侧 8767；`env=DRY_RUN` 服务端写；告警外发静默；不接真实平台、不 LIVE；dry-run sidecar 只是**演练证据，不宣称「符合 GB 45438-2025」合规交付**；manifest 预留 `provider_mode`/`label_carrier` 供 B 侧未来识别演练包。**静态护栏清单**：① shared_core 禁 import A/B/console 及 fastapi/APScheduler/subprocess；② broadcast_director 禁 `torch`/渲染/TTS（本轮空包白名单先行）；③ import 图无环；④ 禁打标后清元数据/改 MD5/再次 transcode（T-13）；⑤ 身份四列 NOT NULL；⑥ `ai_label_required=false` 拒收不得补 1；⑦ 纯英文目录名。

**数据流转与存储概要**（详细建模交数据建模工程师）：本轮只实例化 **A 生产库**（`content_batch/content_job/job_stage_event/content_contract/qc_result/cost_ledger/license_ledger/expansion_matrix/bundle_version` 投影 + `schema_version`）；B 播出库/监控库仅保留 `001_init.sql` DDL、不建连接，三库互不共享 DB 文件不破；`bundles/` FS 为唯一权威，`bundle_version.state='active'` 仅查询/审计投影，先 FS 后 DB，DB 失败 `projection_dirty=1` 补偿、绝不回滚 FS。唯一流转通道 = ContentContract v2 + 不可变版本包 + 单一 ACTIVE 指针。

**演进路径**：
| 触发条件 | 演进动作 | 成本估计 |
|---|---|---|
| real provider 装好（ExifTool/GPU/TTS） | `providers/real.py` 接真件、registry 切 `mode=real`，Port 与纯函数不变 | 0.5–1 人天/能力 |
| 日更量×10 / 单机 CPU 饱和 | A 进程外挂 GPU worker 队列、Job 与 bundle 构建解耦（仍 C=1/批内串行，不引 Celery/K8s） | 需评估后再定 |
| 上 LIVE / B 侧接入 | `dispatch_index.import/activate` 实装 + 三库实例化 + Go 条件第 0 条签核 | 上线前单独动作 |

## 7. 决策与权衡

**明确否决**：① DRY-RUN 跳过合规/打标/验标/CHECKSUMS（契约空跑）——破坏 P0 双层标识与演练意义；② dry-run 用内存 mock 不落盘——sha256/read-back/CHECKSUMS 失去物理对象；③ 运行期散落 `if dry_run` 分支切换——契约分叉、不可测，改为启动时工厂绑定+共用纯函数；④ Prefect/Dagster、Celery/K8s、ORM 重封装、全自研打标——过度工程或已有现成件；⑤ 打标后允许任何清元数据/改 MD5（T-13）——抹掉国标标识；⑥ dry-run 产物宣称合规交付——越界，演练证据≠合规交付。

**与产品基线冲突 / 需主理人裁决**：
1. **【真实文档冲突】五索引口径不一致**：产品基线 §7.2 = `by_keyword/by_intent/by_kind/by_role/by_intent_role`；V1.2 实施版 §6.5 = `by_intent/by_role/by_topic/by_intent_role/by_clip_id`。本轮 `build_five_indexes()` 须二选一。**建议按 V1.2（与显式 intent/role/topic 运行时真值一致、且为实施版），请裁决**。
2. **【骨架内增补确认】** 为执行用户裁决 2/3 的 provider 抽象，拟增补 `shared_core/provider_ports.py`（纯 Protocol）与 `content_factory/providers/{registry,dry_run,real}.py`，**不新增顶层包、不改依赖方向、不改三库/接口/契约口径**——我判断属「落地展开」非「推翻 V1.2 目录树」，请确认。
3. **【本轮存储实例范围】** 本轮只建 A 生产库 + `schema_version`，B 播出库/监控库仅留 DDL 不建连接——请确认此收窄不违「三库边界」。

**架构风险与待确认**：T-13（清元数据抹标，已用顺序铁律+静态护栏+digest 兜底三重防护）、T-14（小众现成件停更 → 上线前 vendor 快照锁版本，本轮 real 未启用故不暴露）、R-1（平台规则冲突，维持「已知并接受」）；性能 QPS/延迟预算、real provider 单批成本上限均标注【待确认】，本轮不编造指标。除上述 3 点外，与产品基线无其他冲突。

---

## 附件 C：主理人裁决（Phase 1 → Phase 2 生效）

| # | 冲突/待裁决点 | 裁决 | 理由 |
|---|---|---|---|
| D-1 | 实施版 §7.5 / §8.2 建议「S1 契约地基试点」vs 用户裁决「八级 Job 全链路闭环」 | **以用户裁决为准**：S1 不单独试点，作为全链路第一段落地 | 用户是本轮需求方，且明确选择「八级 Job 全链路闭环」；文档试点建议是默认推荐，非冻结约束 |
| D-2 | 五索引口径二选一（基线 §7.2 vs 实施版 §6.5） | **主索引按实施版 §6.5**（by_intent/by_role/by_topic/by_intent_role/by_clip_id）；**同时保留基线 §7.2 的 by_keyword/by_kind 作为兼容派生索引**，共 7 个索引输出 | 实施版是工程落地口径，显式 intent/role/topic 为运行时真值；但基线是唯一现行产品基线，不得丢其索引。两者均为 manifest 派生视图，增加 2 个索引不引入新组件、不违 P-7 |
| D-3 | 增补 `provider_ports.py` + `providers/` 子包 | **批准** | 属 V1.2 目录树的落地展开：不新增顶层包、不改依赖方向、不改三库/接口/契约口径 |
| D-4 | 本轮只实例化 A 生产库 + schema_version | **批准** | 符合用户「优先开发内容工厂、仅本地 DRY-RUN」边界；`001_init.sql` 仍完整落 21 表 DDL，B 库/监控库仅留 DDL 不建连接，三库不共享 DB 文件的约束未被破坏 |
| D-5 | v1→v2 importer 深度（产品策略师列 P1、架构师列核心接口） | **本轮实现最小可用 importer**：物化 intent/role/topic + 拒收硬条件 + MAJOR>2 无 validator 整包拒收；完整兼容矩阵（legacy 归类、双写兼容期）留后续 | 保住 V13 验收（物化率 100%）与 V4（拒收），又不过度扩张本轮范围 |
| D-6 | dry-run 产物真值级别 | **采用产品策略师建议默认**：真实落盘、可哈希、可读回的占位产物（ffmpeg lavfi 真调媒体 + sidecar 标识），禁止纯 no-op | 保住 V5/V10/V11 的 dry-run 可判定性，且符合架构师「零契约环节缺失」论证 |
| D-7 | ffmpeg 真调能力 | 本机已核实 ffmpeg 9.0.2 支持 `loudnorm`/`libx264`/`libvpx-vp9`，两 profile 归一化**真调**，作为 DRY-RUN 唯一真实媒体锚点 | 环境实证，无需降级为纯桩 |
