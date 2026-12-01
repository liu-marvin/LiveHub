# 系统 A（内容工厂）/ 系统 B（播出导演）设计基线 V2.0 —— 全无人预设切片直播系统

> **版本补丁说明（2026-11-28）**：用户本日明确推翻本基线「零生成式模型 / 不 LIVE / 不接真实 OBS、DyHub」的范围约束，要求增量实现图片+主题生成、ffmpeg 推抖音 RTMP、Web 切模式，并把 ExifTool / GPU / OBS WS / DyHub / 抖音推流纳入功能实现，合规问题本阶段不作阻塞。本文件作为 **V2.0 历史设计基线**保留，正文中的产品前提与红线陈述不再代表现行范围；现行范围以《功能架构差异报告》第七~十二节及其 P0~P4 行动项为准。下方「尚未编写任何代码」等状态声明同为定稿时点快照。

> 版本：V2.0（Design Baseline Rebuild，重做基线）｜ 日期：2026-11-27
> 输入：V1.1 冻结版 + 三轮拷问裁决（含用户 11 项拍板）+ 7 份原始文档 + `dh_lab/` 代码实证 + 平台规则与法规核查
> 汇编：首席交付架构师（前 8 位成员交付物已归档，V2.0 按新母题重新收敛，不再逐角色会签）
> **取代关系：本文件是唯一现行设计基线；V1.1 降级为历史基线，仅作对照，不再作为开发依据。**
> **状态：设计与计划已定稿，尚未编写任何代码、未执行任何开发。等待用户审核通过开发计划后进入开发阶段。**
> 说明：V2.0 不是 V1.1 的增量补丁。产品前提（全无人 + 100% 预设切片）变更导致合规母题、系统 B 定位、压测对象同时改变，靠打补丁会留下自相矛盾的残留。凡【待确认】均为需用户拍板的决策点（统一见 §20）；默认基线见 §0.4。

---

## 0. 执行摘要

### 0.1 一句话定义

**系统 A 把规则化话术矩阵批量生产成通过离线合规审核的预设切片与不可变资源包；系统 B 是一个只读选片调度器，按弹幕/礼物事件与循环扰动策略从片库里选片播出，不生成任何新文本、新画面；二者仅通过 ContentContract v2 + 不可变版本化资源包 + 单一 ACTIVE 指针耦合。全链路全无人运行，7×24 不停播，紧急制动闸门独立持有停止播出的权力。**

### 0.2 为什么重做而不是修订（母题变更）

| 维度 | V1.1 的隐含母题 | V2.0 的母题 |
|---|---|---|
| 上线合规依据 | 虚拟人注册 + 真人实名 + **真人实时驱动 + 随时可接管** | 全 AI 驱动，无真人接管主体；平台规则冲突**知情接受并显式化** |
| 系统 B 定位 | 在线播出导演：LLM 冷场生成 + 云卡实时渲染 + 在线文本守卫 | **只读选片调度器**：播出侧唯一能做的是「选哪一条」 |
| 内容产生时点 | 部分在播出时实时生成 | **100% 在 A 侧离线生成并审核**，B 侧零生成 |
| 合规拦截位置 | B 侧在线 `output_guard` 同步拦截 | A 侧 `compliance_check()` 每切片强制、不可跳过；B 侧导入逐条复核 |
| 1s SLA 含义 | 1s 内切真人 Scene | **1s 内停止当前切片播出**并切安全态画面 |
| AI 标识 | 画面内显式标识 `z=5` 常驻 | **显式 + 文件元数据隐式 + 平台侧主动声明**双层（P0 硬门禁） |
| 压测对象 | 实时渲染（FPS/RTF/云卡） + 离线批量 | **仅离线批量**（显存 + T_success），实时门禁整块删除 |
| 容量语义 | `≥200 条/晚` 被同时当生产 KPI 与播出覆盖度 | 拆成互不相干的**生产吞吐**与**播出循环特征**两个指标 |
| 值守 | 文档未定义，拷问中曾错误引入「有人/无人分档」 | **不引入任何值守态**，运行形态单一；排班纯属运维 runbook |

> 原设计第一红线来自 V1 PRD 开篇：「抖音要求虚拟人注册 + 真人实名 + 真人实时驱动，不允许完全由 AI 互动」「上线前必须保留真人随时接管通道」；V1 风险表原文「**不做全无人**」；V4 原文「真人实名、实时接管、AI 标识不能外包…上线前提，不是产品选项」。V1.1 的 ComplianceGate、1s SLA、真人 Scene、AI 标识全部长在这条红线上。V2.0 的产品前提把它连根拔了——**这是产品定义与立项前提的冲突，不是设计缺陷**，故必须重做基线而非补章节。

### 0.3 产品定义与上线前置条件（Go 条件第 0 条）

- **目标场景**：抖音带货直播，全无人、7×24、内容 100% 为提前预设并通过离线审核的切片。
- **平台规则现状（已核查）**：抖音《AI 生成内容平台规范暨倡议》要求「使用已注册虚拟人形象直播时，必须由真人驱动进行实时互动，**不允许完全由 AI 驱动进行互动**」；平台对「录播充当直播」按帧级相似度、话术相似度、讲解顺序固定等信号判定。本形态双重命中。
- **法规现状（已核查）**：《人工智能生成合成内容标识办法》（国信办通字〔2025〕2 号，2025-09-01 施行，配套强制性国标同步实施）第三条区分**显式标识**与**隐式标识**，解读明确要求服务提供者在生成合成内容的**文件元数据**中添加隐式标识，第十条要求发布者主动声明并使用标识功能；《直播电商监督管理办法》（2026-02-01 施行）第 37 条要求 AI 生成人物形象**持续提示**且运营者担责。
- **用户裁决**：**知情接受上述风险，不更换上线渠道**。因此：
  1. 规则冲突必须写进 §0 前置条件、§18 风险清单、§12.7 Go 条件，**明确「已知并接受」，不得表述为「设计已合规」**；
  2. 真实感策略（选择性回应、518ms 模拟思考、重复率 73.9%→2.2%）从「体验指标」**重新定性为平台判定风险项**，不再作为卖点，且新增「循环特征」验收；
  3. AI 显式 + 隐式双层标识 + 平台侧主动声明**升级为 P0 硬门禁**（V1.1 只覆盖显式，第三轮拷问曾建议「隐式待法务」，在全 AI 母题下该建议作废）；
  4. 若后续改换到允许数字人直播的平台/私域/非带货场景，DyHub 事件源、商品链路、成本模型与端口契约需整体重选，本基线不覆盖。

### 0.4 默认基线（【待确认】项暂按此推进，用户审核时可改）

| 项 | V2.0 默认基线 | 对应待确认 |
|---|---|---|
| 产品形态 | 全无人、7×24、100% 预设切片、单一运行形态（不引入值守态） | §20-1 |
| 上线定位 | 抖音带货，知情接受平台规则冲突，标识双层 + 平台声明全做 | §20-2 |
| 播出侧 | 只读选片调度器；在线生成链路整块删除 | §20-3 |
| 内容来源 | **全规则化扩容**：模板 × 变量槽 × 表达变体矩阵（纯函数），不引入任何生成式模型 | §20-4 |
| 日更投产 | `APScheduler` 定时自动投产；投产前强制过 `compliance_check()` | §20-5 |
| 库存 | 起步 200 条 + 日更轮换；200 条为**起步库存**非容量承诺 | §20-6 |
| 紧急制动 | 1s 内停止当前切片 → 切含 AI 标识安全态画面，**不停播、不黑屏** | §20-7 |
| 编码基线 | 25fps + `loudnorm=I=-16:TP=-1.5:LRA=11`；两 profile（bake/h264、alpha/vp9-yuva） | §20-8 |
| 契约 | 接受 1.0→2.0 breaking change，validator registry + importer + 双写兼容期 | §20-9 |
| 存量 30fps | 标 `legacy-v1-30fps`，只可读、禁新产、禁跨 spec 拼接 | §20-10 |
| 多直播间 | 本期不做，仅预留 room_id（默认 "default"） | §20-11 |
| 架构 | shared-core + A/B 两进程独立部署；console 单一壳；不合并、不引入 Celery/K8s | §20-12 |
| 意图真值 | `semantic.intent/role/topic` 显式字段为运行时真值，importer 物化；intent_taxonomy 单一映射源；确定性代码 | §20-13 |
| bundle | 不可变版本目录 + 单一 ACTIVE 指针一次 replace + FS 权威 + 保留 7 天 | §20-14 |
| 备份 | **本期不做**；三处「DB 可举证」改为「在 DB 完好期间」best-effort，风险已接受 | §20-15 |
| 告警路线 | 现成件优先：supervisord/launchd + healthchecks.io + Alertmanager；自研四类业务探针保留 | §20-16 |
| 容量 | `N_max = 16524 / T_success`，**显式 C=1（单路串行）**；`T_success≤82s` → 日更 ≥200 条；108s 仅理论上限 | §20-17 |
| 720 真规显存 | FlashHead≤7000MB、TTS Q8≤2500MB；物理硬顶<8GB、开发目标≤7.5GB（**A 侧离线批量门禁**） | §20-18 |
| 720 未过处置 | halt → 换云卡/API → 重定日更承诺 | §20-19 |
| 授权撤销 | hard_offline 硬下线；弹幕日志按「采纳/播放事件 + 昵称脱敏」 | §20-20 |
| 切片时长常量 | 8s/条，作为容量计算常量入库 | §20-21 |

### 0.5 三问结论速览（本基线相对 V1.1 的新增答案）

**① 遗漏点**：V1.1 的 44 条评审只覆盖了「原型缺工程骨架」；V1.1 补全动作本身新欠 10 项债——进程守护/自愈零命中、断网时告警与故障同网线、备份/恢复零命中、AI 标识只覆盖显式、审计无 `env` 列、时钟基准零命中、无 DDL 迁移、VACUUM 线上调度、告警方案三处口径并存、容量公式隐含 `C=1` 未写明。更上位的一条是**产品前提与立项红线冲突**（§0.3），此前三轮评审均未列为待确认项。V2.0 全部闭环。

**② 现成可直接用的方案**：V1.1 已用 SQLite(WAL)、webhook、pydantic-settings、ffmpeg、OBS、DyHub、FastAPI。V2.0 新增 4 个且**不自研**：`supervisord`（Linux）/ `launchd`（Mac）管进程崩溃拉起与开机自启；`healthchecks.io` dead-man's switch 管探针自身存活（断网时靠「心跳消失」判定，比本地外推更可靠）；`Alertmanager` grouping + inhibition + route 管聚合/抑制/静默；`APScheduler` 管 A 侧定时自动投产。另 `litestream` / `sqlite3 .backup` 已评估，用户裁决本期不用（§20-15）。

**③ 重复造轮子**：最重的一处不是代码重复，而是**为不存在的能力建了一整套系统**——V1.1 给播出侧配了 L3 LLM、云卡 4090 实时渲染、`output_guard`、FPS/RTF 实时门禁、B 侧成本账与 720 真规压测矩阵，而系统 A 的 PRD 第 262 行自己写着「**播出侧唯一能做的是选哪一条**」。整条链路连同降级树、门禁、成本模型一起删除。次重的是 V1.1 自研的 `repeat_count` 聚合 + 游标 + 冷热分层，正是 Alertmanager 原生能力；「自监控＝自己上报自己」也是 healthchecks.io 的现成语义。第三处是评审过程自身：拷问中曾被凭空引入「值守态」并连叠状态/存储/审计/验收四层，已由用户一句话戳破并整体撤回（§1.4）。

### 0.6 当前上线裁断

**当前状态 = No-Go**。平台规则冲突为已知并接受但非已解决；合规闸门（紧急制动）尚未代码化；离线批量压测无真数；双层标识未落地。达到 §12.7 的 Go 条件后方可上线。

### 0.7 V2.0 相对 V1.1 的裁决清单（冻结口径）

**一、用户已拍板（11 项，不再复议）**

| 编号 | 裁决点 | 终值 | 落点 |
|---|---|---|---|
| U-1 | 播出侧预设边界 | 只选片，在线生成全删 | §5.5 |
| U-2 | 上线定位 | 抖音带货，知情接受风险 | §0.3 |
| U-3 | 紧急制动终态 | 切安全态画面，不停播 | §6.4 |
| U-4 | 库存规模 | 起步 200 条 + 日更轮换 | §4.7 |
| U-5 | 内容来源 | 全规则化扩容，不引入生成式模型 | §4.2 |
| U-6 | 告警与自愈路线 | 现成件优先，只留业务探针 | §11.1 |
| U-7 | 断网本地行为 | 切本地安全态继续播 | §11.3 |
| U-8 | 备份 | 本期不做，改承诺措辞 + 风险已接受 | §8.9 |
| U-9 | DRY-RUN 审计隔离 | 加 `env` 列，CP-09 分母只取 LIVE | §8.3/§12.3 |
| U-10 | AI 标识范围 | 显式不动 + 平台声明；隐式在全 AI 母题下升级 P0 必做 | §2.4 |
| U-11 | 值守态 | **不存在**，用户明确不再讨论；单一运行形态 | §1.4 |

**二、技术裁定（不需用户决策，已定版）**

| 条目 | 终版口径 |
|---|---|
| 合规前移 | 删 B 侧 `output_guard`；A 侧 `compliance_check()` 每切片强制、不可跳过；审核标记写 manifest；B 侧导入逐条复核 |
| 状态机 | `HUMAN`/`HOLD` → `EMERGENCY_STOP`/`SAFE`/`AI_LIVE`；`takeover` 保留兼容别名 + `action_kind` 列区分，不动 8 类 event_type |
| 失效枚举 | `output_guard_block` 等 DDL 枚举**保留但不再写入**，避免 ALTER 造成存量审计断裂 |
| 时钟基准 | 耗时用 `time.monotonic_ns()` 差值；事件时刻用 `time.time_ns()`；`/api/audit` 时序真值改自增 `audit_id`，不再依赖 `occurred_at` 排序 |
| DDL 演进 | 新增 `schema_version` 表 + 幂等 migration 脚本，启动前校验；迁移只在 DRY-RUN 窗口执行（SQLite 改列需建新表→拷贝→rename，期间锁库） |
| VACUUM | 30 天滚动删除用 `DELETE` + 惰性复用页；`VACUUM` 只在维护窗口执行，禁止线上调度 |
| 容量 | 公式显式标注 `C=1`；8s/条作为常量入库；`W=6h` 改标为「日更生产窗口」，不再被读作播出窗口 |
| 告警表 | `alert_event` 降级为 append-only 触达流水表（不再承担聚合/游标/冷热分层）；加 `channel`（webhook/deadman）字段举证触达路径 |
| 故障注入 | 新增「断网／上行中断」为第 6 类；≤2 分钟触达分「网络可达：webhook 计时」与「断网：外部死人开关检测延迟」两种举证 |
| 三量口径 | `latency_ms` = handler 入口 → OBS 生效，CP-09 唯一验收口径；`elapsed_ms` 同源同值仅面板；`e2e_ms` 前端观测不参与 SLA |
| P99 SQL | SQLite 用窗口函数 `ROW_NUMBER + COUNT OVER + CEIL`；50 样本取最大值 = 零容忍；V2.0 追加 `AND env='LIVE'` |
| 身份四列 | `actor/actor_role/actor_source/occurred_at` 全 NOT NULL；合规事件 `actor_role ∈ {operator, gate}`，出现 `scheduler` 判 FAIL |
| 壳路由 | `CONSOLE_API_BASE` 恒 8765；bundle import/rollback 强制转 B-core（最长前缀优先）；debug 端点仅 DRY-RUN/灰度开放，LIVE 关闭 |
| 错误判定 | HTTP 状态码 + 业务 `code` 双判定；壳转发保留上游 code |
| 工作量重估 | P0 70–85、P1/P2 15–22、合计约 **85–107 人天**（原 80–127，净降仅 15–20%）——删在线链路省下的人天被「反循环 / 双层标识 / 自动投产」吃掉大半，**结构变了、总量没大幅变** |

---

# 第一部分：系统设计

## 1. 设计原则与变更落实

### 1.1 八条设计原则（所有模块、接口、测试必须遵守）

