# 系统 A（内容工厂）/ 系统 B（播出导演）优化后完整系统设计与详细开发计划

> 版本：V1.1（Final Design Freeze，最终设计冻结版）｜ 日期：2026-11-27
> 输入：《系统A/B架构评审报告》44 条评审意见 + 7 份原始文档 + `dh_lab/` 代码实证 + 8 位成员三轮会签终版口径
> 团队：首席交付架构师高屋建（汇编）／架构梁承宇／产品许可研／数据储海量／智能体安智体／后端程不宕／前端颜可心／DevOps 陆上线／QA 凌无缺
> **状态：设计与计划已冻结（V1.1），尚未编写任何代码、未执行任何开发。等待用户审核通过开发计划后进入开发阶段。**
> 说明：凡【待确认】均为需用户拍板的决策点（统一见 §13）；默认基线见 §0.3。V1.1 相对 V1.0 并入 8 位成员最终会签增量（QA v1.1→v1.6、DevOps 部署契约、前端 R11–R13、数据层最终冻结、后端接口最终清单），并新增 §0.5「终版裁决与纠错清单」集中呈现决定性口径。
>
> **【归档声明 2026-11-27】本文件已被《系统AB_设计基线V2_全无人预设切片直播.md》（V2.0）取代，降级为历史基线，仅作对照，不再作为开发依据。** V2.0 因产品前提变更（全无人 + 100% 预设切片）导致合规母题、系统 B 定位、压测对象同时改变，故重做基线而非增量修订；差异对照见 V2.0 §0.2 与 §13。

---

## 0. 执行摘要

### 0.1 一句话定义

以「源码级共享内核 shared-core + A/B 两进程独立部署」为骨架，用**一份带版本的契约 v2、一个 WAL 持久化层、一道独立合规闸门、一套监控告警、一轮压测门禁**把两套原型抬升为可上线系统——A 把商品／话术／形象批量变成合规切片与合同，B 把事件＋切片库编排成流畅、真实、随时可接管的直播画面，二者仅通过不可变版本化资源包与 ContentContract 耦合。

### 0.2 从"原型级"到"上线级"的五个核心变化

1. **内存态 → 落盘态**：Job／合同／冷却／授权／审计／bundle 版本不再随进程重启归零。
2. **约定式合规 → 代码式闸门**：ComplianceGate 独占 OBS 场景／标识写权限，调度器只"提议"不"执行"；output_guard 在线拦截 LLM 输出；1 秒接管可用 `audit_event.latency_ms` 实测举证。
3. **非原子热加载 → 不可变版本化**：单一 ACTIVE 指针一次 replace + read-copy-verify + 引用计数延迟删除 + 一键回退；FS 为唯一权威源、DB 仅投影。
4. **无版本契约 → 契约 v2**：schema_version + 兼容矩阵 + validator registry + importer + 五张索引（含修复组合功能的 by_role/by_intent_role）。
5. **无观测／无门禁 → 可观测＋硬 gate**：运行时探针＋分级告警；压测四项过线才准批量投产。

### 0.3 默认基线（【待确认】项暂按此推进，用户审核时可改）

| 项 | 默认基线 | 对应待确认 |
|---|---|---|
| 编码基线 | 25fps + 补回 `loudnorm=I=-16:TP=-1.5:LRA=11`；两 profile（bake/h264、alpha/vp9-yuva） | §13-1 |
| 契约 | 接受 1.0→2.0 breaking change，validator registry + importer + 双写兼容期 | §13-4 |
| 存量 30fps | 标 `legacy-v1-30fps` 双 spec 并存，禁跨 spec 拼接，禁产新片 | §13-5 |
| 多直播间 | 本期不做，仅预留 room_id（默认 "default"） | §13-2 |
| 内存态恢复 | 冷却与 last_event_at 落盘；SessionMemory.user_asks 可只内存 | §13-3 |
| 架构 | 共享内核 + 两进程独立部署；不合并、不引入 Celery/K8s | §13-7 |
| 人工接管 | 对外 SLA 任意状态 1s 生效、验收 P99≤1s；内部 watchdog≤200ms 取严 | §13-12 |
| 意图真值 | intent/role/topic 显式字段为运行时真值，importer 物化；intent_taxonomy 单一映射源；确定性代码、不走 LLM | §13-9 |
| bundle | 不可变版本目录 + 单一 ACTIVE 指针一次 replace + FS 权威 + 保留 7 天 | §13-17 |
| 成本归属 | 云卡兜底归 B；批量生产／alpha 存储 CDN 归 A | §13-6 |
| 授权撤销 | hard_offline 硬下线；弹幕日志按"采纳/播放事件 + 昵称脱敏" | §13-14/15 |
| FPS 适用范围 | **FPS≥25 仅约束实时兜底场景**；离线批量由 T_success≤82s + 显存门禁覆盖，不卡 FPS | §13-19（本轮新增） |
| 容量承诺口径 | **T_success≤82s 为可承诺 ≥200 条/晚的口径**；108s 仅为理论上限，不作对外承诺 | §13-20（本轮新增） |
| 720 真规显存阈值 | FlashHead≤7000MB、TTS Q8≤2500MB；物理硬顶<8GB、系统级开发目标≤7.5GB | §13-21（本轮新增） |
| 720 真规未过处置 | 若 FlashHead>7000MB→halt→换云卡/API→重定 ≥200 承诺 | §13-22（本轮新增） |

### 0.4 当前上线裁断（QA）

**当前状态 = No-Go**。44 条评审意见尚未逐条闭环、压测无真数（≥200 条/晚仍是推算）、合规闸门尚未代码化。达到 §18 的 9 条 Go 条件后方可上线。

### 0.5 终版裁决与纠错清单（8 位成员三轮会签冻结，V1.1 新增）

> 下列条目是 V1.0 汇编之后、团队跨角色会签产生的决定性口径与纠错，已并入全文对应章节。标注「待拍板」者已在 §13 单列，按默认基线推进；其余为技术裁定，无需用户决策。

**一、待用户拍板的关键裁决（影响成本/承诺，务必审核）**

| 编号 | 裁决点 | 团队一致建议 | 反对选择的代价 | 落点 |
|---|---|---|---|---|
| A | FPS≥25 适用范围 | 仅实时兜底场景卡 FPS；离线批量不卡 FPS，改用 T_success≤82s + 显存门禁 | 若离线也卡 FPS，4060 上 720 真规大概率 No-Go，被迫上云卡，月成本约 15 元→约 390 元 | §8/§9/§13-19 |
| B | 容量口径 82s vs 108s | 82s 为对外可承诺 ≥200 条/晚；108s 仅理论上限 | 用 108s 承诺将在晚高峰批次超时，损坏 SLA | §5.5/§13-20 |
| C | 720 真规组件级显存阈值 | FlashHead≤7000MB、TTS Q8≤2500MB（系统级≤7.5GB、物理硬顶<8GB） | 沿用 512 档位外推或阈值过松会在 720 真规爆显存 | §8/§13-21 |
| D | 720 真规 FlashHead>7000MB 处置 | 确认 halt→换云卡/API→重定 ≥200 承诺 | 不设 halt 则带病上线，违背 §18 gate | §8/§13-22 |

**二、技术裁定与纠错（不需用户决策，已定版）**

| 条目 | 终版口径 | 纠错原因 |
|---|---|---|
| elapsed_ms / latency_ms / e2e_ms 三量 | `latency_ms`＝handler 入口→OBS 生效，是 CP-09 唯一验收口径；`elapsed_ms` 同源同值仅面板即时呈现；`e2e_ms` 为前端体验观测，不参与 SLA | FastAPI handler 拿不到前端发出时刻，原"elapsed 含网络往返"口径不成立 |
| P99 SQL 实现 | SQLite 无 `percentile()`；改用 `ROW_NUMBER() OVER (ORDER BY latency_ms)` + `COUNT(*) OVER ()` + `WHERE rn = CAST(CEIL(n*0.99) AS INTEGER)` | `percentile()` 是 PG/Oracle 语法，SQLite 报 `no such function` |
| P99 零容忍口径 | 50 样本下 CEIL(50×0.99)=50，实际取最大值，即"50 次全部 ≤1s"零容忍，非宽松统计 | 避免误读为"允许 1 次超 1s" |
| actor/actor_role/actor_source/occurred_at | 四列全 NOT NULL；合规事件 actor_role 只允许 `operator`／`gate`（出现 `scheduler` 判 FAIL，`auditor` 仅用于 spot_check）；actor_source 六类 | 原 DDL 两列 nullable 与 CP-09"身份四列 100%"自相矛盾 |
| actor_source 六值 | console / http / sensitive_topic / output_guard / watchdog / gate | 原仅四类，自动触发面（watchdog/gate）无法举证 |
| alert_event 独立进程 | monitor+alerter 独立进程，不依赖 B-core 或 console 壳；自监控；告警触达≤2 分钟；append-only 热存 30 天+原始冷存+聚合摘要长期 | 原设计告警寄生在 B-core，B-core 挂则告警也挂 |
| 新增"切换失败"探针 | 探针扩为健康/业务/合规/切换失败四类；五类故障注入全部≤2 分钟触达 | 切换失败是 1s 接管失败的直接前兆，原未覆盖 |
| /api/alerts 聚合语义 | 按 id 全局聚合带 `repeat_count`，默认全量+可选固定 `since`，cursor=(ts,alert_id)；壳聚合加计数 | 多条同类告警刷屏，需聚合降噪 |
| 壳路由 | `CONSOLE_API_BASE` 恒为 8765；上游 `BACKEND_A_URL`=8767、`BACKEND_B_URL`=8766、DyHub 8757、OBS WS 4455；`/api/bundle/import`、`/api/bundle/rollback` 强制转 B-core，最长前缀优先 | 按 profile 切 base 会破坏"单一壳"；bundle 属 B 侧语义 |
| debug 端点 | `/api/debug/ratelimit`、`/api/debug/active-bundle`，仅 DRY-RUN/灰度开放、LIVE 关闭，只读 | 无端点则限流/版本状态无法 DB 可举证 |
| 错误双判定 | HTTP 状态码 + 业务 `code` 双判定；前端两者皆判 | 单看 HTTP 200 会漏掉业务失败 |
| 容量公式 | `N_max = W × U × S / T_success`，W=6h=21600s、U=0.85、S=0.9 → `N_max = 16524 / T_success` | 由压测真数反推可承诺容量，替代拍脑袋 |
| 组合功能失效纠错 | 显式 `semantic.intent/role/topic` 为运行时真值由 importer 物化；缺 role 单切片物化 single + 告警可见；索引整体缺失才整包拒收 | 代码实证 role 缺失致"24 条组合 240 表达"塌成单条轮播 |
| bundle 热加载纠错 | 不可变版本目录+单一 ACTIVE 指针一次 replace，FS 唯一权威、DB 仅投影，`projection_dirty=1` 后台补偿绝不回滚 FS | 现有两次 replace 正是"新索引+旧指针"窗口成因 |

---

# 第一部分：优化后完整系统设计

## 1. 设计原则与评审落实总表

### 1.1 七条设计原则（所有模块、接口、测试必须遵守）

| 编号 | 原则 | 含义 |
|---|---|---|
| P-1 | 依赖铁律 | shared-core 不依赖 A/B；A、B 只依赖 shared-core；console 只是壳；禁止循环依赖 |
| P-2 | 单一事实源 | ContentContract v2 是元数据唯一真值；manifest/dispatch_index 为可重建派生视图 |
| P-3 | 参数与状态分离 | PolicyConfig 热更新不得重置 SessionMemory／cooldown／播出状态 |
| P-4 | 合规不可绕过 | 人工接管／AI 标识／output_guard 独立于调度链路，代码层强制 |
| P-5 | 幂等优先 | 所有跨进程／可重放入口必须有幂等键，重试不得重复扣费／写合同／调度 |
| P-6 | 现成轮子优先 | ffmpeg／OBS／DyHub／LiveTap／FastAPI／SQLite／Prometheus／pydantic-settings 直接用；排除 Wav2Lip／DouyinLiveWebFetcher／openblive／赛博小雅代码 |
| P-7 | 不过度设计 | 不引入 Celery/K8s、不合并 A/B、本期不做多房间（仅预留 room_id） |

### 1.2 评审意见逐条落实映射（44 条全覆盖）

> 细化人缩写：DE=数据／AE=智能体／BE=后端／FE=前端／OPS=DevOps／QA=测试。主理人裁决见 §1.3。

**§1.1 上线阻断级 P0（10 条）**