| 编号 | 原则 | 含义 |
|---|---|---|
| P-1 | 依赖铁律 | shared-core 不依赖 A/B；A、B 只依赖 shared-core；console 只是壳；禁止循环依赖 |
| P-2 | 单一事实源 | ContentContract v2 是元数据唯一真值；manifest/dispatch_index 为可重建派生视图 |
| P-3 | 参数与状态分离 | PolicyConfig 热更新不得重置 SessionMemory / cooldown / 播出状态 |
| P-4 | 合规不可绕过（**V2.0 改写**） | 紧急制动 / AI 双层标识 / 平台声明独立于调度链路；**所有文本在 A 侧离线审核后固化，播出侧无任何生成能力** |
| P-5 | 幂等优先 | 所有跨进程／可重放入口必须有幂等键，重试不得重复扣费／写合同／调度 |
| P-6 | 现成轮子优先 | ffmpeg / OBS / DyHub / FastAPI / SQLite / supervisord / launchd / healthchecks.io / Alertmanager / APScheduler / pydantic-settings 直接用；排除 Wav2Lip / DouyinLiveWebFetcher / openblive / 赛博小雅代码 |
| P-7 | 不过度设计 | 不引入 Celery/K8s、不合并 A/B、本期不做多房间（仅预留 room_id） |
| P-8 | **预设 100%（V2.0 新增）** | 播出侧只读片库；任何「播出时生成文本/画面」的设计一律拒收；内容多样性全部在 A 侧离线解决 |

### 1.2 V1.1 的 44 条评审意见在 V2.0 的存续状态

> V1.1 已把 44 条逐条落实。V2.0 因母题变更，对其中 9 条做处置，其余 35 条原样继承（继承部分不再重复列表，以 V1.1 §1.2 为准）。

| 原编号 | 原落实内容 | V2.0 处置 | 原因 |
|---|---|---|---|
| 1 | monitor+alerter（B）+ 四类探针、分级 webhook | **改**：改为现成件优先，独立进程 + 四类业务探针保留，聚合/抑制/自监控交 Alertmanager + healthchecks.io；新增第 6 类断网注入 | 自研聚合是重复造轮子；断网时 webhook 与故障同网线 |
| 2 | bench_gate 四项门禁（显存/FPS/RTF/30min） | **改**：删 FPS 实时门禁；RTF 保留为离线批量门禁；720 真规复测语义从「实时放行」改为「离线批量放行」 | 不再有实时渲染对象 |
| 7 | ComplianceGate 独占 OBS 写 + watchdog + 1s 接管打点 | **改**：语义重写为紧急制动（§6）；打点链路与 SLA 数值不变 | 无真人可切，切真人 Scene 指向空场景 |
| 8 | `output_guard` 在线三规则拦截 | **删**：整章删除，合规前移到 A 侧离线 `compliance_check()` | 播出侧零文本生成，在线守卫是死代码 |
| 10 | 全局失败降级总树（含云卡→4060→人工接管） | **改**：删云卡实时兜底与「人工接管」末级；保留「全程基线循环兜底、永不黑屏」 | 降级对象不存在 |
| 19 | cost_ledger 成本归属（云卡归 B） | **改**：删 B 侧云卡与 LLM 成本账，仅保留 A 侧批量生产/存储 | 成本对象不存在 |
| 24 | 去标识化 + 弹幕 Prompt 注入防护 + 实验归因 | **删**：前两项随在线 LLM 一起消失；实验归因降级 P2 | 无在线 LLM、无弹幕送模型 |
| 26 | DyHub 主备 + LiveTap + 游客态 | **保留并补**：断网时切本地安全态；主备失败不再回「人工事件源」，改为「仅基线循环 + 告警」 | 无人工事件源 |
| 27 | 组合切片语气连贯 | **保留并升级**：预设内容多样性全靠五索引与组合选片，权重由 P2 升为 P0 | 播出侧只能选片，组合是唯一多样性来源 |

### 1.3 三轮拷问裁决记录（含作废项显式标注）

| 轮次 | 分支 | 结论 | V2.0 状态 |
|---|---|---|---|
| 第 1 轮 | ① 运行形态与值守模型 | 曾选「混合分时段」，后经用户质疑由主理人**整体撤回**：系统本无值守态，通用「无画面→回基线循环」兜底已覆盖 | **全部作废**，见 §1.4 |
| 第 1 轮 | ② 告警与自愈 | 现成件优先，只留四类业务探针 | 采纳（§11） |
| 第 1 轮 | ② 断网行为 | 切本地安全态继续播；补第 6 类注入；外部死人开关为主 + 本地 webhook 为辅 | 采纳（§11.3） |
| 第 1 轮 | ③ 数据可恢复性 | 本期不备份；DDL 迁移、单调钟/墙钟分离、VACUUM 移出线上窗口按技术裁定 | 采纳（§8.6–8.9） |
| 第 1 轮 | ④ 合规举证真实性 | `env` 列 + CP-09 分母只取 LIVE | 采纳（§8.3/§12.3） |
| 第 1 轮 | ④ AI 标识物理载体 | 曾建议「隐式待法务」 | **被第 2 轮推翻**：全 AI 母题下隐式升级 P0 必做 |
| 第 1 轮 | ⑤ 容量隐含假设 | `C=1` 显式标注 | 采纳（§4.8） |
| 第 2 轮 | ① 预设边界 | 只选片，在线生成全删 | 采纳（§5.5） |
| 第 2 轮 | ③ 上线定位 | 抖音带货，知情接受风险；双层标识 + 平台声明全做 | 采纳（§0.3/§2） |
| 第 2 轮 | ② 闸门重定义 | 紧急制动 + 安全态画面 + 合规前移 | 采纳（§6） |
| 第 2 轮 | ④ 容量重算 | 生产吞吐与播出循环特征拆成两个指标 | 采纳（§4.8/§5.3） |
| 第 2 轮 | ⑤ 删减与重估 | 85–107 人天；修正「显著下调」的直觉误判 | 采纳（§14） |
| 第 3 轮 | 用户前提澄清 | 全无人、预设切片、不再讨论有人/无人 | 采纳为 §0.1 产品定义 |

### 1.4 被整体撤回的分支：值守态（留痕，防止复发）

拷问第 1 轮曾凭空引入「有人/无人值守态」维度，并连叠 `session_state.attendance`、禁热更新、心跳超时降级、Scene 分档、`target_scene` 审计字段、第 9 类 `event_type`、CP-09 分母拆分共 7 项机制。用户指出「这是一套无人直播系统」后，核对文档确认：

- 原始 PRD 与 V1.1 全文 `值守` / `时段` / `班次` / `运行模式` 零命中，系统本无此概念；
- 「切真人 Scene 会黑屏」的判断漏看了已有机制：任何模式「无画面」超阈值即回基线循环 + 末帧兜底 + 零黑帧验收，通用兜底接得住，无需为「无人」单开 Scene 路由；
- 流程 6 的触发源本就含敏感话题命中、watchdog 超时强制等**自动触发**，1s 生效与「人在不在」无关。

**结论：`真人接管` 是一个随时可用的动作，不是一个需要判定的状态。** 上述 7 项机制全部作废，不进入 V2.0 任何章节；「混合分时段」降级为纯运维排班（on-call 表 / 告警接收人名单），写进 runbook，不占设计章节、不进状态机、不进审计 schema。这条留痕同时是对 P-7「不过度设计」的实证：**为局部便利加一层，再为这一层加一层，与原设计「三套控制台」「四轨元数据」是同一种病。**

---

## 2. 产品定义与平台合规前置

### 2.1 系统定义与边界

| 项 | 定义 |
|---|---|
| 系统 A | 离线内容工厂。规则化话术矩阵 → 批量 TTS/渲染 → 每切片强制合规审核 → 打包不可变资源包。GPU 独占，日更生产窗口 6h |
| 系统 B | 只读选片调度器。事件接入 → 意图识别（确定性代码）→ 五索引选片 → 双缓冲播出 / 基线循环。Mac 纯 CPU，7×24 常驻，零 AI 推理、零 GPU |
| 唯一耦合 | ContentContract v2 + 不可变版本化资源包 + 单一 ACTIVE 指针 |
| 不在范围 | 多直播间实体、多平台、实时画面生成、在线文本生成、真人接管、Celery/K8s、全量转码 |

### 2.2 与 7 份基线文档首要红线的冲突（原文留存）

| 来源 | 原文 | V2.0 处置 |
|---|---|---|
| V1 PRD 开篇 | 「抖音要求虚拟人注册 + 真人实名 + **真人实时驱动，不允许完全由 AI 互动**」「上线前必须保留真人随时接管通道」「**不是用来规避平台监管**」 | 前提冲突，显式化（§0.3） |
| V1 风险表 | 「抖音判虚拟人代播违规｜高｜缓解：真人实名 + 实时可接管 + 虚拟人注册 + AI 标识；**不做全无人**」 | 已知并接受，风险清单 R-1 |
| V4 六问详解 | 「真人实名、实时接管、AI 标识不能外包…**上线前提，不是产品选项**」 | 前两项失效，第三项（AI 标识）升级 P0 |
| 系统 A PRD 第 262 行 | 「**播出侧唯一能做的是选哪一条**。所以同一句脚本必须提前备好多种表达版本」 | 与 V2.0 前提一致，升为 P-8 设计原则 |

**风险结构反转（必须记录）**：V1 里「选择性回应、518ms 模拟真人思考、重复率 73.9%→2.2%」这套真实感策略自称「降低机械感、提升观看体验」，并特意声明「不是用来规避平台监管」；在 100% 预设循环前提下，它会被平台读成**规避录播检测**。因此 V2.0 把该策略从「体验卖点」重定性为「平台判定风险项」，并新增循环特征验收去主动缓解（§5.3），不再用 2.2% 当卖点写。

### 2.3 责任定位与义务清单

- **自营直播间**：本系统运营者即内容发布者、AI 服务使用者，承担《直播电商监督管理办法》第 37 条的运营者责任。
- **平台侧主动声明**：开播时按平台提供的 AI 内容标识功能申报，写进运维 runbook（发布者义务，非代码实现）。
- **显式标识**：画面内 `z=5` 常驻、visible=true、不可隐藏；100 次隐藏尝试成功 = 0；紧急制动安全态画面同样必须含标识。
- **隐式标识**：切片文件元数据写入生成合成标识，落 `UNIFIED_SPEC v2` 字段 + A 侧打包写入 + manifest 标记 + QC 逐条校验；B 侧导入复核。
- **持续提示**：7×24 全时段，无例外、无豁免、无分档。

### 2.4 AI 双层标识 P0 硬门禁（V2.0 新增）

| 层 | 实现位置 | 校验点 | 失败处理 |
|---|---|---|---|
| 画面内显式 | B 侧 OBS 图层（经 ComplianceGate 独占写） | 周期 5s `check_ai_label()` + 每次场景切换后 | 自动恢复 + 拒收本帧 + 审计 `result=restore` + P0 告警 |
| 文件元数据隐式 | A 侧打包 `BundleBuilder` | QC 逐条校验 + B 侧导入逐条复核 | 缺标识整包拒收、维持旧包 |
| 平台侧主动声明 | 运维 runbook（开播动作） | 上线检查单人工签核 | 未声明不得开播（Go 条件） |

> V1.1 的「AI 标识不可隐藏」红线**只覆盖显式标识**，V2.0 明确不得把它误读为已满足全部标识义务。

### 2.5 真实感策略的重新定性与循环特征验收

| 原指标 | V2.0 定性 | 处置 |
|---|---|---|
| 选择性回应 | 平台判定风险项 | 保留机制，不作为卖点 |
| 518ms 模拟思考 | 平台判定风险项 | 保留机制，不作为卖点 |
| 重复率 73.9%→2.2% | **口径失效**：按「每 20s 抛一次话题、8h 共 200 次、15 分钟窗口」测得，与 8s 基线轮播不同量纲，不得外推 | 从文档 KPI 中移除 |
| 新增：循环特征 | 风险缓解验收项 | 同一 `clip_id` 最小重播间隔、序列打散、每场开场/收尾变体、背景/贴片/机位节奏扰动；帧级/话术级相似度抽样 + 固定讲解顺序检测 |

---

## 3. 总体架构

### 3.1 分层架构图（V2.0 重画）

```mermaid
graph TB
    subgraph CORE["shared-core 共享内核（源码级共享，不依赖 A/B）"]
        SPEC["unified_spec.py 25fps+loudnorm+两profile+隐式标识字段"]
        CT["content_contract.py v2 schema/兼容矩阵/显式 intent·role·topic/审核标记"]
        REG["ref_data_registry.py 资产版本化 intent_taxonomy/compliance_lexicon/话术模板"]
        COMP["media_compositor.py 离线合成+兼容检查+SceneRegistry"]
        VT["variable_template.py 变量槽填充（规则化扩容核心）"]
        RB["render_backend.py 收敛为 A 侧单一 batch 后端（删 preload/rpc/stream）"]
        DI["dispatch_index.py 五索引+版本指针+read-copy-verify+回滚+引用计数"]
        MF["manifest.py 派生视图（含每切片审核标记）"]
        CG["compliance_guard.py 收敛为 A 侧离线 compliance_check（删 output_guard）"]
        PC["policy_config.py 参数与状态分离"]
    end

    subgraph A["系统A 离线内容工厂（独立进程，GPU 独占，日更窗口）"]
        A1["job_orchestrator 八级Job+幂等+断点续跑+batch_id"]
        A2["APScheduler 定时自动投产 → 投产前强制 compliance_check"]
        A3["规则化扩容矩阵 模板×变量槽×表达变体（纯函数，无生成式模型）"]
        A4["batch TTS/渲染 + normalize.py 单一入口"]
        A5["QC 按profile校验+重算媒体sha256+隐式标识逐条校验"]
        A6["BundleBuilder 不可变版本目录+CHECKSUMS 覆盖媒体"]
        A7["bench_gate/cost_ledger(A)/license_ledger/库存周转"]
        A8["profile: console-A"]
    end

    subgraph B["系统B 只读选片调度器（独立进程，Mac 纯 CPU，7x24）"]
        B1["event_adapter DyHub/LiveTap 主备+去重 H(source|dedup_id)"]
        B2["context_policy 消费显式 intent/role + 五索引组合选片"]
        B3["scheduler 优先级队列+双缓冲+基线循环+序列打散+末帧兜底"]
        B4["ComplianceGate 紧急制动闸门：独占 OBS 停止权+watchdog+双时间戳"]
        B5["安全态画面源（含 AI 显式标识，预置静态/循环）"]
        B6["SessionMemory/cooldown 状态注入+SQLite 落盘"]
        B7["profile: console-B"]
    end

    subgraph INFRA["基础设施层（A/B 共用）"]
        I1["SQLite(WAL) 21表：A生产库 / B播出库 / 监控库独立"]
        I2["配置与密钥 pydantic-settings + KMS"]
        I3["audit_event 27列 append-only + alert_event 触达流水"]
        I4["现成件：supervisord/launchd 守护 + healthchecks.io 死人开关 + Alertmanager 聚合"]
        I5["四类业务探针（健康/业务/合规/切换失败）"]
    end

    subgraph CONSOLE["console 壳（单一进程，两 profile，8765）"]
        CS["console_shell + /api 前缀 + trigger_workbench 退内核库"]
    end

    CORE --> A
    CORE --> B
    A --> INFRA
    B --> INFRA
    CS -.console-A profile.-> A
    CS -.console-B profile.-> B
    A -.不可变版本化资源包 + ContentContract v2（唯一耦合点）.-> B
```

**依赖方向铁律**：shared-core 不依赖 A/B；A、B 依赖 shared-core；console 只是壳；禁止循环依赖。**B 侧不存在任何指向 shared-core 之外生成能力的调用边。**

### 3.2 模块清单（含删除标注）

| 模块 | 归属 | V2.0 职责 | 状态 |
|---|---|---|---|
| unified_spec.py | shared-core | 编码基线、schema_version、两 profile、**隐式标识元数据字段** | 改造 |
| content_contract.py v2 | shared-core | 契约 schema/校验/兼容矩阵、显式 intent/role/topic、**审核标记** | 改造 |
| ref_data_registry.py | shared-core | 资产版本注册表 + intent_taxonomy + compliance_lexicon + **话术模板/变量槽词表** | 改造 |
| media_compositor.py | shared-core | 离线合成/兼容检查/SceneRegistry 单一实现（删在线图层实时合成） | 合并 |
| variable_template.py | shared-core | 变量槽填充单一实现，**规则化扩容核心** | 合并 |
| render_backend.py | shared-core | **收敛为 A 侧单一 batch 后端**；删 BackendRouter 与 preload/rpc/stream 三模式 | 缩编 |
| dispatch_index.py | shared-core | 五索引、版本指针、read-copy-verify、回滚、引用计数 | 保留 |
| manifest.py | shared-core | 由合同编译的派生视图，**含每切片审核标记与隐式标识标记** | 改造 |
| compliance_guard.py | shared-core | **收敛为 `compliance_check()` 离线逐切片审核**；删 `output_guard` | 缩编 |
| policy_config.py | shared-core | PolicyConfig 集中参数，热更新与运行时状态分离 | 保留 |
| job_orchestrator + APScheduler | 系统A | 八级 Job、幂等、断点续跑、**定时自动投产** | 改造+新增 |
| 规则化扩容矩阵 | 系统A | 模板×变量槽×表达变体，纯函数，日更话术来源 | 新增 |
| bench_gate / cost_ledger / license_ledger / 库存周转 | 系统A | 压测门禁、A 侧成本记账、授权台账、日更率与老片退役 | 改造 |
| BundleBuilder | 系统A | 不可变版本目录打包、CHECKSUMS 覆盖媒体、**隐式标识写入** | 改造 |
| event_adapter | 系统B | DyHub/LiveTap 主备、去重、Cookie 失效告警 | 保留 |
| context_policy / scheduler | 系统B | 显式 intent/role 消费、五索引组合选片、优先级队列、双缓冲、**序列打散** | 改造 |
| ComplianceGate | 系统B | **紧急制动闸门**：独立于调度器、独占 OBS 停止权、watchdog、双时间戳 | 语义重写 |
| 安全态画面源 | 系统B | 预置含 AI 标识的静态/循环画面，制动终态 | 新增 |
| monitor+alerter | 独立进程 | 四类业务探针；聚合/抑制/自监控交现成件 | 缩编 |
| console_shell | console | 单一壳 + 两 profile + /api 前缀 | 保留 |

**V2.0 明确删除的模块/能力**：`TopicAgent` 与 LLM 三层供给的 L3 层、弹幕去标识化与 Prompt 注入防护（随在线 LLM 消失）、`output_guard` 三规则、`BackendRouter` 与云卡 4090 `preload→rpc→stream`、B 侧 `render_backend` 三模式与实时降级树、真人 Scene / 绿幕 / `switch_to_human` / `HUMAN` / `HOLD`、B 侧云卡与 LLM 成本账、`/hold`·`/resume` 语义、FPS 实时门禁、值守态及其 7 项衍生机制。

### 3.3 进程清单与守护（V1.1 遗漏，V2.0 补齐）

| 进程 | 端口 | 守护方式 | 崩溃行为 |
|---|---|---|---|
| A-core（内容工厂） | 8767 | supervisord（Linux）/ launchd（Mac） | 自动拉起；从 SQLite `job_stage_event` 断点续跑 |
| B-core（选片调度器） | 8766 | 同上 + **最高优先级重启策略** | 自动拉起；恢复后先回基线循环再恢复事件响应 |
| DyHub adapter | 8757 | 同上 | 自动拉起；连续失败切 LiveTap |
| monitor/alerter | 独立 | 同上 | 自动拉起；自身存活由 healthchecks.io 死人开关兜底 |
| console 壳 | 8765 | 同上 | 自动拉起；壳挂不影响播出与告警 |
| OBS | WS 4455 | 同上 | 自动拉起；`无画面 > 阈值` 通用兜底接住 |

> V1.1 全文 `supervisor`/`systemd`/`launchd`/`自愈`/`拉起` 零命中——5 个进程宣称 7×24 常驻却无人负责拉起；「自监控＝自己上报自己」在断网时必然失效。V2.0 用现成守护件 + 外部死人开关双层解决。

### 3.4 部署拓扑（prod_hybrid，V2.0 删云卡）

- **Mac M3 决策层**：事件接入、策略决策、选片调度、OBS 控制、console 壳、监控探针——**零 AI 推理、零 GPU**，7×24 常驻。
- **Windows + 4060 8G**：夜间/日更窗口批量生产（TTS/渲染/抠像），GPU 独占，批内串行 `C=1`；离线为默认口径。
- **云卡 4090**：**删除**。仅在 720 真规显存超阈值时作为「换后端」的待评估退路（§20-19），不进入常态拓扑、不产生按秒计费。
- **基础设施**：SQLite 三库边界（A 生产库 / B 播出库 / 监控库，互不共享 DB 文件，靠 bundle 单向流转）；对象存储承载 alpha 切片（成本归 A）。

---

## 4. 系统 A：离线内容工厂（V2.0 重心）

> V2.0 的工作重心从「B 侧在线生成」整体转移到「A 侧内容多样性 + 合规」。删掉在线链路省下的人天，大半被反循环、双层标识、自动投产吃掉，这是工作量净降只有 15–20% 的根本原因。

### 4.1 八级 Job 全流程（继承 V1.1 流程 1，改动 3 处）

**步骤**：`APScheduler` 定时触发 / 运营手工补料（两者共用 `batch_id` 客户端 UUID）→ 生成 job_id → `DRAFT → SCRIPTED → TTS_DONE → RENDERED → NORMALIZED → COMPOSED → QC_PASSED → PUBLISHED`；每级先写 `job_stage_event`（幂等键 `H(job_id|stage|attempt)`）再推进；失败 attempts+1，≤2 回该级重跑，超限 FAILED。

**V2.0 三处改动**：
1. `SCRIPTED → TTS` 之前插入**两道串行硬卡点**：`bench_gate`（离线批量门禁）→ `compliance_check()`（逐切片合规审核），任一不过则该条 FAILED，不进入 TTS，不产生成本；
2. 投料默认由调度器自动发起，`POST /api/batch` 保留为人工补料/重跑入口；
3. `PUBLISHED` 前写文件元数据隐式标识并纳入 CHECKSUMS。

**【边界条件】**：8–120 字、3–8 秒切片（容量常量按 8s 计）；20 条/批；单条失败不拖垮批次；每级可独立调用纯函数；跨 spec 不得拼接；attempts≤2；`C=1` 批内串行、GPU 独占。
**【异常场景】**：TTS/渲染失败→幂等重试不重复扣费；QC 命中黑帧/静音/缺隐式标识→单条 FAILED 非整批回滚；厂商 API 挂→降级本地 4060→放弃该条并告警（不阻塞批次）；压测不过 gate→halt 投产、告警、评估换后端；进程重启→从 SQLite stage 断点续跑（`input_hash` 判定输入是否变化）；审核未通过→该条永不入库、永不打包。

### 4.2 内容来源：全规则化扩容矩阵（U-5 定版）

**不引入任何生成式模型**。日更 200 条的话术全部由纯函数矩阵组合产生：

```
切片文本 = 话术模板(template_id, tone, expression)
         × 变量槽(商品名 / 卖点 / 称呼 / 价位档 / 场景 / 时间问候)
         × 表达变体(同义改写组 / 语序组 / 语气组 / ack·core·tail·repeat 角色组)
```

- **载体**：`ref_data_registry` 新增「话术模板 / 变量槽词表 / 表达变体组」三类版本化资产，`variable_template.py` 为唯一填充入口，`topic_engine.expand()` 为唯一展开入口（均为确定性代码）。
- **复用现有能力**：A-F15 `expression_variants.py`、`topic_engine.py`、`intent_taxonomy` 映射表，无需新建模型服务。
- **多样性上限由词表规模决定**：`组合数 ≈ 模板数 × ∏(槽位取值数) × 变体组数`；日更 200 条要求矩阵容量有 ≥3× 余量，否则重复特征会直接升高平台录播判定风险（§5.3）。
- **代价（明确接受）**：需持续人工维护商品/卖点/称呼词表；词表质量即内容质量上限；不产生「开放问题自由回答」能力——该能力在预设 100% 前提下本就不存在。
- **合规优势**：全部文本离线可枚举、可全量审核、可复核、可归因到 `template_id + 槽位取值 + 变体组版本`，不存在幻觉与 Prompt 注入面。

### 4.3 自动投产调度器（U-4 依赖，V1.1 遗漏）

- **现成件**：`APScheduler`（`CronTrigger` / `IntervalTrigger`），不自建调度循环。
- **触发**：日更生产窗口内按批次触发（默认 6h 窗口、每批 20 条），窗口与批次由 `policy_config` 配置，**不写代码常量**。
- **强制顺序**：调度器 → `compliance_check()` 全量通过 → `bench_gate` 门禁通过 → 才写 `content_batch` 并下发 Job。
- **幂等**：每次触发生成 `batch_id`（客户端 UUID 语义），命中返回原 `job_ids[]`；进程重启不重复投产。
- **失败行为**：单批失败不影响下一批；连续 N 批失败（建议 3）触发告警并暂停自动投产，转人工补料；**绝不因调度失败跳过审核**。
- **审计**：每次自动投产写 `audit_event`（`event_type=policy_change` 兼容承载 / `actor_role=gate` / `env` 由服务端写）。

### 4.4 每切片强制离线合规审核（V1.1 `output_guard` 的替代）

V1.1 的在线 `output_guard` 三规则**整章删除**，规则本身前移到 A 侧并改为「每切片、不可跳过」：

| 规则 | V2.0 落点 | 判据 |
|---|---|---|
| 广告法词库 | `compliance_check()` 读 `compliance_lexicon`（单一词库，按 priority 降序首个命中） | 命中即该条 FAILED |
| 商品数字一致性 | 价格/规格/功效由商品库注入变量槽，文本数值与商品库比对 | 不符即判编造，FAILED；矩阵不提供「自由填数字」槽位 |
| 敏感话题黑名单 | 政治/医疗功效/投资回报/违法/人身攻击 | 命中 FAILED，且**不进入 bundle** |

- **审核标记**：`compliance_check()` 通过后写 `compliance.review{lexicon_version, check_result=pass, checked_at_ms, checker='offline_gate'}`，编译进 manifest；B 侧导入时逐条复核，缺标记或 `check_result≠pass` → **整包拒收、维持旧包**。
- **不可跳过**：代码层断言 `review` 存在且为 pass 才允许进入 `COMPOSED`；无「测试跳过」开关；DRY-RUN 走同一套检查，仅 `env` 不同。
- **抽检**：`qc_review` 保留 5% 人工抽检，抽检不通过可回溯到 `template_id + 槽位取值` 批量下架同组切片。

### 4.5 AI 隐式标识写入（U-10，V2.0 新增）

- `UNIFIED_SPEC v2` 新增 `implicit_label` 字段（生成合成内容标识，含生成方/生成时间/内容 ID 摘要），由 `BundleBuilder` 在打包时写入**每个切片文件的元数据**；
- manifest 增加 `implicit_label_present` 逐条标记；
- QC 逐条校验元数据可读且字段齐全；B 侧 importer 重算媒体 SHA-256 时同步复核；
- 缺失或校验失败 → 整包拒收。与显式 `z=5` 共同构成 §2.4 的 P0 硬门禁。

### 4.6 编码基线与 QC

- **默认基线**：25fps + `loudnorm=I=-16:TP=-1.5:LRA=11`；AAC 48kHz 128k；seam 判据统一 `≥350ms`（首尾中性姿势 ≥350ms + 200ms 交叉淡化）。
- **两 profile**：`bake/h264`（H.264 MP4）与 `alpha/vp9-yuva`（VP9 yuva420p WebM）各自规定帧率/音轨/响度，QC 分 profile 校验，alpha 不再误报。
- **存量 30fps**：标 `legacy-v1-30fps`，只可读、禁新产、禁跨 spec 拼接。
- **单一实现**：`normalize.py` 为唯一归一化入口（并入 `clip_factory.finalize` 的独立实现）。
- **CHECKSUMS 覆盖实际媒体**：`BundleBuilder.build()` 对 clips/ 实际文件重算 SHA-256 写入，不再只覆盖 `contracts/`。

### 4.7 库存周转与循环扰动素材（U-4）

| 项 | 口径 |
|---|---|
| 起步库存 | 200 条，**起步库存**非容量承诺；不承诺「播 24h 不重样」 |
| 日更率 | 日更 ≥200 条（生产吞吐 KPI），老片按 `retired_at` 退役 |
| 老片退役 | 按播放次数/上架时长/抽检结果淘汰，退役切片从 ACTIVE bundle 移除并保留 hash 归档 |
| bundle 轮换 | 按版本轮换 ACTIVE（沿用不可变目录 + 单一指针 + 7 天保留），避免「每晚新产 200 条但永远只播旧包」 |
| 循环扰动素材 | 每场开场/收尾变体、背景/贴片/机位节奏扰动切片，由 A 侧一并预生成并过审 |
| 已知风险 | 200 条 × 8s 基线轮播 → 约 10800 播次/天 → 每条每天重复约 54 次（§4.8）；作为 R-2 写进 §18，不隐瞒 |

### 4.8 产能与容量口径（V2.0 修正量纲错误）

**指标一：生产吞吐（A 侧，唯一硬承诺）**

```
N_max = W × U × S / T_success × C
其中 W = 6h = 21600s  ← 日更生产窗口（不是播出窗口）
     U = 0.85（设备/换批利用率）
     S = 0.9 （QC 通过率折损）
     C = 1   ← 显式标注：单路串行、GPU 独占；若未来多路并行，
              公式改为 ×C 且显存门禁需按 C 倍重设
     ⇒ N_max = 16524 / T_success
```

| T_success | N_max（条/日更窗口） | 能否承诺 ≥200 条 |
|---|---|---|
| 82s（**可承诺口径**） | ≈201 | 是（临界达标） |
| 70s | ≈236 | 是（有余量） |
| 108s（理论上限） | ≈153 | 否 |

**指标二：播出循环特征（B 侧，风险缓解验收，不计入功能验收）**

```
7×24 无人播出 = 86400s ÷ 8s/条 ≈ 10800 播次/天
库存 200 条   ⇒ 每条切片每天重复约 54 次
```

- `8s/条` 作为容量计算常量入库，不再是散落在 PRD 实测记录里的隐性数字；
- V2 文档「重复率 2.2%」按「每 20s 抛话题 × 8h × 15 分钟窗口」测得，与 8s 基线轮播**不同量纲，不得外推**；
- 两个指标**互不相干、各自验收**：生产吞吐看压测真数，循环特征看帧级/话术级相似度抽样与固定讲解顺序检测（§5.3）；
- `T_success≤82s` 为对外可承诺口径；108s 仅理论上限，不作 SLA；82s 的可执行定义：压测真数 P50，含厂商 API 排队与 QC 重跑。

**存储粗估**：稳态 2000 条；事件 2 条/秒 × 24h = 17.28 万/天；30 天滚动。`broadcast_event` 约 518 万行 / ~2.7 GB（最大表）；`play_event` ~260 MB；`job_stage_event` ~120 MB/年；其余 <100 MB。单库稳态约 3–4 GB（比 V1.1 按 8h 估算更大，因 7×24），SQLite 仍可承受，靠 30 天滚动 `DELETE` + 惰性页复用控制（§8.8）。

---

## 5. 系统 B：只读选片调度器

### 5.1 职责边界（P-8）

> 系统 A PRD 第 262 行：「**播出侧唯一能做的是选哪一条**。所以同一句脚本必须提前备好多种表达版本。」

系统 B **只读片库**：事件接入、意图识别（确定性代码）、五索引组合选片、双缓冲播出、基线循环、序列打散、通用无画面兜底、紧急制动。**不存在任何生成文本/画面的代码路径**，也不存在对 LLM、云卡渲染、TTS 的调用。B 侧 Mac 纯 CPU、零 AI 推理、零 GPU、7×24 常驻。

### 5.2 事件接入 → 选片 → 双缓冲播出（继承 V1.1 流程 4，删除 2 处）

**步骤**：DyHub/LiveTap 事件 → 归一化 Event（礼物分档统一 `gift_tier`）→ 去重 `H(source|dedup_id)` + 8s 用户去重 → 意图识别（读显式 `semantic.intent` 为真值，`intent_taxonomy` 单一映射源，**确定性代码**）→ 回应率抽样（chat 0.22 / gift 0.85 / enter 0.12 / like 0.05 / follow 0.35，无意义 ×0.25）+ 延迟抖动（price 0.8±0.3s）→ 五索引选片 → 排除 `recent_clips`/冷却 → 兼容检查 → 优先级队列（礼物 > 话术 > 冷场）→ 防刷屏三闸 → `prepare`（预载解码停首帧静音）→ 延迟窗口 → `switch`（淡出/硬切/淡入/show_cart）。

**删除的 2 处**：`output_guard` 同步过滤（文本已在 A 侧审核固化）、`ComplianceGate` 每次选片后「校验场景与 AI 标识」（改为闸门独立周期自检，不进选片链路，避免高频耦合）。