| 编号 | 落点模块／流程 | 设计改动 | 改动原因 | 验收判据 | 细化人 |
|---|---|---|---|---|---|
| 1 | 新增 monitor+alerter（B）+ 基础设施 | **独立进程**四类探针（健康：OBS/DyHub/编码进程；业务：队列/命中率/黑帧；合规：AI 标识/接管时效；**切换失败**）；DRY-RUN/LIVE 分级；webhook 推企微/钉钉 | B 宣称 7×24 却无运行时故障发现手段；告警寄生 B-core 会随之挂 | 注入 OBS 断连、DyHub 断流、切换失败等 5 类，≤2 分钟触达；B-core 停机仍告警 | OPS |
| 2 | 新增 bench_gate（A）+ 补两处 TODO | D2 前插硬 gate：显存/FPS/RTF/30min 四项；补 `run_one_step()`/`synthesize()`；B 侧 Mac 24h 稳定性 | 压测不过应换方案，A 落地顺序无压测阶段 | gate 未过禁止投产；四项有真数；**追加真实规格复测** | QA+OPS |
| 3 | 基础设施 SQLite(WAL) + 流程1/4/6/10 | Job/合同/审计/冷却/last_event_at/授权/bundle 版本落盘；定义重启续跑；冷却与 last_event_at 必须落盘 | 代码实证 `content_factory.self.jobs` 为内存 Dict，重启全丢 | 强杀重启：冷却未清零、Job 断点续跑、合同不重复写 | DE+BE |
| 4 | dispatch_index.py + BundleBuilder/Importer + 流程2 | 不可变版本目录 + 单一 ACTIVE 指针一次 replace + read-copy-verify + 引用计数延迟删除 + prev_version 回退；**FS 唯一权威、DB 仅投影** | 两次独立 replace 非原子，可读到"新索引+旧指针"拿错切片；直接冲击 1s 接管 | 故障注入：replace 瞬间并发读一致；强杀 reader 后可回退 | BE+QA |
| 5 | 基础设施「配置与密钥」 | 本地 `.env`+pydantic-settings 不入库；生产 KMS/Vault；Cookie 失效告警而非静默游客态；接口层只记 key_id | DYHUB_COOKIE 含 sessionid_ss 不入 git；按秒计费厂商必有 key | 密钥零入库；模拟 Cookie 失效触发告警且非静默游客态 | OPS+BE |
| 6 | 基础设施 audit_event 表（25 列）+ 流程11 | 五类及以上审计事件（导入/接管/AI 标识变更/抽检/授权/策略/回滚/output_guard 拦截），append-only 双 TRIGGER | V1 §8.5"弹幕 30 天、hash 永久"、故事3"定位责任人"未继承 | 各事件可按时间+责任人追溯；字段完整率 100% | DE+BE |
| 7 | 新增 ComplianceGate Middleware + 流程6 | 独立于调度器，独占 OBS 场景/标识源写权限；调度器只提议；受限 ObsClient 白名单；watchdog≤200ms；**接管双时间戳打点** | `switch_to_human()` 写在调度器内，合规靠约定非闸门 | 调度器无场景/标识写权限；P99(latency_ms)≤1s；AI 标识隐藏=0 | AE+BE |
| 8 | compliance_guard.output_guard + 流程7 | 决策链末端、播出前同步过滤：广告法词库（与 A 共用）+ 商品数字一致性比对 + 敏感黑名单；命中降级切片 | A 侧离线批过滤，B 在线 LLM 零过滤 | 未过滤文本零播出；注入编造价格/敏感词均被拦 | AE |
| 9 | license_ledger + 到期扫描 | 主体/范围/到期/证据；到期前告警；到期自动禁止入库与播出；撤销 hard_offline | A 验收只要求"可登记"，无联动；V1 引赔 25 万判例 | 到期切片入库与播出双禁止；撤销可硬下线 | DE |
| 10 | 全局失败降级总树（§6.7）+ 流程3/8/9 | A：API→4060→放弃告警；B：切片→过场→兜底→人工；包拒收→维持旧包；DyHub→LiveTap→人工事件源 | "保留 4060 退路"只在风险里；云卡挂了无下一级 | 每级故障注入验证自动降级且不黑屏 | 架构师+OPS |

**§1.2 架构硬伤级 P1（7 条）**

| 编号 | 落点 | 设计改动 | 原因 | 验收判据 | 细化人 |
|---|---|---|---|---|---|
| 11 | unified_spec.py | 25fps + 补回 loudnorm；存量 30fps 标 legacy 过渡；禁跨 spec 拼接 | V1 30fps+loudnorm，A/B 改 25fps 且 loudnorm 消失 | 新片 100% 25fps+含 loudnorm；跨 spec 拼接被拒 | BE+QA |
| 12 | unified_spec.py 两 profile + QC 分 profile | bake/h264 与 alpha/vp9-yuva 各自规定帧率/音轨/响度 | A 承诺 100% H.264 但 alpha 是 VP9 yuva420p webm，自相矛盾 | 两 profile 各有校验规则；alpha 不再误报 | BE+QA |
| 13 | content_contract.py v2 + validator registry | schema_version(MAJOR.MINOR.PATCH) + 兼容矩阵 + 按版本分派 + importer + 双写兼容期 | "4/4 一致"只是同时刻字段一致，非跨版本兼容 | v1 bundle 经 importer 可读；分派正确 | DE |
| 14 | 合同唯一事实源 + manifest.py/dispatch_index.py 派生视图 | 四轨收敛为合同唯一真值，派生视图带同一 bundle_version+哈希可重建 | 至少 4 种载体、字段重叠，事实源分叉 | 删派生视图后可完整重建；字段无双写冲突 | DE+BE |
| 15 | 三类幂等键 + 流程1/4/10 | `H(job_id\|stage\|attempt)`、`H(source\|dedup_id)`、bundle_version+sha256；合同 upsert；**+batch_id 批次键** | 代码 attempts 有字段无重试循环；event_id 服务端生成→端到端重放重复调度 | 重放不产生重复副作用；API 重复扣费=0 | BE+DE |
| 16 | 合同 v2 补 semantic.role/topic + 五索引 by_role/by_intent_role + `_pick_composed()` | role 五值（ack/core/tail/**repeat**/single）；speech/product 必填；importer 物化；显式字段为运行时真值 | 代码实证 role 缺失致"24 条组合 240 表达"塌成单条轮播（功能失效级）；repeat 池漏掉会丢"重复提问换说法" | 一条事件选出 ack+core+tail；240 种表达可复现；单切片缺值物化 single+告警可见 | AE+DE |
| 17 | BundleBuilder.build / BundleImporter.verify + 流程2 | 导入时对实际媒体重算 SHA-256 与合同比对并写入 CHECKSUMS；ai_label 逐条复核 | 代码实证 build 的 path 多为占位、只写 contracts/；verify 从不重算 clips/ | 篡改任一 clip 媒体导入时检出；ai_label 逐条复核 | BE |

**§1.3 规模化与体验级 P2（10 条）**

| 编号 | 落点 | 设计改动 | 细化人 |
|---|---|---|---|
| 18 | bench_gate 容量公式 | 用压测真数反推容量公式，达不到调承诺或切后端 | QA |
| 19 | cost_ledger 成本归属 | 云卡归 B、批量归 A、alpha 存储/CDN 归 A；API 预算上限+熔断 | DE+BE+OPS |
| 20 | 数据模型 room_id 预留 | 状态表主键含 room_id；合规硬状态全局单例；本期不实现 matrix | DE |
| 21 | console 壳 + 两 profile | 一壳两 profile，端口配置化；trigger_workbench 退内核库；/event 只暴露一次 | FE |
| 22 | PolicyConfig + rules.json 覆盖层 | 规则热重载闭环（不重启、不重置状态）；明确 rules.json 为覆盖/优先级例外层 | AE |
| 23 | PolicyConfig 集中参数 + 单一限流服务 | 队列容量20／分钟切换闸门12／单切片 cooldown30 三者分别持久化（评审已裁定非冲突）；参数状态分离 | AE |
| 24 | output_guard + 去标识化 + 实验归因 | 商品数字禁 LLM 生成；弹幕按数据封装非拼接 prompt；去标识化；策略变更走 A/B 归因 | AE |
| 25 | SQLite 时间字段统一 INTEGER 毫秒 | 合同/Job/Event/SessionMemory 统一 INTEGER ms；对外 ISO8601 由 API 层转 | DE |
| 26 | dyhub_adapter 可插拔主备 + 流程9 | 健康探针 + 连续失败切 LiveTap + Cookie 失效告警 + 游客态回应率重归一化 | BE |
| 27 | 组合切片语气连贯 | ack/core/tail 取同一 tone/expression 预设组；跨段兼容矩阵 | AE |

**§3 重复造轮子 10 组**：#1 合成模块→media_compositor 单一实现（BE）；#2 compatibility_check 单一判据（BE）；#3 topic_engine 归共享库 expand()/next_topic()（AE）；#4 三控制台→console 壳（FE）；#5 元数据四轨→合同唯一真值（DE）；#6 归一化两实现→normalize.py 单一入口（BE）；#7 fill_variables 单一实现（BE）；#8 render_backend 归共享内核（BE）；#9 意图路由四套→intent_taxonomy 单一映射源（DE+AE）；#10 去重冷却四处→PolicyConfig+单一限流服务（AE）。

**§4 主理人裁决 7 条**：帧率 25+loudnorm；接管 1s/200ms；队列20 vs12 非冲突；意图真值采纳显式字段；不引入 Celery；否决 ffmpeg concat 省调度器；否决合并 A/B——均已落到上述模块与 §1.3。

### 1.3 主理人裁决记录（成员口径冲突与契约增量）

| 裁决 | 结论 | 理由 |
|---|---|---|
| shared-core 迭代切分 | 数据定义类（unified_spec/contract v2/intent_taxonomy/compliance_lexicon/manifest 派生）迭代1就位；能力实现类（compositor 其余/topic_engine/render_backend/variable_template/normalize）迭代2收敛 | 消除"shared-core 到底迭代1还是2"歧义；P0 只依赖数据定义类 |
| 人工接管表述 | 对外合规 SLA 任意状态 1s 内生效、验收 P99≤1s；内部工程目标 watchdog≤200ms 取严实现 | 统一架构/产品字面差异；两者为子集关系非冲突 |
| 编号主键 | 统一以评审报告 §8 原始编号为主键 + 内容描述校验 | 成员内部排序号与原始编号不同 |
| /api 前缀 | 全站统一 /api；旧 /audit/query 作废为 /api/audit | 前后端对齐 |
| /batch 幂等键 | 定版 `batch_id`（客户端批次级 UUID），出参 job_ids[]；与 H(job_id\|stage\|attempt)、job_id 三键严格区分 | 一次投料产多条，job_id 命名与出参混淆；覆盖主纲 §5 字面 |
| /event 幂等 | source 必传；dedup_id=upstream_event_id or event_id（都传须相等否则 409）；**两者都不传必须 400，服务端绝不 fallback uuid**（红线）；响应 replay 标识，duplicate 保留别名 | 满足"客户端提供幂等键"+"服务端不生成"双方核心约束；前端零改动 |
| /api/audit | console 壳薄 API 直读共享 SQLite audit_event，A/B 不各自聚合；event_type 8 类 | 符合 P-2 单一事实源与"console 只是壳" |
| capability 三组 | takeover.propose 默认授予所有运营角色（合规红线，不因 RBAC 裁剪失效）；playback.control 的 baseline.toggle 生产 LIVE 隐藏；event.inject 仅 B profile | 合规 1s 接管不可被权限阻断 |
| FS 权威源 | active_bundle.json 单一指针是播出选片唯一权威源；DB state='active' 仅查询/审计投影；先 FS 后 DB，DB 失败以 FS 为准后台补偿，绝不因 DB 失败回滚 FS | 防止重演"新索引+旧指针"事故 |
| RTF 口径 | 整体过线硬门槛 ≤1.0；Ming TTS 模块级更严目标 <0.5；两者并存 | 分层"整体+分档"，非冲突 |
| 接管验收打点 | 用 audit_event.latency_ms 的 P99≤1s 验收（request_ts_ms→effective_ts_ms）；watchdog≤200ms 是"发指令到回收执"内部子集 | 把"合规靠约定"闭环为可测量证据 |
| 三量口径（V1.1） | latency_ms=handler 入口→OBS 生效（CP-09 唯一验收口径）；elapsed_ms 同源同值仅面板；e2e_ms 前端观测不参与 SLA | handler 拿不到前端发出时刻，原 elapsed 含网络往返口径不成立 |
| P99 SQL（V1.1） | SQLite 用窗口函数 ROW_NUMBER+COUNT OVER+CEIL；50 样本取最大值=零容忍 | percentile() 非 SQLite 函数会报错 |
| 壳路由（V1.1） | CONSOLE_API_BASE 恒 8765；bundle import/rollback 强制转 B-core 最长前缀优先；壳挂不影响直播告警 | 按 profile 切 base 破坏单一壳语义 |
| 监控独立性（V1.1） | monitor/alerter 独立进程+自监控+切换失败探针；不依赖 B-core/壳 | 告警寄生 B-core 会随 B-core 一起挂 |
| 容量口径（V1.1，待拍板） | T_success≤82s 才承诺 ≥200 条/晚；108s 仅理论上限；FPS≥25 仅实时兜底 | 避免用理论上限承诺与离线卡 FPS 逼上云卡 |

---

## 2. 优化后完整架构

### 2.1 分层架构图