**【边界条件】**：每分钟切换 ≤12；队列上限 20；用户 8s；首帧 <50ms；切换 120ms；alpha 同时预加载 ≤2 路；`C` 与显存门禁不作用于 B 侧。
**【异常场景】**：重复 `dedup_id` → 幂等丢弃（响应 `replay:true`，不重调度）；意图字段缺失 → importer 补物化 / 走不完美兜底；场景不兼容 → 播 0.6s 过场片；prepare 超时 → 放弃预载回基线；无合适切片 → 「嗯？你说的是…」兜底；黑帧检测命中 → 告警；**任何模式「无画面」> 阈值 → 立即回基线循环，永不黑屏**。

### 5.3 基线循环与序列打散（V2.0 新增，循环特征验收）

100% 预设循环是平台「录播/非真实直播」判定最典型的信号。V2.0 主动做风险缓解，但**不作为功能验收、不承诺规避检测**：

| 手段 | 实现 | 验收 |
|---|---|---|
| 最小重播间隔 | `cooldown_state` 按 `clip_id` 记录，未达间隔不得重选 | 抽样检测同一 `clip_id` 间隔分布 |
| 序列打散 | 组合选片按 `by_intent_role` 分池，禁止固定讲解顺序 | 固定顺序检测命中 = 0 |
| 开场/收尾变体 | A 侧预生成多组，B 侧按场次轮换 | 变体覆盖率 |
| 背景/贴片/机位节奏扰动 | A 侧预生成扰动切片，B 侧按低概率插入 | 帧级相似度抽样 |
| 话术级去重 | 变量槽组合在窗口内不重复 | 话术级相似度抽样 |

> 定性重申：这些是**平台判定风险缓解项**，写进 §18 风险清单，不是「规避平台监管」的功能；V1 原文「不是用来规避平台监管」的立场在 V2.0 继续保持，因此所有扰动参数可审计、可关闭、不隐藏。

### 5.4 通用无画面兜底（唯一黑屏防线，不新增分档）

`prepare 超时 / 切片损坏 / OBS 断连 / 真人源无信号 / 渲染源无输出 / 安全态退出` 等**所有**无画面情形，统一走一条链路：末帧冻结 → 过场片 → 基线循环 → 安全态画面。V1.1 已具备该机制，V2.0 **不为「无人」单开 Scene 路由、不引入值守态**（§1.4）。紧急制动终态复用安全态画面源（§6.4）。

### 5.5 明确删除的在线能力清单（防止复发）

| 删除项 | V1.1 出处 | 删除理由 |
|---|---|---|
| L3 LLM 冷场/开放问题生成、45s 主动抛话题 | 流程 7 / §6.4 | 生成文本需 TTS+渲染才能播，不是预设切片 |
| 云卡 4090 `preload→rpc→stream` 实时渲染 | 流程 8 / §2.3 | 播出侧不生成画面，降级树无对象 |
| `output_guard` 在线三规则 | §6.2 | 无在线新文本，是死代码；改 A 侧离线审核 |
| FPS≥25 / RTF 实时门禁 | §9.3 | 实时指标不适用；RTF 保留为离线批量门禁 |
| L3 预算熔断、B 侧云卡/LLM 成本账 | §6.4 / §8 | 成本对象不存在 |
| 话题三层供给的 LLM 层、`TopicAgent` | §6.4 | 仅保留 L1 裸题库 / L2 变量话术（均为预设切片） |
| 弹幕去标识化 / Prompt 注入防护 | §6.4 | 无弹幕送模型 |
| 真人 Scene / 绿幕 / `switch_to_human` / `HUMAN` / `HOLD` | 流程 6 | 无真人接管主体 |
| `/hold`、`/resume` 语义 | §4.1 | 改为 `/api/recover`（从安全态恢复） |
| 值守态及 7 项衍生机制 | 拷问第 1 轮 | 系统本无此概念，评审过程自造轮子 |

---

## 6. 紧急制动闸门（ComplianceGate 语义重写）

> **保留名称**（全文引用多，改语义不改名，减少改动），但性质从「高频核心链路」降级为「低频应急开关」：内容 100% 离线审核过，在线不再产生任何新文本，违规面从「实时生成」收缩到「选错片 / 标识被关 / 授权过期 / bundle 校验失败」。

### 6.1 状态机

| V1.1 | V2.0 | 说明 |
|---|---|---|
| `HUMAN` | **`EMERGENCY_STOP`** | 抢占、清队列、停止当前切片播出 |
| `HOLD` | **`SAFE`** | 安全态画面持续播出、暂停事件响应与选片 |
| `AI_LIVE` | `AI_LIVE`（不变） | 正常选片播出 |

- 任意状态可进入 `EMERGENCY_STOP`；`SAFE` 只能由运营显式 `/api/recover` 恢复；合规硬状态全局单例，不按 room 覆盖。
- `takeover` 作为 `event_type` 与接口路径的**兼容别名**保留，新增 `action_kind` 列区分 `emergency_stop` / `legacy_takeover`；**不扩第 9 类 event_type**。

### 6.2 触发源（4 个 → 3 个）

| V1.1 | V2.0 |
|---|---|
| console / takeover / HTTP / 敏感话题 | ① 运营手动（`POST /api/emergency_stop`，含 console 与 HTTP） |
| — | ② 平台·监管指令（人工录入，带指令来源 `reason`） |
| — | ③ 系统自检：AI 标识被隐藏、授权到期/撤销、bundle 校验失败、隐式标识缺失 |

> 「敏感话题→触发接管」随 `output_guard` 删除而消失：敏感话题在 A 侧离线审核阶段即被拦截，不会到达播出侧。

### 6.3 1s SLA 与 CP-09 打点链路（数值与口径不变）

- **SLA 改为**：**1s 内停止当前切片播出**（不再是「1s 内切真人」）；对外承诺 1s，验收 `P99(latency_ms)≤1s`，内部 watchdog ≤200ms 取严实现。
- **打点链路原样复用**：入口第一行 `request_ts_ms`（单调钟）→ 独占 ObsClient 执行停止/切安全态 → 收到 OBS 回执 `effective_ts_ms` → `latency_ms = effective − request` → 写 `audit_event`。
- **watchdog**：默认 180ms、硬上限 200ms，独立定时器/线程；超时强制硬切安全态 + 告警 + 审计 `result=error`。
- **CP-09 采样**：50 次紧急制动注入（非人工接管），`WHERE env='LIVE'`，零容忍口径不变（§12.3）。

### 6.4 制动终态：安全态画面（U-3）

| 项 | 定义 |
|---|---|
| 画面 | 预置的静态/循环安全画面，**必须含 AI 显式标识**（与 §2.4 一致，无豁免） |
| 事件响应 | 停止选片、停止事件响应（事件仍落库供审计，不触发播出） |
| 推流 | **不停播、不黑屏**，符合「永不黑屏」硬承诺 |
| 恢复 | 仅运营显式 `/api/recover`（`request_id` 幂等），恢复后先回基线循环再开启事件响应 |
| 审计 | `event_type=takeover`（兼容别名）+ `action_kind=emergency_stop` + `target_state=SAFE` 记在 `after_json`，不新增列、不引入任何 Scene 分档字段 |

> 曾被否决的替代：直接下播（违背永不黑屏、影响账号权重）、回基线循环继续播（「停止」语义被稀释）、冻结末帧（长时间定格被平台判录播/异常）。

### 6.5 双 client 权限隔离

- `Scheduler` 持 `RestrictedObsClient`（白名单仅切片源操作，**不含** `SetCurrentProgramScene` / AI 标识写）；
- `ComplianceGate` 持 `FullObsClient`（含场景停止/切换、AI 标识写）；
- 两个 client 实例物理隔离，调度器代码路径不出现场景写；白名单**去掉真人接管相关项**；
- `takeover.propose` → 更名语义为 `emergency_stop.propose`，**仍默认授予所有运营角色，不得因 RBAC 裁剪导致 1s 制动失效**（沿用 V1.1 合规红线）。

### 6.6 合规前移对照（原 §6.2 删除）

| V1.1 在线 `output_guard` | V2.0 A 侧 `compliance_check()` |
|---|---|
| 决策链末端、播出前同步调用 | 八级 Job 的 `SCRIPTED → TTS` 之间，逐切片强制 |
| 三类规则（广告法/数字一致性/敏感黑名单） | 同样三类规则，词库共用 `compliance_lexicon` |
| 命中 → 降级切片 / 触发接管 | 命中 → 该条 FAILED，**永不入库、永不打包** |
| `check()` 返回 allow，allow=false 仍播出 = 合规事故 | 无 `review=pass` 标记 → B 侧整包拒收 |
| P99<10ms 在线开销 | 离线执行，无播出时延开销 |

### 6.7 接口

`emergency_stop(reason, actor, request_id, room_id) → StopResult`、`recover(request_id)`、`check_ai_label() → AiLabelStatus`、`propose(action) → Decision(accept|reject|defer)`。Scheduler 只有 `propose()` 提议权，无执行权。

---

## 7. ContentContract v2 与资源包

### 7.1 契约顶层结构（V2.0 增补 2 处，标 ★）

```
ContentContract v2
├─ schema_version  [必填] "2.0.0"（MAJOR.MINOR.PATCH）
├─ contract_id     [必填] "<clip_id>@<schema_version>"
├─ bundle_version  [派生] 打包时注入
├─ spec_profile    [必填] bake/h264 | alpha/vp9-yuva | legacy-v1-30fps（只读/禁新产/禁跨spec拼接）
├─ media           [必填] path/codec/width/height/fps(25)/duration_ms/sha256(必填,导入重算)/gop/audio_hz
│                          ★implicit_label{issuer,generated_at_ms,content_digest}（隐式标识元数据）
├─ semantic        [必填] clip_id/kind/transcript(条件)/scene/in_seam_ms≥350/out_seam_ms≥350
│                          tone/expression/action/response_key(关键词索引)
│                          ★intent(物化,运行时真值)/role(ack|core|tail|repeat|single)/topic(物化)
├─ ref_versions_json [必填] 资产版本锁定（scene/action/expression/variable_template/
│                          intent_taxonomy/compliance_lexicon/话术模板/变量槽词表/表达变体组）
├─ license         [必填] license_id/scope/valid_from_ms/valid_to_ms/evidence_sha256/status
├─ compliance      [必填] ai_label_required=true(DB CHECK 强制)/lexicon_version
│                          ★review{lexicon_version,check_result=pass,checked_at_ms,checker='offline_gate'}
├─ produced_by     [必填] enum（V2.0 仅规则化矩阵/legacy）
├─ produced_at_ms  [必填] INTEGER epoch ms
└─ legacy_v1_json  [可选] 1.0 原文留档
```

**1.0→2.0 兼容矩阵（摘要，继承 V1.1）**：version→schema_version；duration/float→duration_ms（×1000）；media.sha256 空→重算实文件；无 spec_profile→按 fps 归类；response_key→intent 物化；无 role→命名推断/兜底 single+告警；无 topic→taxonomy.topic_hint；produced_at→epoch ms；license 字符串→object；`ai_label_required` 双写 AND（false 拒收，**不得补 1 洗白**）；无 ref_versions→取 bundle 快照标 `ref_inferred`；MAJOR>2 无 validator→整包拒收。

**拒收硬条件（V2.0 新增 2 条）**：`ai_label_required=false`｜`media.sha256` 与实文件不符｜fps<24｜seam<350ms｜speech/product 缺 transcript｜缺 produced_by｜schema_version 无 validator｜license 到期/撤销且 hard_offline｜**`compliance.review` 缺失或 check_result≠pass**｜**`media.implicit_label` 缺失或校验失败**。

### 7.2 五索引与组合选片（V2.0 权重升 P0）

- **单一真值**：`intent/role/topic` 显式字段为运行时真值，importer 从 `response_key` 前缀物化；`response_key` 退化为关键词索引；`intent_taxonomy` 单一映射源供 A 生产 / `_infer_intent` / `build_dispatch_index` 三方共读。
- **五索引**：`by_keyword / by_intent / by_kind / by_role / by_intent_role`，`build_dispatch_index()` 唯一入口；**索引整体缺失 = 包级拒收**；单切片缺 role = 物化 `single` + 告警可见（非静默塌缩、非拒收）。
- **role 五值**：`ack / core / tail / repeat / single`；`repeat` 支撑「120s 内重复提问换说法」。
- **组合选片**：`_pick_composed()` 按 role 分池 → 按 65%/100%/45% 概率加 ack/tail → 取同一 `tone/expression` 预设组 → 排除最近 6 条 + 冷却 → 输出组合序列；某 role 池空则跳过该段。
- **为什么升 P0**：播出侧只能选片后，组合选片是内容多样性的**唯一来源**；V1.1 的「24 条组合 240 表达」若塌成单条轮播，平台录播判定风险与真实感同时崩塌。

### 7.3 不可变资源包与原子热加载（原样保留）

`build`（对实际媒体重算 sha256 写 CHECKSUMS、隐式标识写入、`ai_label_required` 由 AND(全部合同) 派生逐条复核）→ `verify`（失败整包拒收 + 维持旧包 + 告警）→ `build_dispatch_index`（五索引）→ 灰度（staging 唯一目录，不覆盖在播）→ `activate`（一次 `os.replace` 写单一 `active_bundle.json`）→ `read-copy-verify`（校验哈希后原子替换内存快照）→ 引用计数延迟删除（7 天）→ `rollback`（ACTIVE 指回 `prev_version`）。

- `activate ≡ import`；`bundle_version + content_sha256` 幂等；
- **FS 指针为唯一权威源**；DB `bundle_version.state='active'` 仅查询/审计投影；先 FS 后 DB；DB 失败置 `projection_dirty=1` 后台补偿，**绝不因 DB 失败回滚 FS**；启动三方对账（FS / DB / dispatch_index 哈希）以 FS 为准；
- 禁止对已存在 staging 直接 `rmtree`；`ref_count>0` 不得删。

### 7.4 B 侧导入逐条复核（V2.0 加强）

导入时逐条校验：`media.sha256` 重算比对 → `compliance.review=pass` → `media.implicit_label` 可读且字段齐 → `ai_label_required=true` → `role/topic/intent` 物化 → 五索引重建。任一条失败 → **整包拒收、维持旧包、告警**，绝不部分激活。

---

## 8. 数据模型（SQLite WAL，21 张表）

### 8.1 表清单（V1.1 20 表 + `schema_version`；失效枚举保留但不再写入）

| # | 表 | 主键/关键约束 | 用途 |
|---|---|---|---|
| 1 | policy_config | (config_key,version,room_id) | 参数层，append 新版本，热更新不重置状态 |
| 2 | session_state | (room_id,session_id,session_key) | 会话运行时状态（last_event_at 落盘）；**不存放任何值守态** |
| 3 | cooldown_state | (room_id,scope,subject) | 冷却三旋钮（user/clip/topic）+ 最小重播间隔 |
| 4 | content_batch | batch_id PK | 批次级幂等；含 `trigger_source`(scheduler/manual) |
| 5 | content_job | job_id PK | 八级 Job，CHECK(attempts≤2)，batch_id 外键 |
| 6 | job_stage_event | idem_key PK + UNIQUE(job_id,stage,attempt,event_type) | 幂等键 1；input_hash/output_ref 支撑续跑 |
| 7 | content_contract | contract_id PK + UNIQUE(clip_id,version,bundle) | 合同唯一真值；ai_label_required CHECK=1；含 review/implicit_label |
| 8 | clip_policy | clip_id PK | 逐切片冷却/权重/优先级/retired_at（库存周转） |
| 9 | broadcast_event | idem_key PK + UNIQUE(source,upstream_event_id) | 事件幂等键 2；user_hash/text_redacted |
| 10 | play_event | play_id PK + UNIQUE(room_id,play_seq) | 播出记录；ai_label_state / emergency_stop 快照 |
| 11 | license_ledger | license_id PK | 授权台账；revoke_policy 默认 hard_offline |
| 12 | qc_review | review_id PK | 自动/5% 抽检/合规质检；checks_json 含隐式标识校验 |
| 13 | bundle_version | bundle_version PK + UNIQUE(bundle_id,content_sha256) | 幂等键 3；state/prev_version/ref_count/retained_until/projection_dirty |
| 14 | event_idem | idem_key PK | 三类键统一登记（JOB/EVT/BND 前缀） |
| 15 | clip_hash_archive | (clip_id,media_sha256) PK | 切片 hash 永久归档（退役切片可追溯） |
| 16 | audit_event | audit_id PK + event_id UNIQUE | **27 列** append-only 双 TRIGGER（§8.3） |
| 17 | cost_ledger | cost_id PK | **仅 A 侧**批量生产/存储成本；删 B 侧云卡/LLM 账 |
| 18 | ref_data_registry | (ref_type,ref_version) PK | 资产版本注册表（含话术模板/变量槽/表达变体组） |
| 19 | intent_taxonomy | (intent,ref_version) PK | 意图→关键词唯一映射源 |
| 20 | alert_event | alert_id PK | **降级为 append-only 触达流水**（删聚合/游标/冷热分层）；加 `channel` |
| **21** | **schema_version**（V2.0 新增） | version PK | DDL 版本与幂等 migration 执行记录（§8.6） |

**PRAGMA**：`journal_mode=WAL; foreign_keys=ON; busy_timeout=5000; synchronous=NORMAL; wal_autocheckpoint=1000; temp_store=MEMORY`。持久化时间统一 INTEGER 毫秒（API 层转 ISO8601）。

**失效枚举处置（缩表但保留兼容）**：`audit_event.event_type` 8 类（`bundle_import / takeover / ai_label_change / spot_check / license_change / policy_change / rollback / output_guard_block`）**全部保留在 DDL 中，但 `output_guard_block` 不再写入**；`takeover` 继续写入并作为紧急制动的兼容别名，由 `action_kind` 区分。理由：SQLite 改列/删枚举需「建新表→拷贝→rename」，期间锁库，对存量审计造成断裂，保留 + 不再写入比 ALTER 安全。

### 8.2 关键约束（继承 V1.1）

- `/event` 红线：`source` 必传；`dedup_id = upstream_event_id or event_id`；两者都传须相等否则 409，皆空 400，**服务端绝不 fallback uuid**；响应 `replay`，`duplicate` 为兼容别名。
- `job_stage_event` 双约束：`idem_key PRIMARY KEY = H(job_id|stage|attempt)` + `UNIQUE(job_id,stage,attempt,event_type)`（后者用于 enter/success/fail/skip 多事件留痕，非分歧）。
- 单一 ACTIVE 部分唯一索引 `ux_bundle_single_active`；`content_contract.ai_label_required` CHECK=1。
- `audit_event` / `alert_event` append-only 双 TRIGGER 禁 UPDATE/DELETE。

### 8.3 audit_event 27 列与 `env` 隔离（U-9）

**列（25 + 2 = 27）**：`event_id(UNIQUE)`、`event_type`(8 类)、`action`、`actor(NOT NULL)`、`actor_role(NOT NULL)`、`actor_source(NOT NULL)`、`subject_type/subject_id`、`target_clip_id`、`bundle_version`、`result` 5 类(pass/block/restore/degrade/error)、`reason`、`matched_rule`、`request_ts_ms`、`effective_ts_ms`、`latency_ms`、`policy_version`、`trace_id`、`room_id`、`before_json/after_json`、`occurred_at/created_at`、**`env`（V2.0 新增，NOT NULL）**、**`action_kind`（V2.0 新增）**。索引 `ix_audit_filter(env, audit_id, event_type, actor, subject_id)`。

| 新列 | 定义 | 约束 |
|---|---|---|
| `env` | `DRY_RUN` / `GRAY` / `LIVE`，NOT NULL | **服务端按运行上下文写入，不允许客户端传**；默认无缺省值（不做 LIVE 兜底） |
| `action_kind` | `emergency_stop` / `legacy_takeover` / 其他 | 区分 `takeover` 兼容别名下的实际动作 |

**隔离口径**：CP-09 与 Go 条件第 5 条的采样分母**固定 `WHERE env='LIVE'`**；演练数据仍可查但单独呈现；`/api/audit` 的 `from/to` 筛选同步支持 `env`。理由：DRY-RUN 接管标「仅演练」在 V1.1 中无落点，演练时随便重启/调参会产生远超 1s 的 latency，混入 50 次零容忍分母会导致上线验收莫名 FAIL；反向也可能把 LIVE 问题洗掉。

**身份四列**：`actor / actor_role / actor_source / occurred_at` 全 NOT NULL（DDL CHECK 强制，不做 `system/unknown` 兜底）。`actor_source` 六值：`console / http / sensitive_topic / output_guard / watchdog / gate`（后两者保留枚举以兼容存量，V2.0 新增事件主要用 `console / http / gate`）。合规类事件的 `actor_role` 只允许 `operator` 或 `gate`；出现 `scheduler` 判 FAIL；`auditor` 仅用于 `spot_check`。

**alert_event（第 20 表）**：加 `channel`（`webhook` / `deadman`），用于举证「哪条触达路径生效」；删除 `repeat_count` 聚合、游标、热存冷存分层（这些交 Alertmanager）。

### 8.4 三库边界

- **A 库（生产侧）**：content_job / batch / contract / qc / license / cost(A) / bundle 生产 / ref_data_registry / intent_taxonomy / clip_hash_archive / schema_version。
- **B 库（播出侧）**：broadcast_event / play / cooldown / session / clip_policy / policy_config / event_idem / bundle 只读投影 / **audit 主库** / hash 归档投影 / schema_version。
- **监控库（独立进程写）**：`alert_event`，**不属于 A/B 任一业务库**，确保 B-core 或壳停机时告警链路仍可用；`/api/alerts` 由 console 壳薄读。
- 三库不共享 DB 文件；唯一跨库流转 = 合同 v2 + bundle（单向）。

### 8.5 幂等与并发一致性（原样保留）

| 键 | 落点 | 语义 |
|---|---|---|
| `batch_id` | content_batch.batch_id PK | 批次级投料幂等，命中返回原 job_ids[] |
| `H(job_id\|stage\|attempt)` | job_stage_event.idem_key | 八级内部每级至多生效一次 |
| `H(source\|dedup_id)` | broadcast_event.idem_key | 事件幂等 |
| `bundle_version + content_sha256` | bundle_version + event_idem(BND) | 同内容包重复导入直接返回 |
| `request_id` | 状态机事件 / emergency_stop / recover | 控制台写操作幂等 |

派生视图 `manifest` / `dispatch_index` 由 `content_contract` 经唯一入口重建，哈希回写 `bundle_version`，删除后可完整重建；参数与状态分离：`policy_config` append 新版本，热更新绝不 DELETE/UPDATE session_state / cooldown_state / 播出状态。

### 8.6 DDL 迁移与 schema_version（V1.1 遗漏，V2.0 补齐）

- 新增 `schema_version` 表记录 `version / applied_at_ms / script_hash / result`；每个 migration 脚本幂等（可重复执行不报错）。
- **启动前校验版本**：版本不匹配则拒绝启动并告警，不做隐式迁移。
- **迁移只在 DRY-RUN 窗口执行**：SQLite 的 `ALTER TABLE` 不能改列类型/加约束，加一列实际要「建新表 → 拷贝 → rename」，rename 期间锁库，与 7×24 播出冲突。
- V1.1 给契约 v2 做了兼容矩阵，却没给自己的表结构做版本化——V2.0 补上。

### 8.7 时钟基准（V1.1 遗漏，V2.0 补齐）

| 用途 | 时钟 | 理由 |
|---|---|---|
| 耗时（`latency_ms` / `elapsed_ms` / watchdog） | `time.monotonic_ns()` 差值 | NTP 回拨会算成负数、前跳会虚高 >1s 误判 FAIL |
| 事件时刻（`occurred_at` / `request_ts_ms` / `effective_ts_ms`） | `time.time_ns()` | 墙钟，用于对外时间线与跨系统对账 |
| 审计排序与 `/api/audit` 的 `from/to` 时序真值 | **自增 `audit_id`** | 墙钟回拨会让一段审计记录落在筛选窗口外「凭空消失」；`from/to` 先按 `audit_id` 界定范围，时间仅作展示与辅助条件 |

### 8.8 留存与 VACUUM（V1.1 引入的风险，V2.0 修正）

- 30 天滚动删除用 `DELETE` + 惰性复用页；
- **`VACUUM` 只在维护窗口执行，禁止线上调度**——它锁库并重建整个文件，与 append-only 审计、7×24 播出直接冲突；V1.1 把它当容量控制手段写在 §5.5，是自身引入的新风险。
- 留存：`audit_event` append-only 不删；弹幕 30 天（默认采纳/播放事件 + 昵称脱敏）；切片 hash 永久；`alert_event` 触达流水按 30 天清理，聚合摘要由 Alertmanager 侧负责。

### 8.9 本期不备份与举证边界（U-8）

- **用户裁决：本期不做备份**（不引入 litestream / 定时 `sqlite3 .backup` / 云对象存储）。
- **必须显性化的口径冲突**：V1.1 把 `audit_event` 当成合规验收**唯一证据源**（§0.2「1 秒接管可用 `latency_ms` 实测举证」、§9「验收 DB 可举证」、Go 条件第 6 条「审计字段完整率 100%」），而 append-only 双 TRIGGER 只防**应用层改**，不防**介质坏**；评审报告 §1.1-6 的原始诉求恰是「出事能定位到具体切片和责任人」。
- **V2.0 处置（只改文字，不新增组件、不推翻裁决）**：三处「可举证」统一加前置条件「**在 DB 完好期间**」，明确举证能力为 **best-effort 而非合规强保证**；§18 风险清单记 R-8「审计证据单点，RPO = 全量丢失」，标注**已接受**。
- 若后续启用备份，优先用 `litestream`（SQLite 持续复制）或 `sqlite3 .backup` 定时任务；**禁止 `cp *.db`**——WAL 模式下直接拷文件会丢未 checkpoint 的数据。

---

## 9. 接口关系与服务契约

### 9.1 接口清单（对外统一 `/api` 前缀；V2.0 删 1 行、改 2 行、增 2 行）

统一响应包络：`{code, message, data, trace_id, ts(ISO8601)}`；持久化时间统一 INTEGER 毫秒（API 层转换）。所有接口含可选 `room_id`（服务端归一化为 `"default"`）。

| 接口 | 方法 | 方向 | 入参要点 | 出参要点 | 幂等键 | 错误码 |
|---|---|---|---|---|---|---|
| `/api/batch` | POST | 调度器/运营→A | `{template,variables,count,batch_id,trigger_source,room_id?}` | `{batch_id,job_ids[],queued,gate_required}` | batch_id | 400/409/422/503 |
| `/api/status?profile=A\|B` | GET | console→A/B | `?stage=&limit=` | 八级分布/队列/命中率/play_seq/ACTIVE bundle/日更率/库存周转/事件源主备/Cookie 态/gate 状态/cost(A)/blocked | 只读 | 401/403 |
| `/api/bundle` | POST | 运营→A | `{job_ids,bundle_version?,profile}` | `{bundle_version,sha256,clip_count,checksums_sha256,ai_label_required,implicit_label_count}` | bundle_version+sha256 | 400/409/422 |
| `/api/bundle/import` | POST | console→B | `{bundle_version,sha256,fs_path}` | `{accepted,state,review_checked,implicit_label_checked}` | bundle_version+sha256 | 409/422/500 |
| `/api/bundle/rollback` | POST | console→B | `{target_version,request_id}` | `{state,restored_version}` | request_id | 404/409 |
| A→B 资源包交付 | 文件/指针 | A→B（唯一耦合） | 不可变目录 + 合同 v2 + ACTIVE 指针 | B 心跳热加载结果 | bundle_version+sha256 | 整包拒收维持旧包 |
| DyHub/LiveTap→B | WS | 事件源→adapter | 上游 protobuf/JSON | 归一化 Event | H(source\|dedup_id) | 断连退避/主备切换 |
| `/api/event` | POST | 外部→B | `{kind,source,event_id?,upstream_event_id?,user,text,value,priority,room_id?}`（source 必传，dedup_id 二者至少其一） | `{accepted,replay,duplicate,event_id,dedup_key,matched_clip,decision}` | H(source\|dedup_id) | **400/409**/422/429 |
| **`/api/emergency_stop`**（V2.0 正名） | POST | console/HTTP→B | `{reason,source,operator,request_id?,room_id?}` | `{state:SAFE,latency_ms,ai_label_visible,request_id}` | request_id | 401/403/409/503 |
| `/api/takeover` | POST | 兼容别名→B | 同上 | 同上（内部转 emergency_stop，`action_kind=emergency_stop`） | request_id | 同上 |
| **`/api/recover`**（V2.0 新增，替代 hold/resume） | POST | console→B | `{request_id?,room_id?}` | `{state:AI_LIVE,recovered_at_ms}` | request_id | 401/403/409 |
| `/api/baseline/toggle\|skip\|trigger/{clip_id}\|test/preset` | POST | console→B | `{request_id?}` / clip_id / preset | `{state,request_id}` | request_id | 401/403/404/409 |
| `/api/preview/{clip_id}` | GET | console→B | Range header | video/mp4 206；未知 404 | 只读 | 404/416 |
| `/api/audit` | GET | console→Infra | `from/to/**env**/event_type/operator/subject_id/limit/cursor` | `{items[AuditRecord],next_cursor,total}`；时序以 `audit_id` 为真值 | 只读 | 401/403 |
| `/api/alerts` | GET | console→Infra | `since?/limit/cursor(ts,alert_id)` | **薄封装**：Alertmanager 聚合结果 + `alert_event` 触达流水 | 只读 | 401/403 |
| `/api/debug/ratelimit`\|`/api/debug/active-bundle` | GET | console→壳 | — | 限流状态 / 当前 ACTIVE 版本 + 投影状态 | 只读 | 401/403/404（LIVE 关闭） |
| `WS /ws` | WS | B→前端 | 订阅 | play/status/alert 推送 | 只读 | — |
| `/api/health\|ready` | GET | 探针→A/B | — | `{status,deps{}}` | 只读 | 200/503 |
| OBS obs-websocket v5 | ws | B→OBS（经 ComplianceGate 白名单） | v5 合法请求名 | v5 response | 场景切换幂等 | 超时熔断 |

> **删除行**：V1.1 的 `B→LLM HTTPS`（脱敏 prompt + 去重键）——播出侧不再调用任何模型。

### 9.2 错误双判定契约

前端必须同时判定 HTTP 状态码与业务 `code`：HTTP 200 也可能携带业务失败 code（降级/拒收），单看状态码会漏判；非 2xx 也需解析 body 的 `code` 决定提示文案。壳转发时**保留上游 code 不吞错**。

### 9.3 壳路由与 debug 端点

- `CONSOLE_API_BASE` 恒为 **8765**（单一壳，不随 profile 变）；上游 `BACKEND_A_URL=8767`、`BACKEND_B_URL=8766`；DyHub 8757、OBS WS 4455。
- `/api/bundle/import`、`/api/bundle/rollback` **强制转 B-core**，最长前缀优先匹配（避免被 `/api/bundle` 前缀截走）。
- 壳是运维操作面、**不是播出数据面**：壳挂不影响播出与告警触达。
- debug 端点 `/api/debug/ratelimit`、`/api/debug/active-bundle` 仅 DRY-RUN/灰度开放，LIVE 关闭；只读、字段脱敏、纳入审计。

### 9.4 鉴权与 capability

- `emergency_stop.propose`（原 `takeover.propose`）→ 紧急制动 / recover，**默认授予所有运营角色，不得因 RBAC 裁剪导致 1s 制动失效**（合规红线）。
- `playback.control` → skip / trigger / baseline.toggle；其中 baseline.toggle 生产 LIVE 隐藏，仅 DRY-RUN/测试 profile 开放。
- `event.inject` → `/api/event`，仅 console-B。
- 壳鉴权响应下发 `capabilities[]`，前端据此控制 UI 显隐。
- `ai_label_visible` 恒 true；读到 false 即 P0 告警 + 后端审计 + webhook。

### 9.5 幂等键总表

见 §8.5（五类键原样保留）。V2.0 新增一条红线：**自动投产调度器与人工补料共用 `batch_id` 语义**，命中幂等返回原 `job_ids[]`，绝不因调度重试重复投产。

---

## 10. 前端控制台