```mermaid
graph TB
    subgraph CORE["shared-core 共享内核（源码级共享，A/B 唯一复用面；不依赖 A/B）"]
        SPEC["unified_spec.py 编码基线25fps+schema_version+两profile"]
        CT["content_contract.py v2 契约schema/兼容矩阵 intent/role/topic显式字段"]
        REG["ref_data_registry.py 7类资产版本化 intent_taxonomy/compliance_lexicon/prompt"]
        COMP["media_compositor.py [合并] offline_compose/live_layout/compatibility_check+SceneRegistry"]
        TOPIC["topic_engine.py expand()离线 + next_topic()在线[状态注入]"]
        RB["render_backend.py [归内核] batch/fallback profile preload/rpc/stream"]
        VT["variable_template.py [合并] fill_variables 单一实现"]
        DI["dispatch_index.py 五索引+版本指针+read-copy-verify+回滚+引用计数"]
        MF["manifest.py [派生视图]"]
        CG["compliance_guard.py output_guard 广告法+数字比对+敏感词"]
        PC["policy_config.py PolicyConfig 参数与状态分离"]
    end

    subgraph A["系统A 离线内容工厂（独立进程，GPU独占）"]
        A1["job_orchestrator 八级Job+幂等+断点续跑+batch_id"]
        A2["batch TTS/渲染 后端路由+超时/重试/熔断"]
        A3["normalize.py [合并] 单一归一化入口"]
        A4["QC 按profile校验+重算媒体sha256"]
        A5["BundleBuilder 不可变版本目录+CHECKSUM"]
        A6["bench_gate/cost_ledger/license_ledger/compliance_check"]
        A7["profile: console-A"]
    end

    subgraph B["系统B 在线播出导演（独立进程，Mac零AI推理）"]
        B1["event_adapter DyHub/LiveTap主备+去重H(source\|dedup_id)"]
        B2["context_policy 消费显式intent/role _pick_composed修复"]
        B3["scheduler 优先级队列+双缓冲+基线循环+末帧兜底"]
        B4["ComplianceGate [新增] 独立于调度器+独占OBS场景/标识源+watchdog"]
        B5["output_guard调用点 [新增] / renderer双缓冲"]
        B6["SessionMemory/cooldown [改造] 状态注入+SQLite落盘"]
        B7["monitor+alerter [新增]"]
        B8["profile: console-B"]
    end

    subgraph INFRA["基础设施层（A/B 共用，当前全缺→新增）"]
        I1["SQLite(WAL) 持久化 20表"]
        I2["配置与密钥 pydantic-settings+KMS"]
        I3["audit_event 25列 append-only"]
        I4["监控告警 Prometheus/Grafana/Alertmanager+webhook"]
        I5["对象存储+CDN"]
    end

    subgraph CONSOLE["console 壳（单一进程，两 profile；端口配置化）"]
        CS["console_shell + /api 前缀 + trigger_workbench退内核库"]
    end

    CORE --> A
    CORE --> B
    A --> INFRA
    B --> INFRA
    CS -.console-A profile.-> A
    CS -.console-B profile.-> B
    A -.不可变版本化资源包+ContentContract v2（唯一耦合点）.-> B
```

**依赖方向铁律**：shared-core 不依赖 A/B；A、B 依赖 shared-core；console 只是壳；禁止循环依赖。

### 2.2 模块清单与职责（含新增/废弃/合并标注）

| 模块 | 归属 | 职责 | 状态 |
|---|---|---|---|
| unified_spec.py | shared-core | 唯一编码基线、schema_version、两 profile 常量、跨 spec 拼接判定 | 新增 |
| content_contract.py v2 | shared-core | 契约 schema/校验/兼容矩阵，显式 intent/role/topic，ref_versions_json | 改造 |
| ref_data_registry.py | shared-core | 7 类资产版本化注册表 + intent_taxonomy/compliance_lexicon/prompt | 新增 |
| media_compositor.py | shared-core | 离线合成/在线图层/兼容检查/SceneRegistry 单一实现 | 合并(scene+alpha) |
| topic_engine.py | shared-core | expand() 离线 + next_topic() 在线（状态注入） | 归内核 |
| render_backend.py | shared-core | batch/fallback profile，preload/rpc/stream | 归内核 |
| variable_template.py | shared-core | fill_variables 单一实现 | 合并 |
| dispatch_index.py | shared-core | 五索引、版本指针、read-copy-verify、回滚、引用计数 | 改造 |
| manifest.py | shared-core | 由合同编译的派生视图（可重建） | 降级 |
| compliance_guard.py | shared-core | output_guard 在线过滤 + 数字比对 + 敏感黑名单 | 新增 |
| policy_config.py | shared-core | PolicyConfig 集中参数，热更新、与运行时状态分离 | 新增 |
| job_orchestrator | 系统A | 八级 Job、幂等键、断点续跑、重试 | 改造 |
| bench_gate / cost_ledger / license_ledger | 系统A | 压测门禁、成本记账、授权台账 | 新增 |
| BundleBuilder | 系统A | 不可变版本化目录打包、CHECKSUM（覆盖媒体） | 改造 |
| event_adapter | 系统B | DyHub/LiveTap 主备、去重、分档、Cookie 失效告警 | 改造 |
| context_policy / scheduler | 系统B | 显式 intent/role 消费、优先级队列、双缓冲 | 改造 |
| ComplianceGate | 系统B | 独立于调度器、独占 OBS 场景/标识源、watchdog、双时间戳打点 | 新增 |
| monitor+alerter | 系统B | 健康/业务/合规探针、分级告警 | 新增 |
| SQLite(WAL) 等五项 | 基础设施 | 持久化/密钥/审计/告警/存储 | 新增 |
| console_shell | console | 单一壳 + console-A/console-B 两 profile | 新增（替三控制台） |

**废弃/合并清单**：`scene_compositor.py`（并入 media_compositor）；`clip_factory.finalize` 独立实现（改调 normalize.py）；`content_console.py`/`broadcast_console.py`/`trigger_workbench.py` 独立服务（退为 profile 或内核库）；8765/8766/8767 三端口（收敛为配置化单端口）；三处 render_backend 自有声明（归 shared-core）。

### 2.3 部署拓扑（prod_hybrid）

- **Mac M3 决策层**：事件接入、策略决策、调度、OBS 控制、console 壳——**零 AI 推理**，纯 CPU，7×24 常驻。
- **Windows + 4060 8G**：夜间批量生产（TTS/渲染/抠像），GPU 独占，批内串行。**直播时是否在线可用**【待确认，见 §13-11】——离线为默认口径，保留可切换实现。
- **云卡 4090（按需启停）**：实时兜底 rpc/stream 渲染，按秒计费，成本归 B，预算上限＋熔断。
- **基础设施**：SQLite 双库（A 生产库 / B 播出库，靠 bundle 单向流转，不共享 DB 文件）；对象存储＋CDN（alpha 体积大 3–8×，成本归 A）。

---

## 3. 关键流程设计（11 条，每条含边界条件与异常场景）

### 流程1：A 八级 Job 全流程

**步骤**：投料生成 batch_id（客户端 UUID）＋job_id → DRAFT→SCRIPTED→TTS_DONE→RENDERED→NORMALIZED→COMPOSED→QC_PASSED→PUBLISHED；每级先写 `job_stage_event`（幂等键 H(job_id|stage|attempt)）再推进；失败 attempts+1，≤2 回该级重跑，超限 FAILED；SCRIPTED→TTS 前插 bench_gate 硬卡点。
**【边界条件】**：8–120 字、3–8 秒切片；20 条/批；单条失败不拖垮批次；每级可独立调用纯函数；跨 spec 不得拼接；attempts≤2。
**【异常场景及处理】**：TTS/渲染失败→幂等重试不重复扣费；QC 命中黑帧/静音→单条 FAILED 非整批回滚；厂商 API 挂→降级本地 4060→放弃并告警；压测不过 gate→halt 投产、告警、切后端；进程重启→从 SQLite stage 断点续跑（input_hash 判定输入是否变化）。

### 流程2：A 资源包构建→校验→灰度→激活→回滚

**步骤**：build（对实际媒体重算 sha256 写 CHECKSUMS、ai_label_required 由 AND(全部合同) 派生逐条复核）→verify（失败整包拒收维持旧包+告警）→build_dispatch_index（五索引，含 by_role/by_intent_role）→灰度（staging 唯一目录，不覆盖在播）→activate（一次 replace ACTIVE 指针）→read-copy-verify（校验哈希后原子替换内存快照）→引用计数延迟删除（7 天）→rollback（ACTIVE 指回 prev_version）。
**【边界条件】**：bundle_version+sha256 幂等；同一时刻一个 ACTIVE（DB ux_bundle_single_active）；**FS 指针唯一权威、DB 仅投影，先 FS 后 DB，DB 失败以 FS 为准后台补偿**；禁止对已存在 staging 直接 rmtree；引用计数>0 不得删。
**【异常场景及处理】**：verify 失败→拒收维持旧包告警；replace 瞬间并发读→read-copy-verify 保证一致；强杀 reader→引用计数卡住靠保留期兜底保文件；灰度命中率异常→不激活回退 staging；激活后坏包→prev_version 一键回退。

### 流程3：A TTS/渲染厂商 API 调用与超时/重试/熔断

**步骤**：从 ref_data_registry 取本批 prompt/音色/形象版本（ref_versions_json 锁定）→submit→poll→to_contract；connect 2s/read 30s【待确认】；指数退避重试≤2（幂等键防重复扣费）；连续失败熔断切本地 4060（BACKEND_CAPS 降级：expression/action→neutral/idle）；成本记账 cost_ledger。
**【边界条件】**：按秒计费设预算上限与熔断；API key 从 KMS 读不入库；4/4 合同结构一致是抽象前提。
**【异常场景及处理】**：超时/限流→重试→熔断→4060→放弃该条并告警（不阻塞批次）；API 改版破坏适配层→监控告警+保留本地退路；key 过期→告警而非静默。

### 流程4：B 事件接入→去重→意图识别→策略决策→切片选择→双缓冲播出

**步骤**：DyHub/LiveTap 事件→归一化 Event（礼物分档统一 gift_tier）→去重 H(source|dedup_id)+8s 用户去重→意图识别（读显式 semantic.intent 为真值，intent_taxonomy 单一映射源，**确定性代码不走 LLM**）→回应率抽样（chat0.22/gift0.85/enter0.12/like0.05/follow0.35，无意义×0.25）+延迟抖动（price0.8±0.3s）→五索引选片→排除 recent_clips/冷却→兼容检查→优先级队列（人工>礼物>话术>冷场）+防刷屏三闸→output_guard 同步过滤→prepare（预载解码停首帧静音）→延迟窗口→switch（淡出/硬切/淡入/show_cart）→ComplianceGate 校验场景与 AI 标识。
**【边界条件】**：每分钟切换≤12；队列上限20；用户8s；首帧<50ms；切换120ms；全链路 CPU 零 AI 推理；alpha 同时预加载≤2 路。
**【异常场景及处理】**：重复 dedup_id→幂等丢弃（响应 replay:true，不重调度）；意图字段缺失→importer 补物化，缺失走不完美兜底；场景不兼容→播 0.6s 过场片；prepare 超时→放弃预载回基线；无合适切片→"嗯？你说的是…"兜底；output_guard 命中→降级切片；黑帧检测命中→告警。

### 流程5：B 组合切片（ack/core/tail/repeat）选择全流程（修复 role 缺失）

**步骤**：importer 物化 semantic.role（ack/core/tail/repeat/single）→五索引 by_role/by_intent_role→`_pick_composed()` 按 role 分池（不再默认 single）→**同一用户 120s 内重复问同一 intent 优先从 (intent,'repeat') 池取**→按 65%/100%/45% 概率加 ack/tail→取同一 tone/expression 预设组→排除最近6条+冷却→输出组合序列。
**【边界条件】**：speech/product 必填 role；同组语气一致；首尾中性姿势≥350ms + 200ms 交叉淡化；ack/core/tail/repeat 四池。
**【异常场景及处理】**：单切片缺 role→物化兜底 single + audit(action=role_missing) + 告警可见（**非静默塌缩、非拒收**，保 1.0 存量兼容）；by_role/by_intent_role 索引整体缺失→包级拒收维持旧包（必须项）；语气不兼容→换同预设组；某 role 池空→跳过该段。

### 流程6：B 人工接管硬状态全流程（含 watchdog 与审计打点）

**步骤**：触发源（console /takeover / HTTP / 敏感话题）→请求进入 ComplianceGate（不经调度器排队，最高优先级抢占、清队列、held=true）→**入口第一行打点 request_ts_ms**→独占 ObsClient 白名单 SetCurrentProgramScene 切真人 Scene→收到回执打点 effective_ts_ms→latency_ms=两者差→审计（actor/actor_source/result/latency_ms）→watchdog≤200ms 未确认→强制硬切+告警（result=error）→AI 标识 z=5 常驻不可隐藏→/hold /resume。
**【边界条件】**：任意状态可进入；对外承诺 1s、验收 P99(latency_ms)≤1s、内部 watchdog≤200ms；AI 标识 z=5 不可隐藏；合规硬状态全局单例不按 room 覆盖；takeover.propose 能力默认授予所有运营角色。
**【异常场景及处理】**：OBS 断连→watchdog 强制硬切+告警；切场景失败→保持当前画面不黑屏+告警；多次触发→request_id 幂等合并（duplicate_suppressed）；AI 标识被尝试隐藏→拒绝+审计（result=block）。