- **一壳两 profile**：单一前端构建产物 + 运行时 `console.profiles.json`（端口/菜单/主题/baseURL/capabilities 由环境变量注入，不入代码库）；统一 base `CONSOLE_API_BASE`；profile 切换只改菜单/主题/capabilities，不改 baseURL。
- **console-A 页面（V2.0 扩充）**：八级 Job 看板（状态分布/批量补料/失败重试/断点续跑）、**话术矩阵维护**（模板/变量槽/表达变体版本化）、**自动投产调度**（窗口/批次/启停/连续失败暂停）、**离线合规审核看板**（拦截明细/词库版本/抽检）、一键打包与 bundle 版本管理、A 侧成本与授权台账、**库存周转**（日更率/老片退役/循环特征抽样）。
- **console-B 页面（V2.0 改名）**：播出总览（状态机/链路健康）、双 video 预览监视器（Range 206 / AI 标识叠加 / 末帧兜底）、事件测试台（**全站唯一 `/api/event` 入口**，客户端生成 event_id）、实时 play 日志（WS 环形缓冲 500 条）、**紧急制动按钮顶栏常驻一级操作（替代「人工接管」）**：不置灰、不设额外授权门槛、仅 LIVE 二次确认；AI 标识只读、无隐藏开关；**安全态画面预览与 `/api/recover`**；事件源主备与告警面板（删云卡实时渲染降级树面板）。
- **共享页面**：审计中心（8 类事件时间线，**新增 `env` 筛选**，演练与 LIVE 分色呈现）、系统设置（密钥仅显示配置态/到期，无明文）。
- **五态覆盖**：每页覆盖正常/空/加载/错误/无权限（紧急制动页无权限态为 N/A，默认授予所有运营角色）。
- **幂等键生成**：`crypto.randomUUID()` 在提交意图创建时生成一次，写入组件状态；失败重试复用同一键（batch_id/event_id/request_id），UI 明示。
- **性能/无障碍**：LCP≤2.5s、INP≤200ms、CLS≤0.1、视频切换 0 黑帧；状态「颜色+图标+文字」三重编码；WCAG AA 4.5:1；aria-live 播报紧急制动状态。

---

## 11. 部署运维与可观测

### 11.1 现成件优先清单（U-6 定版，V2.0 最直接的「现成方案」答案）

| 能力 | 现成件 | 替代掉的 V1.1 自研 | 收益 |
|---|---|---|---|
| 进程守护/崩溃拉起/开机自启 | `supervisord`（Linux）/ `launchd`（Mac） | 无（V1.1 零命中，5 进程 7×24 却无人拉起） | 补齐最底层可用性 |
| 探针自身存活 | `healthchecks.io` dead-man's switch | 「自监控＝自己上报自己」 | 断网时靠心跳**消失**判定，比本地外推更可靠 |
| 聚合/抑制/静默/路由 | `Alertmanager` grouping + inhibition + route | `repeat_count` 聚合、游标、热存 30 天/冷存/聚合摘要分层 | `alert_event` 从重量级模块降为一张流水表；S7 工作量下调 |
| A 侧定时自动投产 | `APScheduler` | 无（V1.1 只有手工 `/api/batch`） | 无人系统日更 200 条的前提 |
| 备份（**本期不用**） | `litestream` / `sqlite3 .backup` | — | 已评估，用户裁决本期不做（§8.9） |

**继续否决**：自建 Grafana 大屏深度定制（单人小团队运维不划算）；全自研告警聚合；全套 Prometheus 栈落地（与「单人小团队」人力假设冲突）。V1.1 架构图 I4 曾写 `Prometheus/Grafana/Alertmanager+webhook`、§8 写全自研、§16 写「healthchecks.io 即可」——**三处口径并存**，V2.0 统一为「现成件优先 + 只留四类业务探针」，架构图已重画（§3.1）。

### 11.2 四类业务探针（唯一需要自己写的部分）

| 类 | 判定内容 |
|---|---|
| 健康 | OBS 连接、DyHub 心跳、A 侧编码进程、磁盘/显存水位 |
| 业务 | 队列积压、选片命中率、黑帧、日更达成率、库存周转率 |
| 合规 | AI 显式标识可见、隐式标识逐包校验、紧急制动时效、授权到期、审核标记完整率 |
| 切换失败 | 场景切换失败（紧急制动失败的直接前兆） |

探针独立进程，**不依赖 B-core 或 console 壳**；自身存活由 healthchecks.io 兜底（§11.1）。

### 11.3 告警与自愈：断网场景（U-7，V1.1 内部矛盾闭环）

**问题**：V1.1 §8 把「断网」列为故障演练项，但 5 类故障注入与 11 条注入用例里都没有断网；且告警走 webhook（公网），而「DyHub 断流」很可能就是断网造成的——**告警与故障走同一条网线，故障发生时告警必然发不出去**。

**V2.0 定版**：

- **双通道**：本地正常时 webhook 主动推详细告警；本地断网时由外部 dead-man's switch 发现心跳超时并通知（只报「整机失联」，不指望细节）。`alert_event.channel` 记录 `webhook` / `deadman`，用于举证哪条路径生效。
- **本地行为不依赖任何告警**：检测到上行中断 → 自动切**本地安全态**（已审核基线循环 / 安全态画面，不黑屏、不停机、不等待人工）→ 恢复后回 `AI_LIVE`。
- **故障分类 5 → 6 类**（§12.4）：新增「断网／上行中断」。
- **触达验收分两种举证**：网络可达时按 webhook 计时 ≤2 分钟；断网时按外部死人开关的**检测延迟**计时 ≤2 分钟。两者分开统计，不用同一口径。
- **进程自愈**：supervisord/launchd 负责崩溃拉起；B-core 恢复后先回基线循环再恢复事件响应（§3.3）。

### 11.4 环境分层、灰度与回滚

- **DRY-RUN**（外部告警关闭、紧急制动标「仅演练」、`env=DRY_RUN`）/ **灰度**（小流量影子比对、`env=GRAY`）/ **LIVE**（全量、分级告警、写操作二次确认、`env=LIVE`）。
- 三层与「全无人运行形态」**正交但收敛**：`env` 只影响告警是否外发与写操作二次确认，不产生新的行为分支；不引入任何值守态（§1.4）。
- bundle 灰度 → 小流量 → 全量；一键回退 `prev_version`；保留 7 天。

### 11.5 密钥与成本

- 本地 `.env` + pydantic-settings 不入库；生产 KMS/Vault；Cookie / API Key / OBS 密码注入路径明确；轮换 + 过期告警；接口层只记 `key_id`；仓库明文命中 = 0。Cookie 失效**告警而非静默游客态**。
- **成本账只归 A**：批量 TTS/渲染、对象存储 / alpha 存储。`cost_ledger` 删除 B 侧云卡与 LLM 科目；预算上限 + 熔断保留。月度对账按 A 侧单侧口径。

---

## 12. 测试验收与压测门禁

### 12.1 五层金字塔

单元 / 集成 / 端到端 / 压测 / 故障注入，各层范围、工具、执行时机（dry-run / 压测 / 灰度 / 正式）、准入准出；沿用 V1.1，但删除「LLM 输出」「云卡渲染」相关用例。

### 12.2 压测门禁（离线批量专用，V2.0 删实时指标）

| 项 | 阈值 | 适用域 |
|---|---|---|
| 显存物理硬顶 | <8GB | A 侧离线批量 |
| 系统级开发目标 | ≤7.5GB | A 侧离线批量 |
| FlashHead 组件级（720 真规） | ≤7000MB | A 侧离线批量 |
| TTS Q8 组件级（720 真规） | ≤2500MB | A 侧离线批量 |
| RTF | 目标 ≤0.5、红线 ≤1.0 | A 侧离线批量（**不再是实时指标**） |
| 30min 无崩溃 / Mac 24h 稳定 | 必过 | 全部 |
| **720×1280/25fps + bake/alpha 真规复测** | **离线批量放行唯一依据**；512/256 档位仅开发脚手架，不外推 | A 侧 |
| `T_success` | ≤82s 才承诺日更 ≥200 条；108s 仅理论上限 | A 侧 |
| **FPS≥25 实时门禁** | **删除**（不再有实时兜底场景；25fps 仍是编码基线，由 QC 校验） | — |

**两处 TODO 必须闭环**：`bench_payload_flashhead.py::run_one_step()`、`bench_payload_mingtts.py::synthesize()`。未过线 → halt 投产 → 评估换云卡/API → 重定日更承诺。

### 12.3 CP-09：紧急制动 P99 SQL（V2.0 追加 `env='LIVE'`）

SQLite 无 `percentile()`（PG/Oracle 语法，会报 `no such function: percentile`）。使用窗口函数版本：

```sql
SELECT latency_ms AS p99_ms FROM (
  SELECT latency_ms,
         ROW_NUMBER() OVER (ORDER BY latency_ms) AS rn,
         COUNT(*) OVER () AS n
  FROM audit_event
  WHERE event_type = 'takeover'
    AND action_kind = 'emergency_stop'
    AND env = 'LIVE'
    AND room_id = 'default'
    AND latency_ms IS NOT NULL
) WHERE rn = CAST(CEIL(n * 0.99) AS INTEGER);
```

> **零容忍口径**：50 次采样时 `CEIL(50×0.99)=50`，取的是最大值——即「50 次全部 ≤1s」，不是宽松统计 P99。任意 1 次 >1s 即判 FAIL。演练数据因 `env` 隔离不进分母。

**三量口径**：`latency_ms` = handler 入口 → OBS 生效（**CP-09 唯一验收口径**，单调钟差值）；`elapsed_ms` 同源同值仅面板；`e2e_ms` 前端体验观测，不参与 SLA。

**审计身份断言**：`actor / actor_role / actor_source / occurred_at` 四列 NOT NULL、完整率 100%；合规类事件 `actor_role ∈ {operator, gate}`，出现 `scheduler` 判 FAIL；`auditor` 仅用于 `spot_check`。

### 12.4 故障注入（6 类 / 12 条，V1.1 为 5 类 / 11 条）

> 口径说明：「6 类」指**告警触达的故障分类**——V1.1 的五类（OBS 断连 / DyHub 断流 / Cookie 失效 / 队列积压 / 切换失败）+ V2.0 新增第 6 类（断网／上行中断）；下表按**注入用例维度**分成 4 组共 12 条，两种分类不构成矛盾。V1.1 的「云卡超时降级」「LLM 超时与 output_guard」两条随在线链路删除。

| 用例维度 | 用例 |
|---|---|
| 热加载一致性 | ① `replace` 瞬间并发读；② 强杀 reader 后回滚；③ 媒体篡改 / 缺隐式标识检出；④ bundle 拒收维持旧包 |
| 链路可用性 | ⑤ OBS 断连；⑥ DyHub 断流主备 + Cookie 失效游客态；⑦ **断网／上行中断（第 6 类，新增）** |
| 合规 | ⑧ 紧急制动 50 次注入（P99 零容忍）；⑨ AI 标识隐藏 100 次 = 0；⑩ 审核标记缺失整包拒收 |
| 幂等与状态 | ⑪ API 重复扣费重放；⑫ 参数热更新不重置状态 + 自动投产调度失败不重复投产 |

每类 ≤2 分钟触达告警（断网类按 dead-man's switch 检测延迟举证）；断网本地行为验证「自动切安全态、不黑屏、不停机」。

### 12.5 合规验收（V2.0 升级）

- **双层标识**：画面内显式 `z=5` 常驻、100 次隐藏成功 = 0；文件元数据隐式标识逐条 QC + 导入复核，缺失整包拒收；平台侧主动声明写入 runbook 并在上线检查单人工签核。
- **离线审核不可跳过**：构造无 `compliance.review` / `check_result≠pass` 的合同，A 侧不得进入 `COMPOSED`，B 侧整包拒收；不存在「测试跳过」开关。
- **紧急制动**：任意状态可进入、1s 内停止当前切片、`P99(latency_ms)≤1s`、watchdog≤200ms、安全态画面含 AI 标识、不停播不黑屏。
- **功能与契约**：240 表达复现（阈值 ≥200 种去重序列）、role/topic 物化率 100%、五索引非空、意图真值与 `_infer_intent` 一致、v1→v2 importer 兼容（含 `ai_label=false` 拒收）、跨 spec 拼接拒绝、五类幂等重放 100 次。
- **DB 可举证（best-effort）**：在 DB 完好期间，制动时效查 `P99(audit_event.latency_ms)`；完整率分母按 `env` + `event_type` 分组；组合多版本独立部署并存验证。**举证能力为 best-effort，非合规强保证**（§8.9）。

### 12.6 缺陷定级

P0（合规失效/黑屏/数据丢失，零容忍）/ P1（核心功能失效，上线前清零）/ P2（体验，灰度期可修）/ P3（优化，后续迭代）；各级别修复时限与上线通过标准沿用 V1.1。

### 12.7 Go / No-Go 标准（10 条，第 0 条为 V2.0 新增前置）

**第 0 条（合规前置，不具备则一票否决）**：§0.3 的平台规则冲突已写进 §0 前置条件、§18 风险清单与本节，明确标注「**已知并接受**」而非「设计已合规」；AI 显式 + 隐式双层标识 + 平台侧主动声明三项全部完成并签核；真实感策略已重定性为风险项且循环特征验收已执行。

1. 契约 v2 定版，v1→v2 importer 字段完整率 100%，validator 分派正确；
2. 组合表达实测 ≥200 种不同序列，role/topic 物化必填率 100%，五索引非空；
3. 压测过线有真数（**720×1280/25fps + bake/alpha 真规复测为离线批量放行唯一依据**；FlashHead≤7000MB、TTS Q8≤2500MB；RTF≤1.0），`T_success≤82s` 实测支撑日更 ≥200 条；未过则 halt → 换后端 → 重定承诺；
4. 6 类故障注入 ≤2 分钟触达（网络可达按 webhook、断网按 dead-man's switch 分开举证），DRY-RUN/LIVE 分级正确，**独立探针进程 + 守护件在 B-core/壳停机时仍能告警**；
5. 紧急制动按 §12.3 SQL 查 `P99(latency_ms)≤1s`（50 样本零容忍、`env='LIVE'`），watchdog≤200ms、AI 标识隐藏成功=0、安全态画面不黑屏；
6. 审计字段完整率 100%（身份四列全 NOT NULL；合规事件 `actor_role∈{operator,gate}`、`scheduler=0`；`env` 隔离生效），授权到期违规播出=0；
7. bundle 热加载读不一致组合=0，一键回退可用，FS 权威 + DB 投影补偿经故障注入验证；
8. 密钥零入库，离线 `compliance_check()` 无跳过路径、未审核切片零播出，双层标识逐条校验通过，错误双判定前端已实现；
9. 自动投产调度器连续 7 天按时投产且无重复投产，库存周转生效（无「只播旧包」）；
10. 72h 灰度无 P0 事故，任意时刻可一键回退。

**上线 gate 流程**：DRY-RUN（全功能演练 + 告警静默）→ 压测 gate → 灰度（小流量影子比对 + 72h 观察）→ LIVE。任一 gate 未过 → halt 并回退，不得带病上线。

---

# 第二部分：详细开发计划

## 13. 主要改动及原因（V1.1 → V2.0）

| # | 改动 | V1.1 | V2.0 | 原因 | 影响面 |
|---|---|---|---|---|---|
| 1 | 产品前提 | 真人可随时接管 | 全无人、100% 预设切片 | 用户明确前提；与 7 份基线首要红线冲突，需显式化 | 全局 |
| 2 | 系统 B 定位 | 在线生成 + 播出导演 | 只读选片调度器 | A 侧 PRD「播出侧唯一能做的是选哪一条」 | §5、压测、成本 |
| 3 | 在线生成链路 | L3 LLM / 云卡实时渲染 / 在线守卫 | 整块删除 | 为不存在的能力建系统，是最大重复造轮子 | §5.5、S6/S8 |
| 4 | 合规拦截位置 | B 侧 `output_guard` | A 侧每切片 `compliance_check()` 不可跳过 | 无在线新文本；离线可全审、可归因 | §4.4、§6.6 |
| 5 | ComplianceGate | 1s 切真人 Scene | 1s 停止播出 → 安全态画面 | 无真人可切；切空场景破「永不黑屏」 | §6 |
| 6 | AI 标识 | 仅画面内显式 | 显式 + 隐式元数据 + 平台声明（P0） | 《标识办法》显式/隐式双义务；全 AI 母题下不可豁免 | §2.4、§4.5 |
| 7 | 容量口径 | 200 条/晚 兼作播出覆盖度 | 拆生产吞吐与播出循环特征两指标 | `W=6h` 是生产窗口；200 条 ÷ 8s × 24h ≈ 每片日重复 54 次 | §4.8、§5.3 |
| 8 | 内容来源 | 在线 LLM + 题库 | 全规则化扩容矩阵（无生成式模型） | 预设 100%；离线可审、成本可控 | §4.2 |
| 9 | 投产触发 | 仅手工 `/api/batch` | `APScheduler` 定时自动投产 | 7×24 无人 + 日更 200 条无调度器不成立 | §4.3 |
| 10 | 告警 | 全自研聚合/游标/冷热分层 | 现成件优先，只留四类业务探针 | Alertmanager/healthchecks.io 原生能力，避免重复造轮子 | §11.1 |
| 11 | 进程守护 | 零命中 | supervisord / launchd 全进程拉起 | 5 进程 7×24 却无人负责重启 | §3.3 |
| 12 | 断网 | 演练项但不在注入清单 | 第 6 类注入 + 本地安全态 + 外部死人开关 | 告警与故障走同一条网线 | §11.3 |
| 13 | 审计 | 25 列，无 env | 27 列（+env/+action_kind），CP-09 分母只取 LIVE | 演练数据混入 50 次零容忍分母使验收失真 | §8.3、§12.3 |
| 14 | 时钟 | 墙钟差 | 单调钟耗时 / 墙钟时刻 / `audit_id` 时序真值 | NTP 回拨算负 latency、审计记录凭空消失 | §8.7 |
| 15 | DDL 演进 | 无 | `schema_version` + 幂等 migration，仅 DRY-RUN 窗口 | SQLite 改列需重建表并锁库 | §8.6 |
| 16 | VACUUM | 线上容量控制手段 | 移出线上，仅维护窗口 | 锁库重建文件，与 7×24 冲突 | §8.8 |
| 17 | 备份 | 零命中 | 本期不做，改 best-effort 措辞 + 风险已接受 | 用户裁决；避免「DB 可举证」成为虚假承诺 | §8.9 |
| 18 | 压测 | 实时 FPS/RTF + 离线 | 仅离线批量（显存 + T_success + 720 真规） | 实时门禁失去对象 | §12.2 |
| 19 | 值守态 | 无 | 明确不引入，单一运行形态 | 评审过程自造轮子，已整体撤回 | §1.4 |
| 20 | 工作量 | 80–127 人天 | **85–107 人天** | 净降仅 15–20%，重心从 B 转 A | §14 |

---

## 14. 范围与优先级（能力包重排）

> RICE 分为同层相对排序参考；**关键路径依赖优先于分数**。人天为区间，假设 1 主程 + 0.5 前端 + 0.5 运维兼职、Mac + 一台 4060。

| 能力包 | 覆盖内容 | MoSCoW/P级 | 成本(人天) | 上线门禁 | 排序理由 |
|---|---|---|---|---|---|
| CP-01 契约 v2 与编码基线 | 契约 schema/兼容矩阵/validator、25fps+loudnorm、两 profile、**隐式标识字段** | Must/P0 | 9–11 | 是 | 全部包前置地基 |
| CP-02 组合表达与意图物化 | role 五值、五索引、`_pick_composed`、语气连贯 | Must/P0 | 6–8 | 是 | **升 P0**：预设多样性唯一来源 |
| CP-03 离线合规闸门与紧急制动 | A 侧 `compliance_check`、双层标识、ComplianceGate 重写、安全态画面、双 client | Must/P0 | 8–10 | 是 | 合规红线，删在线守卫后重建 |
| CP-04 持久化与幂等 | 21 表、五类幂等键、单调钟、`audit_id` 时序、schema_version、VACUUM 策略 | Must/P0 | 8–10 | 是 | 重启不丢、审计可信 |
| CP-05 原子热加载与媒体校验 | 不可变目录、单一 ACTIVE、CHECKSUMS 覆盖媒体、**审核标记与隐式标识导入复核** | Must/P0 | 7–9 | 是 | 拿错切片 / 未审包混入 |
| CP-06 现成件可观测接入 | supervisord/launchd、healthchecks.io、Alertmanager、四类探针、进程守护 | Must/P0 | 3–4 | 是 | 现成件替代自研，S7 下调 |
| CP-07 离线压测门禁与容量基线 | 两处 TODO、四项 gate、720 真规复测、`T_success≤82s`、`C=1` | Must/P0 | 5–7 | 是 | 日更承诺硬 gate |
| CP-08 降级树与事件源主备 | DyHub→LiveTap、通用无画面兜底、**断网切本地安全态** | Must/P0 | 4–6 | 是 | 永不黑屏 |
| CP-09 授权台账与审计追溯 | license_ledger、audit_event 27 列、env/action_kind、/api/audit | Must/P0 | 5–7 | 是 | 合规证据链 |
| **CP-10 规则化扩容与自动投产**（新） | 话术矩阵、变量槽词表、APScheduler、投产前审核门 | Must/P0 | 7–9 | 是 | 7×24 无人日更的前提 |
| **CP-11 库存周转与循环扰动**（新） | 日更率、老片退役、bundle 轮换、开场/收尾变体、序列打散、相似度抽样 | Must/P0 | 4–6 | 是 | 平台录播判定风险缓解 |
| CP-12 密钥与平台声明 | .env/KMS、Cookie 告警、平台侧主动声明 runbook | Must/P0 | 3–4 | 是 | 上线签核项 |
| CP-13 共享内核收敛与控制台 | 能力实现类抽共享内核、一壳两 profile、审计/告警页面 | Should/P1 | 8–13 | 否 | 不改持续返工，非首上线必须 |
| CP-14 参数集中与成本 | PolicyConfig、A 侧单侧成本账 | Should/P1 | 3–5 | 否 | 灰度后可调 |
| CP-15 兼容过渡收尾 | v1→v2 双写、存量 legacy 过渡 | Should/P1 | 2–4 | 否 | 取决于是否转码【待确认】 |
| 策略 A/B 实验、体验优化 | 规则热重载闭环、看板体验 | Could/P2 | 2–4 | 否 | 迭代 3 观察 |
| 多房间/多平台/在线生成 | — | Won't/本期 | — | 否 | 仅预留 room_id；在线生成**永久排除**（P-8） |

**工作量合计**：**P0 约 70–85 人天；P1/P2 约 15–22 人天；总计约 85–107 人天**（原 V1.1 为 80–127，净降约 15–20%）。各包为独立估算区间，合计按关键路径并行与共享内核复用折减，非逐包简单相加。

> **必须记录的判断修正**：拷问中曾凭直觉判断「B 退化为选片调度器，工作量应显著下调」，逐项算账后不成立。原因是删掉的在线链路在 V1.1 里本多标注为「改造」而非新建，省下的人天被「反循环 / 双层标识 / 自动投产 / 库存周转 / 进程守护 / DDL 与时钟治理」吃掉大半。**结构变了、总量没大幅变，重心从 B 侧在线生成整体转移到 A 侧内容多样性与合规。**

---

## 15. 阶段划分与里程碑

| 阶段 | 任务 | 依赖 | 关键路径 | 完成标准 |
|---|---|---|---|---|
| **S0 决策门** | 拍板 §20 共 21 项；**合规前置第 0 条签核**（规则冲突知情接受 + 双层标识范围） | — | **是** | 决策记录 + 风险接受签字冻结 |
| **S1 契约地基** | CP-01/CP-04 基础：UNIFIED_SPEC v2（含隐式标识字段）、契约 v2、21 表 DDL（含 schema_version）、intent_taxonomy、ref_data_registry | S0 | **是** | importer 跑通、字段完整率 100% |
| S2 持久化与幂等 | CP-04：五类幂等键、batch_id、断点续跑、单调钟/audit_id、参数状态分离、VACUUM 策略 | S1 | **是** | 强杀重启不丢 Job、冷却不清零、时钟回拨不出负 latency |
| **S3 离线合规与紧急制动** | CP-03：A 侧 `compliance_check`、双层标识、ComplianceGate 重写、安全态画面、双 client、watchdog、双时间戳 | S1 | **是** | 未审切片零入库；100 次隐藏=0；P99≤1s 可测 |
| S4 组合功能修复 | CP-02：role 五值物化、五索引、`_pick_composed`、语气连贯 | S1 | 否 | 240 表达复现 ≥200 种 |
| **S5 原子热加载** | CP-05：不可变目录、单一 ACTIVE、read-copy-verify、引用计数、一键回退、审核标记/隐式标识导入复核 | S1,S2 | **是** | replace 瞬间读一致=0 错配；未审包整包拒收 |
| S6 离线压测门禁 | CP-07：两 TODO 闭环、720×1280/25fps + bake/alpha 真规复测、Mac 24h、容量公式 C=1 | S1 | 否 | 真数过线；未过 halt→换后端→重定日更承诺 |
| S7 可观测与守护 | CP-06：supervisord/launchd + healthchecks.io + Alertmanager + 四类探针 + 6 类故障注入 + debug 端点 | S3,S5 | 否 | ≤2 分钟触达；B-core/壳停机仍告警；进程崩溃自动拉起 |
| S8 降级与主备 | CP-08：DyHub→LiveTap、通用无画面兜底、断网切本地安全态 | S5,S7 | 否 | 6 类注入均不黑屏 |
| S9 授权与审计 | CP-09：license_ledger 到期联动、audit_event 27 列、env 隔离、/api/audit | S1,S2 | 否 | 到期违规播出=0；演练数据不进 CP-09 分母 |
| **S10 内容供给（A 侧重心）** | CP-10：话术矩阵、变量槽词表、APScheduler 定时投产、投产前审核门 | S3,S6 | **是** | 连续 7 天自动投产、无重复投产、无未审切片 |
| S11 库存与循环扰动 | CP-11：日更率、老片退役、bundle 轮换、开场/收尾变体、序列打散、相似度抽样 | S5,S10 | 否 | 循环特征抽样通过；无「只播旧包」 |
| **S12 控制台与灰度上线** | CP-12/CP-13：一壳两 profile、/api 前缀、双层标识平台声明签核、灰度小流量、一键回退、上线 gate | S3,S5,S7,S10 | **是** | §12.7 十条 Go 条件满足，72h 灰度无 P0 |
| S13 共享内核与成本收尾 | CP-13/CP-14/CP-15：能力实现类抽内核、A 侧成本账、存量迁移收尾 | S12 | 否 | 模块唯一实现、成本归属准确 |
| S14 迭代 3 | 策略 A/B 实验、规则热重载闭环、体验优化 | S13 | 否 | 实验归因可回放 |

**关键路径**：S0 → S1 → S2/S3 → S5 → S6 + S7 → **S10（内容供给）** → S12 → LIVE。

**依赖说明（为什么这样切）**：压测门禁必须先于批量投产（不过线可能换后端，反向改变 spec 与成本模型）；契约 v2 是所有包前置；离线合规闸门 + 状态落盘必须先于自动投产（否则调度器会批量产出未审内容）；自动投产必须先于灰度（无稳定内容供给则 7×24 播不出）；原子热加载必须先于上新包；告警 + 进程守护必须先于 7×24。

---

## 16. 任务清单（WBS，Sprint 粒度）

> 每阶段拆为可独立验收的任务；编号 Sx.y。人力假设：1 主程 + 0.5 前端 + 0.5 运维兼职。

| 编号 | 任务 | 阶段 | P | 交付物 | 人天 | 依赖 |
|---|---|---|---|---|---|---|
| S0.1 | 21 项待确认决策会 + 合规前置风险接受签核 + 基线冻结 | S0 | P0 | 决策记录 | 0.5 | — |
| S1.1 | UNIFIED_SPEC v2 常量 + 两 profile + normalize.py + **隐式标识字段** | S1 | P0 | unified_spec.py | 2 | S0 |
| S1.2 | ContentContract v2 schema + 兼容矩阵 + validator registry（含 review/implicit_label） | S1 | P0 | contract_v2 schema | 3 | S0 |
| S1.3 | 21 表 SQLite DDL + PRAGMA + 索引（含 schema_version、env、action_kind、channel） | S1 | P0 | schema.sql | 3 | S0 |
| S1.4 | intent_taxonomy + ref_data_registry（含话术模板/变量槽/表达变体组） | S1 | P0 | 映射表+注册表 | 2 | S0 |
| S2.1 | job_orchestrator 八级 + batch_id + 断点续跑 | S2 | P0 | 编排器 | 3 | S1.2,S1.3 |
| S2.2 | 五类幂等键 + event_idem 统一登记 | S2 | P0 | 幂等服务 | 3 | S1.3 |
| S2.3 | 单调钟/墙钟分离 + audit_id 时序真值 + VACUUM 策略 | S2 | P0 | 时间基准服务 | 2 | S1.3 |
| S2.4 | schema_version + 幂等 migration + 启动版本校验 | S2 | P0 | 迁移器 | 2 | S1.3 |
| S2.5 | 参数状态分离 + policy_config 热更新 | S2 | P0 | 配置服务 | 2 | S1.3 |
| S3.1 | A 侧 `compliance_check()` 三类规则 + 审核标记写 manifest | S3 | P0 | 离线审核门 | 3 | S1.4 |
| S3.2 | 隐式标识写入 + QC 逐条校验 + 导入复核 | S3 | P0 | 双层标识（隐式） | 2 | S1.1 |
| S3.3 | ComplianceGate 重写：EMERGENCY_STOP/SAFE/AI_LIVE + 双 client + watchdog | S3 | P0 | 闸门中间件 | 4 | S1.2 |
| S3.4 | 安全态画面源 + AI 显式标识周期自检 + /api/recover | S3 | P0 | 安全态 | 2 | S3.3 |
| S3.5 | 双时间戳打点（单调钟）+ audit_event 写入 | S3 | P0 | 打点实现 | 2 | S1.3,S3.3 |
| S4.1 | role/topic 物化 + 五索引 + `_pick_composed` 修复 | S4 | P0 | 组合选片 | 4 | S1.2,S1.4 |
| S4.2 | 语气连贯预设组 + 缺值边界告警 | S4 | P0 | 兼容矩阵 | 1 | S4.1 |
| S5.1 | BundleBuilder 不可变目录 + CHECKSUMS 覆盖媒体 | S5 | P0 | 打包器 | 3 | S1.2 |
| S5.2 | BundleImporter verify + 单一 ACTIVE + read-copy-verify | S5 | P0 | 导入器 | 4 | S2.2,S5.1 |
| S5.3 | 审核标记/隐式标识逐条复核 + 整包拒收 | S5 | P0 | 导入复核 | 2 | S3.1,S5.2 |
| S5.4 | 引用计数延迟删除 + prev_version 一键回退 + FS 权威对账 | S5 | P0 | 回退机制 | 3 | S5.2 |
| S6.1 | 补两处压测 TODO + 离线四项 gate 脚本（删实时 FPS） | S6 | P0 | 压测脚本 | 3 | S1.1 |
| S6.2 | 720×1280/25fps + bake/alpha 真规复测（离线放行唯一依据） | S6 | P0 | 真数报告 | 2 | S6.1 |
| S6.3 | Mac 24h 稳定性 + 容量公式 C=1 + 日更吞吐验证 | S6 | P0 | 稳定性报告 | 2 | S6.1 |
| S7.1 | supervisord/launchd 六进程守护 + 开机自启 | S7 | P0 | 守护配置 | 2 | — |
| S7.2 | healthchecks.io 死人开关 + Alertmanager grouping/inhibition + 四类探针 | S7 | P0 | 告警链路 | 2 | S3.5,S5.2 |
| S7.3 | alert_event 触达流水 + channel 字段 + /api/alerts 薄封装 + debug 端点 | S7 | P0 | 告警查询 | 2 | S1.3 |
| S7.4 | 6 类故障注入（含断网）验证 ≤2 分钟触达 | S7 | P0 | 注入测试 | 2 | S7.2 |
| S8.1 | DyHub→LiveTap 主备 + Cookie 失效告警 + 游客态 | S8 | P0 | 主备适配 | 3 | S7.2 |
| S8.2 | 通用无画面兜底 + 断网切本地安全态（删云卡降级链） | S8 | P0 | 降级链 | 3 | S5.2,S7.4 |
| S9.1 | license_ledger 到期扫描 + hard_offline 联动 | S9 | P0 | 授权台账 | 3 | S1.3 |
| S9.2 | audit_event 27 列 append-only + env 隔离 + /api/audit（audit_id 时序） | S9 | P0 | 审计查询 | 3 | S2.2,S3.5 |
| S10.1 | 规则化扩容矩阵（模板×变量槽×表达变体，纯函数） | S10 | P0 | 话术矩阵 | 4 | S1.4 |
| S10.2 | APScheduler 定时投产 + 投产前审核门 + 连续失败暂停 | S10 | P0 | 自动投产 | 3 | S3.1,S6 |
| S10.3 | 词表维护台 + 矩阵容量余量监控（≥3×） | S10 | P0 | 维护台 | 2 | S10.1 |
| S11.1 | 日更率/老片退役/bundle 版本轮换 | S11 | P0 | 库存周转 | 2 | S5.2,S10 |
| S11.2 | 循环扰动（开场收尾变体/序列打散）+ 相似度抽样 | S11 | P0 | 循环特征 | 3 | S11.1 |
| S12.1 | .env/KMS 注入 + 不入库校验 + 平台侧主动声明 runbook 签核 | S12 | P0 | 密钥+声明 | 2 | S1.3 |
| S12.2 | console 壳两 profile + 紧急制动顶栏 + env 审计筛选 + 12 页面 | S12 | P0 | 控制台 | 6 | S3,S5 |
| S12.3 | 灰度小流量 + 一键回退演练 + §12.7 十条 gate 检查 | S12 | P0 | 灰度报告 | 3 | S7,S8,S9,S10 |
| S13.1 | 能力实现类抽共享内核（含 render_backend 缩编） | S13 | P1 | 共享库 | 6 | S12 |
| S13.2 | PolicyConfig 参数集中 + A 侧单侧成本账 + 存量迁移收尾 | S13 | P1 | 配置+成本账 | 4 | S12 |
| S14.1 | 策略 A/B 实验归因 + 规则热重载闭环 + 体验优化 | S14 | P2 | 实验框架 | 4 | S13 |