### 流程7：B LLM 话题供给 L1/L2/L3 与 output_guard 拦截

**步骤**：冷场 45s→next_topic()：L1 裸题库（used_count+cooldown 打分）→L2 变量话术→才艺兜底→L3 LLM 实时生成（仅一个职责：冷场/开放问题文本）→弹幕按数据封装（非拼接 prompt）+去标识化→output_guard（广告法词库+商品数字比对+敏感黑名单）→命中降级切片；未命中播出。
**【边界条件】**：L1/L2 重复率目标 2.2%；LLM 仅最后兜底；**商品数字禁 LLM 自由生成**（工具面不提供读价格工具）；上下文预算~2100 token；成本 0.1–0.7 元/天【待实测】。
**【异常场景及处理】**：LLM 超时→重试1次→重置最旧话题冷却（宁重复不冷场）；output_guard 命中→降级切片+审计；弹幕 Prompt 注入→数据封装隔离、命中丢弃数据重生成；去标识化失败→拒送 LLM；成本超预算→熔断回 L1/L2。

### 流程8：B 实时兜底 render_backend 三模式与降级树

**步骤**：命中动态话题→BackendRouter.render()：preload（30ms，预算200ms）→rpc（4.8s，预算6s）→stream（首帧1.15s，预算2s）→云卡 4090（按秒计费）→本地4060【待确认在线】→放弃实时回基线兜底切片→人工接管（归 B 成本）。
**【边界条件】**：首帧<50ms；云卡按时启停；Mac 端零 AI 推理；任何模式"无画面">阈值→立即回基线循环，永不黑屏。
**【异常场景及处理】**：云卡挂→4060→放弃回基线；延迟超预算→降画质或回基线；4060 不可用→直接回基线兜底+告警；渲染返回但超时→丢弃结果不打断当前画面。

### 流程9：B DyHub→LiveTap 主备切换与游客态降级

**步骤**：健康探针监测 DyHub 心跳（WS/SSE/Webhook 三通道）→连续失败 N 次【待确认，建议3】→自动/人工切 LiveTap【待确认】→Cookie 失效告警（非静默游客态）→游客态按可用事件类型重归一化回应率→LiveTap 也失败→人工事件源兜底。
**【边界条件】**：DyHub 首选（MIT、事件已归一化）；LiveTap 备（MIT、更重）；礼物事件需登录态 Cookie；重连退避 2/4/8/16/30s。
**【异常场景及处理】**：DyHub 被风控/页面改版→切 LiveTap+告警；Cookie 失效→告警+游客态重归一化；两源均挂→人工事件源、基线循环持续有画面。

### 流程10（跨系统）：合同 v2 从生产到消费的端到端数据流

**步骤**：A 产合同 v2（schema_version+intent/role/topic+tone/expression/action+ref_versions_json+license+ai_label_required+media.sha256）→打包派生 manifest/dispatch_index（哈希绑定）→落对象存储/CDN（成本归 A）→B importer 校验 CHECKSUMS+重算媒体 hash+逐条 ai_label→v1→v2 importer 字段映射（**遇 ai_label_required=false 必须拒收，不得洗白**）→validator registry 按版本分派→物化显式字段→五索引→单一 ACTIVE 激活。
**【边界条件】**：ContentContract 是唯一耦合点；breaking change 经 importer+双写兼容期；派生视图可 rebuild；合同 upsert 幂等；ref_versions_json 锁定版本以可复现/可归因。
**【异常场景及处理】**：v1 bundle→importer 映射+兼容矩阵判定；校验失败→拒收维持旧包；媒体被替换→重算 hash 检出；字段缺失→拒收告警；跨 spec→禁拼接。

### 流程11（跨系统）：审计与成本记账数据流

**步骤**：A 埋点（导入 bundle、生成合同、抽检、授权登记）+B 埋点（接管、AI 标识变更、每次 play、output_guard 拦截）→写 audit_event（25 列，append-only，actor/actor_source/result/latency_ms/policy_version/trace_id/room_id/before_json/after_json）→cost_ledger（归属标签+预算上限+熔断）→monitor+alerter 聚合告警→转化数据周级回写 A 话题库。
**【边界条件】**：弹幕日志 30 天、切片 hash 永久【待确认范围】；审计不可篡改（append-only 双 TRIGGER）；成本归属 A/B 分明。
**【异常场景及处理】**：审计写入失败→本地缓冲重投（不丢合规证据）；成本超预算→熔断；去标识化失败→拒绝送第三方 LLM；留存到期→按策略归档/删除。

---

## 4. 接口关系与服务契约

### 4.1 接口清单（对外统一 /api 前缀）

统一响应包络：`{code, message, data, trace_id, ts(ISO8601)}`；持久化时间统一 INTEGER 毫秒（API 层转换）。所有接口含可选 `room_id`（服务端归一化为 "default"）。

**错误双判定契约（V1.1 定版）**：前端必须同时判定 HTTP 状态码与业务 `code`——HTTP 200 也可能携带业务失败 code（如降级/拒收），单看状态码会漏判；反之非 2xx 也需解析 body 的 code 决定提示文案。壳转发时保留上游 code 不吞错。

| 接口 | 方法 | 方向 | 入参要点 | 出参要点 | 幂等键 | 错误码 |
|---|---|---|---|---|---|---|
| `/api/batch` | POST | 运营→A | `{template,variables,count,batch_id,room_id?}` | `{batch_id,job_ids[],queued,gate_required}` | batch_id（客户端UUID） | 400/409/422/503 |
| `/api/status?profile=A\|B` | GET | console→A/B | `?stage=&limit=` | 八级分布/队列/命中率/play_seq/ACTIVE bundle/事件源主备/Cookie态/gate_status/cost/blocked（不相关字段 null） | 只读 | 401/403 |
| `/api/bundle` | POST | 运营→A | `{job_ids,bundle_version?,profile}` | `{bundle_version,sha256,clip_count,checksums_sha256,ai_label_required}` | bundle_version+sha256 | 400/409/422 |
| `/api/bundle/import` | POST | console→B | `{bundle_version,sha256,fs_path}` | `{accepted,state}` | bundle_version+sha256 | 409/422/500 |
| `/api/bundle/rollback` | POST | console→B | `{target_version,request_id}` | `{state,restored_version}` | request_id | 404/409 |
| A→B 资源包交付 | 文件/指针 | A→B（唯一耦合） | 不可变目录+合同v2+ACTIVE 指针 | B 心跳热加载结果 | bundle_version+sha256 | 整包拒收维持旧包 |
| DyHub/LiveTap→B | WS | 事件源→adapter | 上游 protobuf/JSON | 归一化 Event | H(source\|dedup_id) | 断连退避/主备切换 |
| `/api/event` | POST | 外部→B | `{kind,source,event_id?,upstream_event_id?,user,text,value,priority,room_id?}`（**source 必传，dedup_id 二者至少其一**） | `{accepted,replay,duplicate,event_id,dedup_key,matched_clip,decision}` | H(source\|dedup_id) | **400（缺源/缺dedup_id）/409（同键内容冲突）/422/429** |
| `/api/takeover` | POST | console→B | `{reason,operator,request_id?,room_id?}` | `{state,elapsed_ms,ai_label_visible,request_id,room_id}` | request_id | 401/403/409/503 |
| `/api/hold\|resume\|baseline/toggle\|skip\|trigger/{clip_id}\|test/preset` | POST | console→B | `{request_id?}` / clip_id / preset | `{state,elapsed_ms,request_id}` | request_id | 401/403/404/409 |
| `/api/preview/{clip_id}` | GET | 观众/console→B | Range header | video/mp4 206；未知 404 | 只读 | 404/416 |
| `/api/audit` | GET | console→Infra | `from/to/event_type/operator/subject_id/limit/cursor` | `{items[AuditRecord],next_cursor,total}`（8类 event_type） | 只读 | 401/403 |
| `/api/alerts` | GET | console→Infra | `since?/limit/cursor(ts,alert_id)` | 按 alert_id 全局聚合带 `repeat_count`，默认全量 | 只读 | 401/403 |
| `/api/debug/ratelimit`\|`/api/debug/active-bundle` | GET | console→壳 | — | 限流状态 / 当前 ACTIVE 版本+投影状态 | 只读 | 401/403/404（LIVE 关闭） |
| `WS /ws` | WS | B→前端 | 订阅 | play/status/alert 推送 | 只读 | — |
| `/api/health\|ready` | GET | 探针→A/B | — | `{status,deps{}}` | 只读 | 200/503 |
| OBS obs-websocket v5 | ws | B→OBS（经 ComplianceGate 白名单） | v5 合法请求名 | v5 response | 场景切换幂等 | 超时熔断 |
| B→LLM | HTTPS | B→LLM | 脱敏 prompt + 去重键 | 文本 | H(prompt\|params) | 熔断降级 |

### 4.2 鉴权与权限点（capability 三组）

- `takeover.propose` → takeover/hold/resume，走 ComplianceGate。**合规红线：console-B 基础能力，默认授予所有运营角色，不得因 RBAC 裁剪导致"任意状态 1 秒可接管"失效。**
- `playback.control` → skip/trigger/{clip_id}/baseline.toggle，走 B-core 调度器；其中 baseline.toggle 生产 LIVE 隐藏，仅 DRY-RUN/测试 profile 开放。
- `event.inject` → /api/event，仅 console-B。
- console 壳鉴权响应下发 `capabilities[]`，前端据此控制 UI 显隐。
- `ai_label_visible` 恒 true；读到 false 即触发 P0 告警 + 后端审计 + webhook。

### 4.3 幂等键总表

| 键 | 落点 | 语义 |
|---|---|---|
| batch_id（客户端 UUID） | content_batch.batch_id 主键 | 批次级投料幂等，命中返回原 job_ids[] |
| H(job_id\|stage\|attempt) | job_stage_event.idem_key | 八级内部每至多生效一次，不重复扣费/写合同 |
| H(source\|dedup_id) | broadcast_event.idem_key | 事件幂等；dedup_id=upstream_event_id or event_id |
| bundle_version+sha256 | bundle_version + event_idem(BND) | 同内容包重复导入直接返回，不重复建索引/激活 |
| request_id | 状态机事件 / takeover | 控制台写操作幂等 |

---

## 5. 数据模型（20 张表）

### 5.1 ContentContract v2 顶层结构

```
ContentContract v2
├─ schema_version  [必填] "2.0.0"（MAJOR.MINOR.PATCH）
├─ contract_id     [必填] "<clip_id>@<schema_version>"
├─ bundle_version  [派生] 打包时注入
├─ spec_profile    [必填] bake/h264 | alpha/vp9-yuva | legacy-v1-30fps（只读/禁新产/禁跨spec拼接）
├─ media           [必填] path/codec/width/height/fps(25)/duration_ms/sha256(必填,导入重算)/gop/audio_hz
├─ semantic        [必填] clip_id/kind/transcript(条件)/scene/in_seam_ms≥350/out_seam_ms≥350
│                          tone/expression/action/response_key(关键词索引)
│                          ★intent(物化,运行时真值)/role(ack|core|tail|repeat|single)/topic(物化)
├─ ref_versions_json [必填] 7类资产版本锁定（scene/action/expression/variable_template/intent_taxonomy/compliance_lexicon/prompt）
├─ license         [必填] license_id/scope/valid_from_ms/valid_to_ms/evidence_sha256/status
├─ compliance      [必填] ai_label_required=true(DB CHECK 强制)/lexicon_version/output_guard_version
├─ produced_by     [必填] enum
├─ produced_at_ms  [必填] INTEGER epoch ms
└─ legacy_v1_json  [可选] 1.0 原文留档
```

**1.0→2.0 兼容矩阵（摘要）**：version→schema_version（可降级）；duration/float→duration_ms（×1000）；media.sha256 空→重算实文件（不符拒收）；无 spec_profile→按 fps 归类；response_key→intent 物化+关键词索引；无 role→命名推断/兜底 single+告警；无 topic→taxonomy.topic_hint；produced_at ISO/float→epoch ms；license 字符串→object；ai_label_required 双写 AND（false 拒收）；无 ref_versions→取 bundle 快照标 ref_inferred；MAJOR>2 无 validator→整包拒收。
**拒收硬条件**：ai_label_required=false｜media.sha256 与实文件不符｜fps<24｜seam<350ms｜speech/product 缺 transcript｜缺 produced_by｜schema_version 无 validator｜license 到期/撤销且 hard_offline。

### 5.2 20 张表清单（V1.1 新增 alert_event）