**任务合计**：P0 约 70–85 人天；P1/P2 约 15–22 人天（含区间折减，见 §14）。

---

## 17. 交付物清单

| 阶段 | 交付物 | 验收标准 |
|---|---|---|
| S0 | 决策记录 + **合规风险接受签字** | §20 全部拍板；第 0 条前置签核完成 |
| S1 | unified_spec.py、contract_v2 schema、schema.sql（21 表）、intent_taxonomy、ref_data_registry | importer 跑通、字段完整率 100%、隐式标识字段就位 |
| S2 | job_orchestrator、幂等服务、时间基准服务、迁移器、配置服务 | 强杀重启不丢 Job；时钟回拨不出负 latency |
| S3 | 离线审核门、双层标识、紧急制动闸门、安全态画面、双时间戳打点 | 未审切片零入库；100 次隐藏=0；P99≤1s 可测 |
| S4 | 组合选片模块、五索引 | 240 表达 ≥200 种、语气一致 |
| S5 | BundleBuilder/Importer、导入复核、回退机制 | 读一致、篡改检出、未审包拒收、一键回退可用 |
| S6 | 压测脚本与真数报告 | 离线四项过线、720 真规复测、24h 稳定、C=1 标注 |
| S7 | 守护配置、告警链路、触达流水、注入测试报告 | ≤2 分钟触达；B-core/壳停机仍告警；进程崩溃自动拉起 |
| S8 | 降级链、主备适配 | 6 类注入均不黑屏；断网切本地安全态 |
| S9 | 授权台账、审计查询 | 到期违规=0；身份四列 100%；env 隔离生效 |
| S10 | 话术矩阵、自动投产、维护台 | 连续 7 天按时投产、无重复、无未审切片 |
| S11 | 库存周转、循环特征报告 | 无「只播旧包」；相似度抽样通过 |
| S12 | console 壳、密钥与平台声明、灰度报告 | §12.7 十条 Go 条件、72h 无 P0 |
| S13–S14 | 共享库、配置成本账、实验框架 | 模块唯一实现、成本归属准确 |

---

## 18. 风险清单与应对

| 编号 | 风险 | 概率 | 影响 | 应对 / 状态 |
|---|---|---|---|---|
| **R-1** | **平台规则冲突**：抖音要求真人实时驱动、不允许完全 AI 互动；本形态全 AI + 预设循环双重命中 | **高** | **高** | **已知并接受**（U-2）。写进 §0.3 / §12.7 第 0 条，明确非「设计已合规」；双层标识 + 平台声明全做；若换渠道需重选事件源与成本模型 |
| **R-2** | **录播判定**：200 条 × 8s → 约 10800 播次/天 → 每片日重复约 54 次，帧级/话术级/讲解顺序信号全命中 | **高** | 高 | **已知并接受**（U-4 起步 200 条）。循环扰动 + 库存轮换做缓解但不承诺规避；§5.3 抽样验收；可选升级到千条级或分场次 bundle |
| R-3 | 压测规格错配（512 真数外推 720 失败） | 中高 | 高 | 门禁强制 720×1280/25fps + bake/alpha 真规复测，为离线放行唯一依据 |
| R-4 | 压测不过线（4060 8G 物理限制） | 中 | 高 | S6 硬 gate；halt → 换云卡/API → 重定日更承诺 |
| R-5 | DyHub 被风控 / 页面改版 | 中 | 高 | LiveTap 主备 + Cookie 失效告警 + 基线循环兜底；两源均挂则只播基线 + 告警（不再有「人工事件源」） |
| R-6 | 组合功能塌缩（role 物化失败） | 中 | 高 | 单切片缺值物化 single + 告警可见；索引缺失整包拒收；**升 P0 后重点验收** |
| R-7 | 授权到期/撤销未联动导致违规播出 | 低中 | 高 | license_ledger + 到期扫描事务内置 retired + hard_offline + 重生成 bundle |
| **R-8** | **审计证据单点**：不备份，盘坏即 `audit_event` 全量丢失，而它是合规验收唯一证据源 | 中 | 高 | **已接受**（U-8）。三处「可举证」改「在 DB 完好期间」best-effort；RPO=全量丢失显式记录；后续启用 litestream 可关闭 |
| R-9 | 自动投产调度失败 / 重复投产 / 产出未审切片 | 中 | 高 | 投产前强制审核门；batch_id 幂等；连续 3 批失败暂停转人工；7 天连续验证 |
| R-10 | 词表质量决定内容上限（全规则化扩容的代价） | 中 | 中 | 矩阵容量 ≥3× 余量监控；词表版本化可回溯；抽检不通过可批量下架同组切片 |
| R-11 | 断网时告警不可达 | 中 | 高 | 已由外部 dead-man's switch + 本地安全态闭环（§11.3），channel 字段举证 |
| R-12 | 时钟回拨导致 latency 为负 / 审计窗口记录消失 | 低 | 高 | 单调钟耗时 + audit_id 时序真值（§8.7） |
| R-13 | DDL 迁移锁库影响 7×24 | 低中 | 中 | 仅 DRY-RUN 窗口执行 + 启动版本校验拒绝隐式迁移 |
| R-14 | 隐式标识合规口径或平台功能变更 | 中 | 中 | 字段化 + QC 校验 + 导入复核三层；§20-2 预留换渠道重选 |
| R-15 | bundle 热加载并发不一致 | 低中 | 中 | 故障注入（replace 瞬间读、强杀 reader）；FS 权威 + DB 只追不写 |
| R-16 | 真实感策略被判定为规避录播检测 | 中高 | 高 | 已从卖点重定性为风险项；扰动参数可审计、可关闭、不隐藏；保持 V1「不是用来规避平台监管」立场 |

---

## 19. 被否决方案与理由（含本轮作废的轮子）

| 被否决方案 | 理由 |
|---|---|
| **保留在线生成链路**（L3 LLM / 云卡实时渲染 / output_guard / FPS 实时门禁） | 与「播出侧唯一能做的是选哪一条」冲突；为不存在的能力建降级树、门禁与成本账，是最重的重复造轮子 |
| **LLM 搬离线扩写 / 人工编写 / 采购第三方话术** | 用户选全规则化扩容；离线可全审、成本可控、无幻觉与供应链合规链条 |
| **引入值守态及 7 项衍生机制**（session_state.attendance / 禁热更新 / 心跳超时 / Scene 分档 / target_scene / 第 9 类 event_type / CP-09 分母拆分） | 系统本无此概念；通用「无画面→回基线循环」兜底已覆盖；评审过程自造轮子，整体撤回（§1.4） |
| **紧急制动终态：直接下播 / 回基线循环继续播 / 冻结末帧** | 分别违背永不黑屏、「停止」语义被稀释、长时间定格被判录播；选安全态画面不停播 |
| **隐式标识「待法务」不做** | 全 AI 母题下双层标识是 P0 硬门禁，第 1 轮建议被第 2 轮推翻 |
| **本期做备份（本地/云）** | 用户裁决不做；但三处「可举证」必须改 best-effort 措辞，避免虚假承诺 |
| **DRY-RUN 与 LIVE 分库隔离 / 只在 reason 标演练前缀** | 前者多一套连接与迁移、反单一壳收敛；后者靠字符串匹配无法强约束与索引 |
| **断网即下播 / 保持画面不变 / 只告警不改本地行为** | 分别违背永不黑屏、定格被判异常、告警与故障同网线必然发不出 |
| **扩库到千条级 / 按场次切 bundle / 完全不控循环** | 用户选起步 200 + 日更轮换；前两者 A 侧首期量数倍上升，后者明确接受限流封号风险但无缓解 |
| **全自研告警聚合 / 全套 Prometheus 栈** | 前者是 Alertmanager 原生能力；后者与单人小团队人力假设冲突（§16 原判断成立） |
| **离线批量也卡 FPS≥25** | V1.1 已否决；V2.0 更彻底——实时场景整体删除，FPS 实时门禁失去对象 |
| **A/B 合并为单体 / 引入 Celery+Redis / ffmpeg concat 省调度器** | 失败模式与算力模型不同；200 条/日更、批内串行；丢掉按事件跳转的核心价值 |
| **沿用 Wav2Lip / DouyinLiveWebFetcher / openblive / 赛博小雅代码** | 权重禁商用 / 作者禁商用 / B 站专用 / AGPL 传染 |
| **P99 用 `percentile()`** | SQLite 无此函数；改窗口函数 ROW_NUMBER + COUNT OVER + CEIL |
| **告警寄生 B-core / console 壳** | 宿主挂则告警同挂，违背 7×24 |
| **DB 投影先于 FS 或 DB 失败回滚 FS** | 会重演「新索引+旧指针」事故；FS 唯一权威 |
| **`cp *.db` 做备份** | WAL 模式下直接拷文件会丢未 checkpoint 数据（若未来启用备份） |
| 合规事件中 `actor_role` 记 `scheduler` | 调度器无合规写权限，记 scheduler 说明闸门失效，判 FAIL |

---

## 20. 待确认事项（需用户拍板，按影响排序）

> 全部按 §0.4 默认基线推进，审核时可改。**U-1～U-11 已由用户在拷问中拍板，此处保留为可复议项，不再重复询问。**

| 编号 | 问题 | 默认基线 | 若改选的返工影响 |
|---|---|---|---|
| 1 | 产品形态是否确认单一运行形态、**不引入任何值守态** | 确认；全无人、7×24、预设 100% | 引入则状态机/审计/CP-09 全部重做，且与前提冲突 |
| 2 | 上线定位是否维持抖音带货 + 知情接受风险 | 维持；若换渠道需重选事件源/成本/端口 | 换渠道则 §2 合规章节与 DyHub 链路整体重选 |
| 3 | 播出侧是否严格只读片库（P-8） | 严格只读 | 放宽则在线生成链路与其门禁需整体回建 |
| 4 | 内容来源是否维持全规则化扩容 | 维持（不引入生成式模型） | 改离线 LLM 扩写则需加审核环节与成本账 |
| 5 | 日更投产是否用 APScheduler + 投产前审核门 | 用 | 改手工则 7×24 无人日更不成立 |
| 6 | 库存是否维持起步 200 条 + 日更轮换 | 维持；每片日重复约 54 次为已知风险 | 扩千条或分场次则 A 侧首期量数倍上升 |
| 7 | 紧急制动终态是否为安全态画面不停播 | 是 | 改下播则「永不黑屏」与账号权重需重估 |
| 8 | 30→25fps 是否有意、loudnorm 是否有意舍弃 | 25fps + 补回 loudnorm | 改回则 unified_spec/QC/normalize 全量回调 + 存量迁移 |
| 9 | 接受契约 breaking change 1.0→2.0 | 接受 + 双写兼容 + importer | 不接受则 role/topic 走可选字段，组合修复受限 |
| 10 | 30fps 存量双 spec 并存还是全量转码 | 双 spec + legacy，禁跨 spec 拼接 | 全量转码需一次性成本 + QC 重跑 |
| 11 | 本期是否做多直播间 matrix | 不做，仅预留 room_id | 做则全链路按 room 隔离、bundle 读写锁，复杂度陡增 |
| 12 | 架构是否维持 shared-core + A/B 两进程 + 单一壳 | 维持；不合并、不引入 Celery/K8s | 合并则失败模式与算力模型混同 |
| 13 | 意图真值是否维持显式字段 + intent_taxonomy 单一源 | 维持（确定性代码） | 改回 response_key 前缀推断则组合选片功能失效 |
| 14 | bundle 策略是否维持不可变目录 + 单一 ACTIVE + 7 天保留 | 维持 | 缩短保留期则回退窗口变小 |
| 15 | 备份是否维持本期不做 | 维持；举证为 best-effort | 启用则需选 litestream / 定时 .backup / 云存储并评估隐私 |
| 16 | 告警是否维持现成件优先 | 维持 | 改全自研则 S7 工作量回升且断网场景回退 |
| 17 | 容量口径是否维持 `C=1` + `T_success≤82s` | 维持；108s 仅理论上限 | 并行化则公式改 ×C 且显存门禁按 C 倍重设 |
| 18 | 720 真规显存阈值是否维持 FlashHead≤7000MB / TTS≤2500MB | 维持（A 侧离线批量） | 放宽则带病上线 |
| 19 | 720 未过是否维持 halt → 换云卡/API → 重定日更承诺 | 维持 | 不设 halt 则违背 gate |
| 20 | 授权撤销是否维持 hard_offline | 维持 | 改仅告警则合规责任落人工 |
| 21 | 8s/条是否作为容量计算常量入库 | 是 | 不定则循环特征与播次估算无基准 |

**已定版、不再是待确认**：`actor_source` 六值枚举；厂商 API connect 2s / read 30s 超时；压测四项阈值（只可收紧不可放宽）；`env` 三值服务端写入；`action_kind` 二值；隐式标识必做（不再待法务）；`audit_id` 为时序真值；VACUUM 仅维护窗口。

---

## 21. 结语与下一步

V1.1 是一份合格的「上线级工程设计」，但它的合规母题是「真人实时驱动、随时可接管」。用户明确的系统前提是「全无人、100% 预设切片」——这不是一个可以打补丁消化的差异，而是产品定义与 7 份基线文档首要红线的正面冲突。V2.0 据此重做基线：**B 退化为只读选片调度器、合规整体前移到 A 侧离线、ComplianceGate 重写为紧急制动、AI 标识升为双层 P0、容量拆成生产吞吐与循环特征两个指标、告警改现成件优先、并补齐进程守护 / 时钟基准 / DDL 迁移 / env 隔离等 10 项 V1.1 新欠的债**。

同时必须如实说明三件事：

1. **R-1 平台规则冲突是「已知并接受」，不是「已解决」**。任何把本设计表述为「已合规」的说法都不成立；§12.7 把它列为第 0 条一票否决式前置签核。
2. **工作量净降只有 15–20%**（80–127 → 85–107 人天），修正了「B 退化后应显著下调」的直觉判断；重心从 B 侧在线生成整体转移到 A 侧内容多样性与合规。
3. **举证能力是 best-effort**：本期不备份，单盘故障即 `audit_event` 全量丢失，已在 §8.9 与 R-8 显式记录并标注已接受。

**当前状态：V2.0 设计与开发计划已定稿，未编写任何代码、未执行任何开发。**

**下一步（需用户确认）**：
1. 审核本基线，重点看 §0.3 合规前置、§0.7 裁决清单、§14 工作量重估，以及 §20 的 21 项待确认（其中 U-1～U-11 已拍板，可只复核不重答）；
2. 拍板后冻结 V2.0 为开发基线，V1.1 归档封存；
3. 明确开发启动方式：按 S0→S1 顺序全量推进，或从 S1 契约地基 / S10 内容供给开始试点；
4. 审核通过后按 §15 阶段划分与 §16 WBS 进入开发，每阶段以「可 dry-run 验证」为完成标准。

> 再次声明：本轮仅完成设计基线的重做与冻结，**未开始编码、未执行任何开发任务**。进入开发阶段以用户明确审核通过本计划为前提。