| # | 表 | 主键/关键约束 | 用途 |
|---|---|---|---|
| 1 | policy_config | (config_key,version,room_id) | 参数层，append 新版本，热更新不重置状态 |
| 2 | session_state | (room_id,session_id,session_key) | 会话运行时状态（last_event_at 落盘） |
| 3 | cooldown_state | (room_id,scope,subject) | 冷却三旋钮（user/clip/topic） |
| 4 | **content_batch** | batch_id PK | 批次级幂等，result_job_ids_json 命中返回 |
| 5 | content_job | job_id PK | 八级 Job，CHECK(attempts≤2)，batch_id 外键 |
| 6 | job_stage_event | idem_key PK + UNIQUE(job_id,stage,attempt,event_type) | 幂等键1；+input_hash/output_ref 支撑续跑判定 |
| 7 | content_contract | contract_id PK + UNIQUE(clip_id,version,bundle) | 合同唯一真值；ai_label_required CHECK=1 |
| 8 | clip_policy | clip_id PK | 逐切片冷却/权重/优先级；override_json 保留 rules 覆盖 |
| 9 | broadcast_event | idem_key PK + UNIQUE(source,upstream_event_id) | 事件幂等键2；user_hash/text_redacted |
| 10 | play_event | play_id PK + UNIQUE(room_id,play_seq) | 播出记录；ai_label_state/takeover 快照 |
| 11 | license_ledger | license_id PK | 授权台账，status 枚举，revoke_policy 默认 hard_offline |
| 12 | qc_review | review_id PK | 自动/5%抽检/合规质检，checks_json |
| 13 | bundle_version | bundle_version PK + UNIQUE(bundle_id,content_sha256) | 幂等键3；state/prev_version/ref_count/retained_until/**projection_dirty** |
| 14 | event_idem | idem_key PK | 三类键统一登记（JOB/EVT/BND 前缀） |
| 15 | clip_hash_archive | (clip_id,media_sha256) PK | 切片 hash 永久归档 |
| 16 | **audit_event** | audit_id PK + event_id UNIQUE | 25 列 append-only 双 TRIGGER；8 类 event_type |
| 17 | cost_ledger | cost_id PK | 归属 A/B、预算上限、熔断标记 |
| 18 | ref_data_registry | (ref_type,ref_version) PK | 7 类资产版本注册表 |
| 19 | intent_taxonomy | (intent,ref_version) PK | 意图→关键词唯一映射源 |
| **20** | **alert_event**（V1.1 新增） | alert_id PK + (ts,alert_id) 复合索引 | 告警事件 append-only；独立进程写；热存 30 天+原始冷存+聚合摘要长期；/api/alerts 按 alert_id 聚合带 repeat_count |

**PRAGMA**：`journal_mode=WAL; foreign_keys=ON; busy_timeout=5000; synchronous=NORMAL; wal_autocheckpoint=1000; temp_store=MEMORY`。

### 5.3 audit_event 25 列（合规验收核心）

关键列（25 列，V1.1 冻结）：`event_id(UNIQUE)`、`event_type` 8 类（bundle_import/takeover/ai_label_change/spot_check/license_change/policy_change/rollback/output_guard_block）、`action`、`actor(NOT NULL 责任人ID)`、`actor_role(NOT NULL)`、`actor_source(NOT NULL)`、`subject_type/subject_id`、`target_clip_id`、`bundle_version`、`result` 5 类(pass/block/restore/degrade/error)、`reason`、`matched_rule`、`request_ts_ms`、`effective_ts_ms`、`latency_ms`、`policy_version`、`trace_id`、`room_id`、`before_json/after_json`、`occurred_at/created_at`。**身份四列 `actor/actor_role/actor_source/occurred_at` 全 NOT NULL**（DDL CHECK 强制，不做 system/unknown 兜底）。索引 `ix_audit_filter(occurred_at,event_type,actor,subject_id)` 支撑 /api/audit 筛选。append-only 双 TRIGGER 禁 UPDATE/DELETE。

**actor_source 六值枚举（V1.1 定版）**：`console` / `http` / `sensitive_topic` / `output_guard` / `watchdog` / `gate`。

**actor_role 合规约束（V1.1 定版）**：合规类事件（takeover/ai_label_change/output_guard_block）的 actor_role **只允许 `operator` 或 `gate`**；**出现 `scheduler` 一律判 FAIL**（调度器无合规写权限）；`auditor` 仅用于 `spot_check`。

**接管事件映射（节选）**：控制台/HTTP 接管→actor=operator_id,actor_role=operator,actor_source=console/http,result=pass,req_ts+eff_ts；敏感话题转接管→actor=output_guard,actor_role=gate,actor_source=sensitive_topic,trace_id 串联；watchdog 超时强制→actor=watchdog,actor_role=gate,actor_source=watchdog,result=error,latency_ms 记实参；AI 标识恢复→actor=gate,actor_role=gate,actor_source=gate,result=restore,before/after 快照；output_guard 命中→event_type=output_guard_block,actor_role=gate,actor_source=output_guard,result=degrade,target_clip_id+matched_rule。

### 5.4 派生视图、幂等与并发一致性

- **派生视图**：manifest/dispatch_index 由 content_contract 经 `build_dispatch_index()` 唯一入口重建，哈希回写 bundle_version；删除后可完整重建；ai_label_required 逐条复核。
- **单一 ACTIVE**：FS `active_bundle.json` 唯一权威（一次 replace，内容 `{version,sha256,activated_at:<epoch_ms>}`）；DB state='active' 部分唯一索引投影；切换先 FS 后 DB；DB 失败置 `projection_dirty` 后台补偿，**绝不回滚 FS**；启动三方对账（FS/DB/dispatch_index 哈希）以 FS 为准。
- **引用计数延迟删除**：retained_until=7 天，ref_count=0 且过期才删；禁止 rmtree 已存在 staging。
- **参数与状态分离**：policy_config append 新版本，热更新绝不 DELETE/UPDATE session_state/cooldown_state/播出状态。
- **A/B 库边界**：A 库（生产侧）含 content_job/batch/contract/qc/license/cost(A)/bundle 生产；B 库（播出侧）含 broadcast_event/play/cooldown/session/clip_policy/policy_config/event_idem/bundle 只读投影/audit 主库/cost(B)/hash_archive。两库不共享 DB 文件，唯一流转 = 合同 v2 + bundle。
- **监控库独立（V1.1）**：`alert_event`（第 20 表）由独立 monitor/alerter 进程写入独立 SQLite，不属于 A/B 任一业务库——确保 B-core 或壳停机时告警链路仍可用；`/api/alerts` 由 console 壳读该库聚合。

### 5.5 容量粗估与吞吐承诺口径（V1.1 补全）

**吞吐容量公式（可承诺口径，替代拍脑袋估算）**：

```
N_max = W × U × S / T_success
其中 W = 6h = 21600s（单晚有效生产窗口）
     U = 0.85（设备/换批利用率）
     S = 0.9  （QC 通过率折损）
     ⇒ N_max = 16524 / T_success
```

| T_success（单条端到端成功耗时） | N_max（条/晚） | 能否承诺 ≥200 条/晚 |
|---|---|---|
| 82s（**可承诺口径**） | ≈201 | 是（临界达标） |
| 70s | ≈236 | 是（有余量） |
| 108s（理论上限） | ≈153 | 否 |

**裁定（§13-20）**：对外只承诺 **T_success≤82s → ≥200 条/晚**；108s 仅为理论上限，不作 SLA。82s 的可执行定义见 CP-07：以压测真数的 P50 为准，且需含厂商 API 排队与 QC 重跑。

**存储容量粗估**：假设 200 条/晚；稳态 2000 条；事件 2 条/秒×8h=5.76 万/天；30 天滚动。broadcast_event 约 172.8 万行/~0.9 GB（最大表）；play_event ~90 MB；job_stage_event ~120 MB/年；其余合计 <100 MB。单库稳态约 1–1.5 GB，SQLite 完全承受，无需分库分表、无需 Celery/Redis。压力点靠 30 天滚动删除+VACUUM 控制。

---

## 6. 合规、策略与降级

### 6.1 ComplianceGate（独立于调度器的执行闸门）

- **权限隔离**：Scheduler 持 RestrictedObsClient（白名单仅切片源操作，不含 SetCurrentProgramScene/AI 标识写）；ComplianceGate 持 FullObsClient（含场景/标识写）。两个 client 实例物理隔离，调度器代码路径不出现场景写。
- **状态机**：任意状态可进入 HUMAN（抢占、清队列、held）；/hold→HOLD、/resume→AI_LIVE；合规硬状态全局单例不按 room 覆盖；takeover.propose 默认授予所有运营角色。
- **watchdog**：默认 180ms、硬上限 200ms，独立定时器/线程；超时强制硬切+告警+审计 result=error。
- **AI 标识**：z=5 常驻 render/visible=true；每次 propose 后+周期 5s check_ai_label()，发现隐藏→自动恢复+拒收本帧+审计 result=restore。
- **双时间戳打点**：request_ts_ms=入口第一行；effective_ts_ms=收到 OBS 回执；latency_ms=差值；CP-09 用 P99(latency_ms)≤1s 验收。
- **接口**：`switch_to_human(reason,actor,request_id,room_id)→TakeoverResult`、`takeover/hold/resume`、`check_ai_label()→AiLabelStatus`、`propose(action)→Decision(accept|reject|defer)`。

### 6.2 output_guard（播出前同步守卫）

- **定位**：决策链末端、播出前同步调用；任何拟播出文本（L3 话题/变量话术/chitchat/冷场抛话）必经；命中即拦，绝不播出未过滤文本。
- **三类规则**：① 广告法词库（与 A 共用 compliance_lexicon 单一词库，按 priority 降序首个命中）；② 商品数字一致性（价格/规格/功效由商品库注入，禁 LLM 生成，抽取文本数值比对，不符即编造）；③ 敏感话题黑名单（政治/医疗功效/投资回报/违法/人身攻击，命中→拦截+触发 ComplianceGate 接管）。
- **误判处理**：品牌名例外经 rules.json 覆盖层声明（带 ref_version）；变量未替换视为数字缺失拦截；只校验系统输出不校验观众弹幕；P99<10ms。
- **接口**：`check(text,product,context)→GuardVerdict{allow,reasons,action(pass|fallback_clip|takeover),audit_event_id}`；allow=false 仍播出视为合规事故，代码层断言+审计阻断。

### 6.3 意图路由与组合切片修复

- **单一真值**：intent/role/topic 显式字段为运行时真值，importer 从 response_key 前缀物化；response_key 退化为关键词索引；intent_taxonomy 单一映射源供 A 生产/_infer_intent/build_dispatch_index 三方共读；rules.json 覆盖层。
- **五索引**：by_keyword/by_intent/by_kind/by_role/by_intent_role，build_dispatch_index 唯一入口；索引整体缺失=包级拒收；单切片缺 role=物化 single+告警可见。
- **role 五值**：ack/core/tail/repeat/single；repeat 支撑 V1 F2"120s 重复提问换说法"分支。
- **语气连贯**：ack/core/tail 取同一 tone/expression 预设组；跨段兼容矩阵；不兼容换组不混搭。

### 6.4 LLM 三层供给

- **职责边界**：LLM 仅承担冷场/开放问题的话题文本生成（L3）；L1 裸题库/L2 变量话术/才艺兜底/意图识别/去标识化/合规判定/回应率全部规则化（确定性代码）。
- **决策链**：L1→L2→才艺→L3 LLM→output_guard→播出；LLM 失败→重置最旧话题 cooldown（宁重复不冷场）。
- **编排**：单 Agent（TopicAgent），状态机式可控编排（非 ReAct 自治）；L3 最多 1 次重试；工具仅 get_product_facts(不含数字)/get_recent_topics/emit_topic（内部再过 output_guard），不提供读价格/下单工具。
- **防注入/隐私**：弹幕按数据字段封装（非拼接 prompt）+`<data>` 标签隔离；送 LLM 前去标识化，失败拒送；上下文预算~2100 token；成本超预算熔断回 L1/L2。

### 6.5 PolicyConfig

- **字段分组**：回应率/延迟/限流（queue_max20,max_switch_per_min12,user_dedup_s8,recent_exclude_n6）/记忆/冷却（默认30s）/合规只读区（ai_label_z5,watchdog_ms≤200,takeover_sla_s1，拒绝热改）。
- **优先级链**：policy_config 基础值 < rules.json override < 合规只读区（DB CHECK 不可覆盖）。
- **热更新**：append 新 version→下次心跳生效，不重启、不重置运行时状态；room_id 预留隔离；合规硬状态全局单例。

### 6.6 失败降级总树

```
A 生产：厂商API →(超时/限流/熔断)→ 本地4060 →(失败)→ 放弃该条+告警
A 打包：verify失败 → 拒收+维持旧包+告警；激活异常 → prev_version 一键回退
B 播出：切片 → 过场片 → 不完美兜底 → 人工接管；全程基线循环兜底、永不黑屏
B 实时兜底：云卡 →(挂/超预算)→ 本地4060[待确认] → 放弃回基线兜底 → 人工接管
B 事件源：DyHub →(连续失败)→ LiveTap →(也挂)→ 人工事件源；Cookie失效→告警+游客态重归一化
B LLM：L1 → L2 → 才艺 → L3 →(失败/超预算)→ 重置最旧话题冷却；output_guard命中→降级切片
```

---

## 7. 前端控制台设计

- **一壳两 profile**：单一前端构建产物 + 运行时 `console.profiles.json`（端口/菜单/主题/baseURL/capabilities 由配置注入，环境变量，不入代码库）；统一 base `CONSOLE_API_BASE`；profile 切换只改菜单/主题/capabilities，不改 baseURL；A/B 区分靠端点归属与 `/api/status?profile=A|B`。
- **console-A 页面**：八级 Job 看板（状态分布/批量投料/失败重试/断点续跑）、合规拦截与抽检、一键打包与 bundle 版本管理（activate/rollback 提议式二次确认）、成本与授权台账。
- **console-B 页面**：播出总览（状态机/链路健康）、双 video 预览监视器（Range 206/AI 标识叠加/末帧兜底）、事件测试台（**全站唯一 /event 入口**，客户端生成 event_id）、实时 play 日志（WS 环形缓冲 500 条）、人工接管与 AI 标识（接管按钮顶栏常驻一级操作、**不置灰不设额外授权门槛**、仅 LIVE 二次确认；AI 标识只读无隐藏开关）、降级树与事件源主备、告警面板。
- **共享页面**：审计中心（8 类事件时间线，cursor 分页）、系统设置（密钥仅显示配置态/到期，无明文）。
- **五态覆盖**：每页均覆盖正常/空/加载/错误/无权限（接管页无权限态为 N/A，默认授予所有运营角色）。
- **幂等键生成**：`crypto.randomUUID()` 在提交意图创建时生成一次，写入组件状态；失败重试复用同一键（batch_id/event_id/request_id），UI 明示。
- **性能/无障碍**：LCP≤2.5s、INP≤200ms、CLS≤0.1、视频切换 0 黑帧；状态"颜色+图标+文字"三重编码；WCAG AA 4.5:1；aria-live 播报接管状态。

---

## 8. 部署运维与可观测

- **环境分层**：DRY-RUN（外部告警关闭、接管标"仅演练"）/ 灰度（小流量影子比对）/ LIVE（全量、分级告警、写操作二次确认）。
- **密钥管理**：本地 .env + pydantic-settings 不入库；生产 KMS/Vault；Cookie/API Key/OBS 密码/LLM key 注入路径明确；轮换+过期告警；接口层只记 key_id（OpenAPI 示例 `<REDACTED>`）；仓库扫描明文命中=0。
- **监控告警（V1.1 定版）**：**monitor/alerter 为独立进程，不依赖 B-core 或 console 壳，B-core/壳挂掉仍能告警**；自监控（探针自身存活上报）；四类探针（健康/业务/合规/**切换失败**）；分级 webhook（企微/钉钉）；**至少一个被否决方案**：不自建 Grafana 大屏深度定制（轻量 webhook 或 healthchecks.io 即可，单人小团队自建平台运维不划算）；告警风暴按 id 聚合带 `repeat_count`、critical 置顶；5 类故障（OBS 断连/DyHub 断流/Cookie 失效/队列积压/切换失败）≤2 分钟触达。`alert_event` append-only 热存 30 天 + 原始冷存 + 聚合摘要长期保存。
- **压测门禁（V1.1 定版）**：两处 TODO 闭环；阈值见 §9.3——显存物理硬顶<8GB/系统级开发目标≤7.5GB、FlashHead 组件级≤7000MB、TTS Q8≤2500MB；RTF 整体红线≤1.0/目标≤0.5；30min 无崩溃；**FPS≥25 仅约束实时兜底场景，离线批量不卡 FPS（§13-19 待拍板）**；**关键：压测矩阵原测 512×512/256×256，UNIFIED_SPEC 产出是 720×1280/25fps（像素 3.5×、alpha 再大 3–8×），512 的 25FPS 不可外推——门禁必须追加 720×1280/25fps + bake/alpha 两 profile 真实规格复测，此为放行唯一依据**；Mac 端 24h 稳定性；吞吐 T_success≤82s 才承诺 ≥200 条/晚；若 FlashHead>7000MB→halt→换云卡/API→重定承诺；未过线 halt。
- **部署端口与壳路由（V1.1 定版）**：`CONSOLE_API_BASE` 恒为 **8765**（单一壳，不随 profile 变）；上游 `BACKEND_A_URL`=8767（A-core）、`BACKEND_B_URL`=8766（B-core）；DyHub 8757、OBS WS 4455。`/api/bundle/import`、`/api/bundle/rollback` 强制转 B-core（最长前缀优先匹配）；壳是运维操作面不是播出数据面，壳挂不影响直播与告警触达。
- **运维 debug 端点（V1.1 定版）**：`/api/debug/ratelimit`（限流状态）、`/api/debug/active-bundle`（当前 ACTIVE 版本与投影状态）；仅 DRY-RUN/灰度开放，LIVE 环境关闭；只读、字段脱敏、纳入审计。用于支撑限流与版本状态的 DB 可举证验收。
- **灰度与回滚**：bundle 灰度→小流量→全量；一键回退 prev_version；保留 7 天；故障演练（断网/OBS 断连/坏包/API 超时/replace 瞬间读/强杀 reader）。
- **日志留存**：audit_event append-only；弹幕 30 天（默认采纳/播放事件+昵称脱敏）；切片 hash 永久；脱敏与归档策略。
- **成本治理**：云卡归 B（request_id 埋点）、批量/alpha 存储 CDN 归 A；预算上限+熔断；告警阈值；月度对账。

---

## 9. 测试验收体系

- **五层金字塔**：单元/集成/端到端/压测/故障注入，各层范围、工具、执行时机（dry-run/压测/灰度/正式）、准入准出。
- **压测门禁 8 用例**：显存/FPS/RTF/30min/24h/吞吐/容量公式/真实规格复测，含 halt 判据。
- **故障注入 11 条**：replace 瞬间并发读、强杀 reader 回滚、媒体篡改检出、OBS 断连、DyHub 断流主备、Cookie 失效游客态、云卡超时降级、LLM 超时与 output_guard、API 重复扣费重放、bundle 拒收维持旧包、参数热更新不重置状态。
- **合规闸门 10 条**：接管 50 次采样 P99≤1s（查 audit_event.latency_ms，比录屏更准）、任意状态可进入、AI 标识 100 次隐藏尝试=0、output_guard ≥50 条样本、敏感命中转接管、审计留痕完整性。
- **功能与契约**：240 表达复现（24 条带 role 切片注入 240+ 事件统计去重序列，阈值≥200）、role/topic 物化率、五索引非空、意图真值与 _infer_intent 一致、v1→v2 importer 兼容（含 ai_label=false 拒收）、跨 spec 拼接拒绝、三类幂等重放 100 次。
- **验收 DB 可举证**：接管时效查 `P99(audit_event.latency_ms)`；完整率分母按 event_type 分组；组合多版本独立部署并存验证。

**9.1 P99 验收 SQL（V1.1 纠错定版，必须照此执行）**

SQLite 无 `percentile()` 函数（那是 PG/Oracle 语法，会报 `no such function: percentile`）。使用窗口函数版本：

```sql
SELECT latency_ms AS p99_ms FROM (
  SELECT latency_ms,
         ROW_NUMBER() OVER (ORDER BY latency_ms) AS rn,
         COUNT(*) OVER () AS n
  FROM audit_event
  WHERE event_type = 'takeover'
    AND room_id = 'default'
    AND latency_ms IS NOT NULL
) WHERE rn = CAST(CEIL(n * 0.99) AS INTEGER);
```

> **零容忍口径**：50 次采样时 `CEIL(50×0.99)=50`，取的是最大值——即"50 次全部 ≤1s"，不是宽松统计 P99。若 50 次中有任意 1 次 >1s，p99_ms 即为该最大值，判 FAIL。

**9.2 审计身份字段断言（V1.1 定版）**

- `actor` / `actor_role` / `actor_source` / `occurred_at` 四列 `NOT NULL`，完整率必须 100%（DDL 已强制，不做 `system/unknown` 兜底）。
- `actor_source` 六值枚举：`console` / `http` / `sensitive_topic` / `output_guard` / `watchdog` / `gate`。
- 合规类事件（`takeover`/`ai_label_change`/`output_guard_block`）的 `actor_role` 只允许 `operator` 或 `gate`；出现 `scheduler` 一律判 FAIL；`auditor` 仅用于 `spot_check`。

**9.3 压测门禁阈值（V1.1 定版）**

| 项 | 阈值 | 适用域 |
|---|---|---|
| 显存物理硬顶 | <8GB | 全部 |
| 系统级开发目标 | ≤7.5GB | 全部 |
| FlashHead 组件级（720 真规） | ≤7000MB | 离线批量 |
| TTS Q8 组件级（720 真规） | ≤2500MB | 离线批量 |
| RTF | 目标≤0.5、红线≤1.0 | 全部 |
| FPS≥25 | **仅实时兜底场景** | 不卡离线批量（§13-19 待拍板） |
| 30min 无崩溃 / Mac 24h 稳定 | 必过 | 全部 |
| 720×1280/25fps + bake/alpha 真规复测 | 放行唯一依据 | 512/256 档位仅脚手架，不外推 |
| T_success | ≤82s 才承诺 ≥200 条/晚 | 108s 仅理论上限 |

**9.4 三量口径（V1.1 定版，避免验收争议）**

| 量 | 定义 | 用途 |
|---|---|---|
| `latency_ms` | handler 入口 → OBS 生效 | **CP-09 唯一验收口径** |
| `elapsed_ms` | 与 latency_ms 同源同值 | 仅面板即时呈现 |
| `e2e_ms` | 含前端网络往返 | 前端体验观测，不参与 SLA |
- **缺陷定级**：P0（合规失效/黑屏/数据丢失，零容忍）/P1（核心功能失效，上线前清零）/P2（体验，灰度期可修）/P3（优化，后续迭代）；各级别修复时限与上线通过标准。

---

## 10. 主要改动及原因（16 项）

| 改动 | 改前 | 改后 | 原因 | 影响面 |
|---|---|---|---|---|
| 1. SQLite(WAL) 持久化 | Job/冷却/SessionMemory 全内存 | 20 表落盘（含 alert_event），重启续跑 | 重启全丢、冷却清零刷屏 | A+B 全链路 |
| 2. 契约 v2 | 无版本，4/4 只是同时刻一致 | schema_version+兼容矩阵+validator+importer | 无法跨版本兼容 | 唯一耦合点 |
| 3. 补 role/topic + 五索引 | role 缺失，组合塌成单条 | 五值物化+by_role/by_intent_role+_pick_composed 修复 | 功能完全失效级 | B 组合、A 生产 |
| 4. 意图真值收敛 | rules/词表/response_key/显式字段四套 | intent 显式真值+intent_taxonomy 单一源 | 口径分叉（"贵"归属不一） | A/B 意图路由 |
| 5. 资源包原子化 | 两次 replace+直接 rmtree | 不可变目录+单一 ACTIVE+read-copy-verify+FS 权威+一键回退 | 非原子读错切片、删在播文件 | A 打包、B 热加载 |
| 6. CHECKSUMS 覆盖媒体 | 只校验 contracts/manifest | 重算实际媒体 sha256+ai_label 逐条 | 媒体被替换无法发现 | A 打包、B 导入 |
| 7. ComplianceGate 独立 | switch_to_human 在调度器内 | 独立 Middleware 独占 OBS 写+watchdog+双时间戳 | 合规靠约定非闸门 | B 合规、OBS |
| 8. output_guard 在线 | 在线 LLM 零过滤 | 同步三类规则+数字比对 | 虚假宣传/幻觉风险 | B LLM |
| 9. 幂等键体系 | 无幂等、attempts 未递增 | batch_id+三类键+event 幂等红线 | 重复扣费/写合同/调度 | A/B 所有重试入口 |
| 10. monitor+alerter | 只有 /ws 日志 | 独立进程+四类探针（含切换失败）+分级告警+自监控 | 7×24 事故无人知；告警寄生 B-core 随之挂 | B 运维 |
| 11. 压测门禁 | 两处 TODO、无压测阶段 | 四项硬 gate+真实规格复测 | 吞吐承诺无真数 | A 投产、QA |
| 12. 编码基线统一 | 25/30fps 冲突、loudnorm 消失、两实现 | 25fps+loudnorm+两 profile+单一 normalize | 参数三处不一致、自相矛盾 | A 生产、QC |
| 13. 合成模块合并 | scene+alpha 双实现 | media_compositor 单一+SceneRegistry 单一 | 命名分叉、判据不一 | A/B 合成 |
| 14. 三控制台合一 | 8765/8766/8767 三服务 | 一壳两 profile，/api 前缀 | 端口混乱、/event 重复暴露 | 前端、部署 |
| 15. PolicyConfig 集中 | 参数散落四处、热更新重置状态 | 单一来源+参数/状态分离 | 调参清空防刷屏计数 | B 策略 |
| 16. 降级树+事件源主备 | 云卡挂无下一级、DyHub 无主备 | 多级降级+主备+人工事件源 | 单点故障即事故 | A/B 可用性 |

---

# 第二部分：详细开发计划

## 11. 范围与优先级（12 能力包）

> RICE 分为同层相对排序参考；**关键路径依赖优先于分数**（CP-01 分数非最高但必须最先）。人天为区间，假设单人/小团队 + Mac + 一台 4060。

| 能力包 | 覆盖评审编号 | MoSCoW/P级 | 成本(人天) | 上线门禁 | 排序理由 |
|---|---|---|---|---|---|
| CP-01 契约v2与编码基线 | 11,12,13,14,25;§3-5,6 | Must/P0 | 8–13 | 是 | 全部包的前置地基，定版晚一天全链路返工 |
| CP-02 组合表达与意图物化 | 16,27,23;§3-9 | Must/P0 | 5–8 | 是 | 功能失效级，核心卖点塌成单条轮播 |
| CP-03 合规闸门与输出守卫 | 7,8,24 | Must/P0 | 8–12 | 是 | 合规红线，上线阻断项 |
| CP-04 持久化与幂等 | 3,15 | Must/P0 | 8–12 | 是 | 冷却不落盘→重启刷屏→违规 |
| CP-05 原子热加载与媒体校验 | 4,17 | Must/P0 | 7–11 | 是 | 两次 replace 冲击 1s 接管与维持旧包 |
| CP-06 可观测与告警 | 1,26 | Must/P0 | 4–7 | 是 | 成本最低收益最高，7×24 前提 |
| CP-07 压测门禁与容量基线 | 2,18 | Must/P0 | 6–10 | 是 | 批量投产硬 gate，不过线换方案 |
| CP-08 降级树与事件源主备 | 10,26 | Must/P0 | 6–9 | 是 | 单点故障不黑屏 |
| CP-09 授权台账与审计追溯 | 6,9,24 | Must/P0 | 5–8 | 是 | 25 万引赔判例，审计是上线前提 |
| CP-11 密钥子项 | 5 | Must/P0 | 2–3 | 是 | 礼物链路依赖登录态 Cookie |
| CP-12 兼容过渡子项 | §8-1,4,5 | Must/P0 | 3–5 | 是 | breaking change 必然后果，随 CP-01 |
| CP-10 共享内核收敛与控制台 | 21,22;§3-1,2,3,4,7,8 | Should/P1 | 10–16 | 否 | 不改持续返工，非首上线必须；依赖子项提前 |
| CP-11 参数集中与成本 | 19,23 | Should/P1 | 3–5 | 否 | 规模化效率，灰度后可调 |
| CP-12 全量迁移收尾 | 13 | Should/P1 | 2–4 | 否 | 取决于是否转码【待确认】 |
| 策略A/B实验、规则热重载闭环 | — | Could/P2 | 4–8 | 否 | 迭代3观察 |
| 多房间/多平台/LLM实时画面 | — | Won't/本期 | — | 否 | 仅预留 room_id，不做实体 |

**工作量合计**：P0 约 60–95 人天；P1/P2 约 19–32 人天；总计约 80–127 人天。

## 12. 阶段划分与里程碑（关键路径加粗）

| 阶段 | 任务 | 依赖 | 关键路径 | 完成标准 |
|---|---|---|---|---|
| **S0 决策门** | 用户拍板 §13 待确认项（尤其 25fps/breaking/multiroom/硬下线） | — | **是** | 决策记录冻结 |
| **S1 契约地基** | CP-01：UNIFIED_SPEC v2、契约 v2 schema+兼容矩阵+validator、20 表 DDL（含 alert_event）、intent_taxonomy、ref_data_registry | S0 | **是** | 契约 v1→v2 importer 跑通，字段完整率 100% |
| S2 持久化与幂等 | CP-04：SQLite 落盘、三类幂等键、batch_id、断点续跑、参数状态分离 | S1 | **是** | 强杀重启 Job 不丢、冷却不清零 |
| **S3 合规闸门** | CP-03：ComplianceGate 双 client+watchdog+双时间戳、output_guard 三类规则、词库共用 | S1 | **是** | 100 次隐藏=0；P99(latency_ms)≤1s 可测 |
| S4 组合功能修复 | CP-02：role 五值物化、五索引、_pick_composed 修复、语气连贯 | S1 | 否 | 240 表达复现≥200 种 |
| **S5 原子热加载** | CP-05：不可变版本目录、单一 ACTIVE、read-copy-verify、引用计数、一键回退、媒体校验 | S1,S2 | **是** | replace 瞬间读一致=0 错配；媒体篡改检出 |
| S6 压测门禁 | CP-07：两 TODO 闭环、四项 gate、**720×1280/25fps + bake/alpha 真规复测（放行唯一依据）**、Mac 24h、容量公式（T_success≤82s） | S1 | 否 | 四项真数过线；未过 halt→换云卡/API→重定承诺 |
| S7 监控告警 | CP-06：**独立 monitor/alerter 进程**+四类探针（含切换失败）+自监控+分级 webhook+降噪+5 类故障注入+debug 端点 | S3,S5 | 否 | ≤2 分钟触达；B-core/壳停机仍能告警 |
| S8 降级与主备 | CP-08：A/B 降级树、DyHub→LiveTap→人工事件源、游客态 | S5,S7 | 否 | 每级故障注入不黑屏 |
| S9 授权与审计 | CP-09：license_ledger 到期联动、audit_event 25 列、append-only、/api/audit | S1,S2 | 否 | 到期违规播出=0；审计字段完整率 100% |
| S10 密钥与成本 | CP-11 密钥子项：.env/KMS、注入路径、不入库校验；CP-12 兼容子项 | S1 | 否 | 仓库明文=0；密钥轮换告警 |
| **S11 灰度上线** | console 壳两 profile + /api 前缀、灰度小流量、一键回退演练、上线 gate | S3,S5,S6,S7 | **是** | 9 条 Go 条件满足，72h 灰度无 P0 |
| S12 共享内核收敛 | CP-10：能力实现类 5 组抽共享内核、控制台完善（依赖子项已在 S1/S4） | S11 | 否 | 各模块唯一实现且 A/B 共引 |
| S13 参数成本收尾 | CP-11 参数集中+成本归属、CP-12 全量迁移收尾 | S11 | 否 | 成本账归属准确 |
| S14 迭代3 | 策略 A/B 实验、规则热重载闭环、体验优化 | S13 | 否 | 实验归因可回放 |

**关键路径**：S0 → S1（契约地基）→ S2/S3 → S5（原子热加载）→ S6（压测门禁）+ S7（告警） → S11（灰度上线） → LIVE。

**依赖说明（为什么这样切）**：
- 压测门禁结果必须先于批量投产（不过线可能换后端，反向改变 spec 与成本模型）；
- 契约 v2 是所有包的前置（派生视图/幂等键/兼容矩阵都依赖它）；
- 合规闸门+状态落盘必须先于灰度（未生效就灰度=带红线风险上线）；
- 原子热加载必须先于灰度上新包（否则拿错切片，破坏"维持旧包"承诺）；
- 告警+降级树必须先于正式 7×24（无监控事故无人知，无降级单点即黑屏）。

## 13. 任务清单（WBS， Sprint 粒度）

> 每阶段拆为可独立验收的任务；任务编号 Sx.y。人力假设：1 主程 + 0.5 前端 + 0.5 运维兼职（单人/小团队）。

| 编号 | 任务 | 阶段 | 优先级 | 交付物 | 工作量(人天) | 依赖 |
|---|---|---|---|---|---|---|
| S0.1 | 待确认项决策会 + 基线冻结 | S0 | P0 | 决策记录 | 0.5 | — |
| S1.1 | UNIFIED_SPEC v2 常量 + 两 profile + normalize.py 单一入口 | S1 | P0 | unified_spec.py, normalize.py | 2 | S0 |
| S1.2 | ContentContract v2 schema + 兼容矩阵 + validator registry | S1 | P0 | contract_v2 schema | 3 | S0 |
| S1.3 | 20 表 SQLite DDL + PRAGMA + 索引（含 alert_event） | S1 | P0 | schema.sql | 3 | S0 |
| S1.4 | intent_taxonomy + ref_data_registry + 7 类资产版本 | S1 | P0 | 映射表+注册表 | 2 | S0 |
| S2.1 | job_orchestrator 八级 + batch_id + 断点续跑 | S2 | P0 | 编排器 | 4 | S1.2,S1.3 |
| S2.2 | 三类幂等键 + event_idem 统一登记 | S2 | P0 | 幂等服务 | 3 | S1.3 |
| S2.3 | 参数状态分离 + policy_config 热更新 | S2 | P0 | 配置服务 | 2 | S1.3 |
| S3.1 | ComplianceGate 双 client + watchdog + 状态机 | S3 | P0 | 闸门中间件 | 4 | S1.2 |
| S3.2 | 双时间戳打点 + audit_event 写入 | S3 | P0 | 打点实现 | 2 | S1.3,S3.1 |
| S3.3 | output_guard 三类规则 + 词库共用 + 数字比对 | S3 | P0 | 守卫模块 | 4 | S1.4 |
| S4.1 | role/topic 物化 + 五索引 + _pick_composed 修复 | S4 | P0 | 组合选片 | 4 | S1.2,S1.4 |
| S4.2 | 语气连贯预设组 + 缺值边界告警 | S4 | P0 | 兼容矩阵 | 1 | S4.1 |
| S5.1 | BundleBuilder 不可变目录 + CHECKSUMS 覆盖媒体 | S5 | P0 | 打包器 | 3 | S1.2 |
| S5.2 | BundleImporter verify + 单一 ACTIVE + read-copy-verify | S5 | P0 | 导入器 | 4 | S2.2,S5.1 |
| S5.3 | 引用计数延迟删除 + prev_version 一键回退 + FS 权威对账 | S5 | P0 | 回退机制 | 3 | S5.2 |
| S6.1 | 补两处压测 TODO + 四项 gate 脚本 | S6 | P0 | 压测脚本 | 3 | S1.1 |
| S6.2 | **720×1280/25fps + bake/alpha 真实规格复测** | S6 | P0 | 真数报告 | 2 | S6.1 |
| S6.3 | Mac 24h 稳定性 + 容量公式(T_success≤82s) + 吞吐验证 | S6 | P0 | 稳定性报告 | 2 | S6.1 |
| S7.1 | 独立 monitor/alerter 进程 + 四类探针(含切换失败) + 自监控 + 分级 webhook + 降噪 + debug 端点 | S7 | P0 | 监控告警 | 4 | S3.2,S5.2 |
| S7.2 | 5 类故障注入验证 ≤2 分钟触达 | S7 | P0 | 注入测试 | 2 | S7.1 |
| S8.1 | A/B 降级树 + render_backend 三模式熔断 | S8 | P0 | 降级链 | 4 | S5.2,S6 |
| S8.2 | DyHub→LiveTap→人工事件源 + Cookie 失效告警 + 游客态 | S8 | P0 | 主备适配 | 3 | S7.1 |
| S9.1 | license_ledger 到期扫描 + hard_offline 联动 | S9 | P0 | 授权台账 | 3 | S1.3 |
| S9.2 | audit_event 25 列 append-only + /api/audit | S9 | P0 | 审计查询 | 3 | S2.2,S3.2 |
| S10.1 | 密钥 .env/KMS 注入 + 不入库校验 + 轮换告警 | S10 | P0 | 密钥管理 | 3 | S1.3 |
| S10.2 | v1→v2 importer 双写兼容 + 存量 legacy 过渡 | S10 | P0 | 迁移器 | 3 | S1.2 |
| S11.1 | console 壳两 profile + /api 前缀 + 14 页面 | S11 | P0 | 控制台 | 6 | S3,S5 |
| S11.2 | 灰度小流量 + 一键回退演练 + 上线 gate 检查 | S11 | P0 | 灰度报告 | 3 | S7,S8,S9,S6 |
| S12.1 | 能力实现类 5 组抽共享内核 | S12 | P1 | 共享库 | 8 | S11 |
| S12.2 | 规则热重载闭环（rules.json 覆盖层） | S12 | P1 | 热重载 | 2 | S2.3 |
| S13.1 | PolicyConfig 参数集中 + 成本归属 cost_ledger | S13 | P1 | 配置+成本账 | 4 | S11 |
| S13.2 | 存量全量迁移收尾【待确认是否转码】 | S13 | P1 | 迁移报告 | 2 | S10.2 |
| S14.1 | 策略 A/B 实验归因 + LLM 可观测 | S14 | P2 | 实验框架 | 5 | S13 |

**任务合计**：P0 任务约 60–95 人天；P1/P2 约 19–32 人天。

## 14. 交付物清单

| 阶段 | 交付物 | 验收标准 |
|---|---|---|
| S0 | 决策记录 | §13 全部拍板并冻结 |
| S1 | unified_spec.py、contract_v2 schema、schema.sql（20表）、intent_taxonomy.json、ref_data_registry | importer 跑通、字段完整率 100% |
| S2 | job_orchestrator、幂等服务、配置服务 | 强杀重启不丢 Job、冷却不清零 |
| S3 | ComplianceGate、output_guard、双时间戳打点 | 100 次隐藏=0、P99≤1s 可测、未过滤文本零播出 |
| S4 | 组合选片模块、五索引 | 240 表达≥200 种、语气一致 |
| S5 | BundleBuilder/Importer、回退机制 | 读一致、篡改检出、一键回退可用 |
| S6 | 压测脚本与真数报告 | 四项过线、真实规格复测、24h 稳定 |
| S7 | 监控告警 + 注入测试报告 | ≤2 分钟触达、分级正确、B-core/壳停机仍告警 |
| S8 | 降级链、主备适配 | 每级故障不黑屏 |
| S9 | 授权台账、审计查询 | 到期违规=0、审计字段完整率 100% |
| S10 | 密钥管理、迁移器 | 明文=0、v1 兼容 |
| S11 | console 壳、灰度报告 | 9 条 Go 条件、72h 无 P0 |
| S12-S14 | 共享库、配置成本账、实验框架 | 模块唯一实现、成本归属准确 |

## 15. 风险清单与应对

| 风险 | 概率 | 影响 | 应对 |
|---|---|---|---|
| 编码基线 30→25 若非有意，迁移误伤存量 | 中 | 高 | §13-1 拍板后定版；legacy 双轨、禁跨 spec 拼接 |
| 契约 breaking change 遭旧 bundle 抵制 | 中 | 高 | validator registry 按版本分派+双写兼容期+importer；遇 ai_label=false 拒收不洗白 |
| **压测规格错配（512 真数外推 720 失败）** | 中高 | 高 | 门禁强制追加 720×1280/25fps+bake/alpha 真实规格复测 |
| 压测不过线（4060 8G 物理限制） | 中 | 高 | S6 硬 gate，"不过线换方案"；API/云卡退路 |
| 云卡/渲染 API 改版破坏适配层 | 中 | 中 | 保留本地 4060 退路；合同 4/4 抽象隔离；监控 API 变更 |
| DyHub 被风控/抖音页面改版 | 中 | 高 | LiveTap 主备+人工事件源兜底+Cookie 失效告警 |
| LLM 幻觉编造价格/功效触发虚假宣传 | 中 | 高 | output_guard 数字比对+商品字段禁自由生成+敏感黑名单 |
| 组合功能仍塌缩（role 物化失败） | 中 | 高 | 单切片缺值物化 single+告警可见，监控捕获"全 single"信号；索引缺失整包拒收 |
| 授权到期/撤销未联动导致违规播出 | 低中 | 高 | license_ledger+到期扫描事务内置 retired+hard_offline+重生成 bundle |
| 评论/弹幕含个人信息送第三方 LLM | 中 | 中 | 去标识化+脱敏策略+留存期限明确，失败拒送 |
| 多人协作 bundle 热加载并发不一致 | 低中 | 中 | 故障注入（replace 瞬间读、强杀 reader 回滚）；FS 权威+DB 只追不写 |
| 接管时效无法举证 | 低中 | 高 | audit_event request_ts/effective_ts 双打点，P99(latency_ms) 验收 |

## 16. 被否决方案与理由（决策与权衡）

| 被否决方案 | 理由 |
|---|---|
| A/B 合并为单体进程 | 失败模式、算力模型、运行节奏三者都不同（V3/V4 已确立解耦）；改用源码级共享内核+两进程独立部署 |
| A 引入 Celery+Redis 做 Job 编排 | 单人/小团队+Mac+一台 4060，200 条/晚、批内串行，broker 增运维面收益不足；改用 SQLite(WAL)+进程内队列 |
| B 用 ffmpeg concat 预拼省调度器 | 丢掉"按弹幕/礼物跳转"核心价值（V4 已明确触发 vs 平滑二选一）；仅纯轮播（礼物跳舞）作特例 |
| 25fps 直接改回 30fps 兼容存量 | 25fps 已写入代码三处且 GOP50 是切换基础；以 25fps 定版+补 loudnorm，存量标 legacy 过渡 |
| 沿用 Wav2Lip/DouyinLiveWebFetcher/openblive/赛博小雅代码 | 权重禁商用/作者禁商用/B站专用/AGPL 传染 |
| 自建 Grafana 大屏深度定制 | 单人小团队运维不划算；轻量 webhook/healthchecks.io 即可达 7×24 告警目标 |
| DB 投影先于 FS 或 DB 失败回滚 FS | 会重演"新索引+旧指针"事故；FS 唯一权威、DB 只追不写、失败置 projection_dirty 后台补偿 |
| 离线批量也卡 FPS≥25（V1.1 否决） | 4060 上 720 真规大概率 No-Go，被迫上云卡（约 15 元/月→约 390 元/月）；离线改由 T_success≤82s+显存门禁覆盖 |
| 用 108s 理论上限承诺 ≥200 条/晚（V1.1 否决） | 晚高峰批次超时、SLA 失真；只承诺 82s 口径 |
| P99 用 `percentile()`（V1.1 否决） | SQLite 无此函数会报错；改窗口函数 ROW_NUMBER+COUNT OVER+CEIL |
| 告警寄生在 B-core / console 壳（V1.1 否决） | B-core 或壳挂则告警同挂，违背 7×24；改独立进程+自监控 |
| 合规事件中 actor_role 记 `scheduler`（V1.1 否决） | 调度器无合规写权限，记 scheduler 说明闸门失效，验收判 FAIL |

## 17. 待确认事项（需用户拍板，按影响排序）

> 编号沿用评审报告 §8 原始编号。全部按 §0.3 默认基线推进，审核时可改。

| 编号 | 问题 | 默认基线 | 若改选的返工影响 |
|---|---|---|---|
| 1 | 30→25fps 是否有意、loudnorm 是否有意舍弃 | 25fps+补回 loudnorm | 改回则 unified_spec/QC/normalize 全量回调+存量迁移 |
| 2 | 本期是否做多直播间 matrix | 不做，仅预留 room_id | 做则全链路按 room 隔离、bundle 读写锁、复杂度陡增 |
| 3 | 内存态崩溃后是否需恢复 | 冷却与 last_event_at 落盘、user_asks 可内存 | 全落盘则 SessionMemory 结构 SQLite 化；全不落盘则刷屏合规风险回归 |
| 4 | 接受契约 breaking change 1.0→2.0 | 接受+双写兼容 | 不接受则 role/topic 走可选字段、组合功能修复受限 |
| 5 | 30fps 存量双 spec 并存还是全量转码 | 双 spec+legacy，禁跨 spec 拼接 | 全量转码需一次性成本+QC 重跑 |
| 6 | 云卡兜底成本归 A 还是 B | 归 B；alpha 存储/CDN 归 A | 影响 cost_ledger 标签与预算熔断归属 |
| 7 | alpha_compositor vs scene_compositor 等是共享库还是两份拷贝 | 需查代码仓（已按合并设计） | 影响 CP-10 工作量 |
| 8 | 8765/8766/8767 三套服务是否同时在线 | 收敛为单一 console 壳+/api 前缀 | 若同时在线需额外端口隔离与 /event 防护 |
| 9 | rules.json 去留、热重载是否闭环 | 保留为覆盖层+热重载闭环 | 废弃则优先级例外需另找表达方式 |
| 10 | LiveTap 是否真部署、主备自动/人工切换 | 预留主备接口，切换方式待定（建议自动+告警） | 不部署则降级树少一级，需人工事件源兜底 |
| 11 | prod_hybrid 下本地 4060 直播时是否在线可用 | 默认离线，保留可切换实现 | 若在线则降级树含 4060；否则跳过直接回基线 |
| 12 | switch_to_human 是否真独立于调度器 | 按"未独立"设计（新增 ComplianceGate） | 若已独立则改造范围缩小 |
| 13 | AAC 128k 是否维持、loudnorm 是否 two-pass | 维持 AAC 48kHz、loudnorm 单 pass | 影响 normalize 常量与 QC 判据、体积/成本 |
| 14 | 授权书是否入库扫描件/哈希、谁可撤销、撤销后硬下线还是告警 | 入库哈希+证据，撤销 hard_offline | 若仅告警则合规责任落人工、审计要求提高 |
| 15 | 弹幕日志 30 天全量还是仅采纳、昵称是否脱敏 | 采纳/播放事件+昵称脱敏 | 全量+不脱敏则存储成本与隐私风险上升 |
| 16 | LLM 实际调用量与 0.1–0.7 元/天估算是否成立 | L3 仅兜底+预算熔断 | chitchat 远超则需上调预算/限 L3 |
| 17 | bundle 保留 3–7 天具体值 | 7 天 | 影响存储成本与回滚窗口 |
| 18 | 组合表达验收是否要求满 240 种 | 阈值≥200（采样与冷却折损） | 满 240 则需放宽冷却/采样约束 |
| **19** | **FPS≥25 适用范围**（本轮新增，QA+DevOps 一致建议 A） | **仅实时兜底场景卡 FPS；离线批量不卡，用 T_success≤82s+显存门禁** | 若离线也卡 FPS，4060 上 720 真规大概率 No-Go，被迫上云卡（约 15 元/月→约 390 元/月） |
| **20** | **容量承诺口径 82s vs 108s**（本轮新增） | **82s 为可承诺 ≥200 条/晚；108s 仅理论上限** | 用 108s 承诺将在晚高峰批次超时，SLA 失真 |
| **21** | **720 真规组件级显存阈值**（本轮新增） | **FlashHead≤7000MB、TTS Q8≤2500MB；系统级≤7.5GB、物理硬顶<8GB** | 沿用 512 档位外推会在 720 真规爆显存 |
| **22** | **720 真规 FlashHead>7000MB 处置**（本轮新增） | **halt→换云卡/API→重定 ≥200 承诺** | 不设 halt 则带病上线，违背 §18 gate |
| — | actor_source 枚举补 watchdog/gate 两值 | 已定版补入六值（console/http/sensitive_topic/output_guard/watchdog/gate），不再是待确认 | 不补则 watchdog/gate 自动触发面无法举证 |
| — | 厂商 API connect 2s/read 30s 超时 | 按此基线 | 影响超时预算与熔断阈值 |
| — | 压测四项阈值（显存/FPS/RTF/30min）最终值 | 整体≤1.0、分档<0.5，只可收紧不可放宽 | 放宽则承诺失真 |

## 18. 上线检查单与 Go/No-Go 标准

**9 条 Go 条件（全部满足方可上线，V1.1 终版口径）**：
1. 契约 v2 定版，v1→v2 importer 字段完整率 100%，validator 分派正确；
2. 组合表达实测 ≥200 种不同序列，role/topic 物化必填率 100%；
3. 压测四项过线有真数（**720×1280/25fps + bake/alpha 真规复测为放行唯一依据，512/256 档位不外推**；FlashHead≤7000MB、TTS Q8≤2500MB；FPS≥25 仅实时兜底），T_success≤82s 实测支撑 ≥200 条/晚；未过则 halt→换云卡/API→重定承诺；
4. 5 类故障注入（OBS 断连/DyHub 断流/Cookie 失效/队列积压/切换失败）≤2 分钟触达告警，DRY-RUN/LIVE 分级正确，**monitor/alerter 独立进程在 B-core 停机时仍能告警**；
5. 人工接管按 §9.1 SQL 查 `P99(latency_ms)≤1s`（50 样本零容忍），内部 watchdog≤200ms、AI 标识隐藏成功=0；
6. 审计字段完整率 100%（**身份四列 actor/actor_role/actor_source/occurred_at 全 NOT NULL**；合规事件 actor_role∈{operator,gate}、scheduler=0），授权到期违规播出=0；
7. bundle 热加载读不一致组合=0，一键回退可用，FS 权威 DB 投影补偿经故障注入验证；
8. 密钥零入库，output_guard 未过滤文本零播出，错误双判定（HTTP+业务 code）前端已实现；
9. 72h 灰度无 P0 事故，任意时刻可一键回退。

**上线 gate 流程**：DRY-RUN（全功能演练+告警静默）→ 压测 gate（四项+真实规格）→ 灰度（小流量影子比对+72h 观察）→ LIVE（全量+分级告警+二次确认）。任一 gate 未过 → halt 并回退，不得带病上线。

---

## 19. 结语与下一步

这套系统的**业务设计值得肯定**：双系统解耦、唯一耦合点、预加载双缓冲、真实感策略、现成轮子选型都做对了方向。本优化设计逐条落实了 44 条评审意见，把"想得够但工程化没跟上"的原型，补齐为"可灰度、可回滚、可审计、可 7×24 稳定运行"的上线级方案。所需新增大多是现成轮子（SQLite、webhook 告警、pydantic-settings/KMS），五个关键点（契约 v2、SQLite 库、合规闸门、监控告警、压测门禁）做完即可跨过上线门槛。

**当前状态：设计与计划已冻结至 V1.1（Final Design Freeze），未编写任何代码、未执行任何开发。**

**下一步（需用户确认）**：
1. 审核本设计与开发计划，尤其 §0.5 的 4 项待拍板裁决（FPS 适用范围／82s 口径／720 真规显存阈值／超标处置）与 §13 的 22 项待确认决策点；拍板后冻结基线；
2. 明确要求的开发启动方式：按阶段全量开发，或从某个阶段（如 S1 契约地基）开始试点；
3. 审核通过后，团队按 §12 阶段划分与 §13 WBS 进入开发，每阶段以"可 dry-run 验证"为完成标准。

> 再次声明：本轮仅完成设计与开发计划的汇编与冻结，**未开始编码、未执行任何开发任务**。进入开发阶段以用户明确审核通过本计划为前提。
