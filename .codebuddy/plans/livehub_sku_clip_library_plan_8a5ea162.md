---
name: livehub_sku_clip_library_plan
overview: 基于用户提供的 X 帖子方法，为 liveHub 规划 SKU 级切片检索、触发短语标注、可变信息隔离与未命中回流改造，并覆盖 Web 交互与验收；本轮仅生成计划，待确认后再执行。
todos:
  - id: align-scope
    content: 用 [skill:编程专家Pro.Skill] 对齐规格与验收口径
    status: completed
  - id: verify-callers
    content: 用 [subagent:code-explorer] 复核调用方与测试点
    status: completed
    dependencies:
      - align-scope
  - id: backend-contract
    content: 扩展契约、索引与生成元数据链路
    status: completed
    dependencies:
      - verify-callers
  - id: backend-runtime
    content: 实现事件过滤、未命中审计与动态图层
    status: completed
    dependencies:
      - backend-contract
  - id: console-metrics
    content: 扩展 preview 并新增只读命中指标
    status: completed
    dependencies:
      - backend-runtime
  - id: web-changes
    content: 完成 A/B/审计页与全局状态交互
    status: completed
    dependencies:
      - console-metrics
  - id: tests-validation
    content: 补测试并执行构建、pytest、ruff、guard
    status: completed
    dependencies:
      - web-changes
---

## 用户要求

按已接受的改动计划执行：基于 X 帖子的方法，为 liveHub 落地 SKU 级切片库、触发短语标注、可变信息隔离、未命中回流与 Web 操作闭环。

## 产品概述

本次改动不改变 liveHub「本地数字人助播控制台」的定位，继续保持系统 A 内容工厂、系统 B 播出导演、console 运维壳三段式结构；在现有不可变 bundle、ContentContract v2、单一 ACTIVE 指针、SAFE 安全态与审计机制之上增强切片可检索性和运营可观测性。

## 核心功能

- 内容工厂生成时携带审核过的 `product_id` 与切片标注字段。
- ContentContract v2 增加可选切片元数据，旧合同继续兼容。
- 索引与选择器支持 SKU 过滤、触发短语命中与未命中原因回传。
- 可变信息不写进口播文本，价格、库存、优惠、倒计时走动态文本图层。
- console 预览接口输出切片标签，新增只读命中指标接口。
- Web 端新增 SKU 与切片标注卡片、SKU 过滤器、命中日志与命中看板。
- 不新增第三方依赖，不改 SQLite DDL，不宣称 LIVE 合规放行。

## 技术栈

- 后端：Python 3.13、FastAPI、Pydantic v2、SQLite 只读聚合。
- 前端：React 18、TypeScript 5.7、Vite 6，沿用现有 `Card/ErrorText/Stat` 组件与 `lib/api.ts` 信封校验。
- 测试：pytest、ruff、现有静态 guard、`npm run build`。
- 明确不新增 npm/PyPI 依赖，不改 `migrations/001_init.sql`，不引入状态管理库。

## 实施策略

采用「可选字段扩展 + 派生索引 + 本地过滤 + 只读指标」的最小侵入方案：

1. 在 `ContentContract v2` 的 `semantic` 中增加可选字段：`clip_category`、`action`、`trigger_phrases`、`has_variable_info`、`interruptible`、`in_pose`、`out_pose`。`product_id` 继续复用 `transcript.product`，不新增重复字段。
2. 在 `dispatch_index.py` 中保留五个主索引不变，新增 `by_product` 和 `by_trigger_phrase` 派生索引；任何主索引整体缺失时仍按现有逻辑拒绝 bundle。
3. `selector.pick_composed()` 在事件带 `product_id` 时先过滤商品专属切片，通用切片兜底；保留现有 cooldown、recent window、整包拒绝语义。
4. `EventRequest` 增加可选 `product_id`、`trigger_phrase`；不带这些字段时行为与当前完全一致。未命中时不硬播无关切片，复用合法 `audit_event.event_type='spot_check'`、`result='degrade'`、`action='clip_unmatched'` 记录，避免新增 DDL 枚举。
5. 可变信息通过现有 OBS 文本源路径 `set_vip_nickname(source=...)` 写入动态文本；新增产品信息文本源配置名，但复用 `SetInputSettings.inputSettings.text` 机制。
6. console 新增 `/api/metrics/clips` 只读接口：从 `broadcast_event`、`play_event`、`audit_event` 聚合全局命中数、播放数、未命中 Top 问法与按 `clip_id` 的使用分布。
7. Web 端只增加必要控件和状态：A 页增加 SKU 与切片标注卡片；B 页增加 SKU 过滤、触发短语输入、切片标签与命中/未命中日志；导航增加命中看板。

## 性能与可靠性

- 索引构建为单次 bundle 遍历，复杂度 O(n)；选择器过滤为集合/字典查找，候选规模为 bundle 内切片数，避免多层嵌套查询。
- 指标接口使用参数化 SQL 与固定 `limit`，按 `clip_id` 聚合，不做逐切片 N+1 查询。
- preview 列表一次读取 ACTIVE manifest，复用现有路径穿越防护、Range 206/416 与零上游调用约束。
- Web 列表过滤使用本地 `useMemo` 派生，不增加请求；日志维持最多 200 条；WebSocket 重连有界，避免无限重试。
- 所有错误复用统一信封、trace_id 与 `ApiError`；不输出 RTMP URL、Cookie、Token 或用户原始敏感文本。

## 实施注意事项

- 当前 `deploy/runbook.md` 含旧 DRY-RUN 口径；本轮不改该文档，验证口径以 `docs/architecture_v2/`、`config/policy_config.yaml` 与 `tests/REAL_VERIFY.md` 为准。
- `GenerationRequestModel.product_id` 已存在，但 `_vetted_product_id()` 当前对未知键静默回退 `p001`。本轮 Web 先用审核下拉约束；后端静默回退改为显式 422 需作为兼容性风险单独评估，不扩大到本轮。
- 所有 Pydantic 请求模型仍保持 `extra="forbid"`。Web 新增字段必须先同步后端 Schema，否则保持 422，不做静默丢字段。
- 所有新增契约字段必须可选；旧 bundle、旧 manifest、旧 Web 请求继续可用。
- SAFE 态、watchdog、AI 标识常驻、bundle 不可变、ACTIVE 单一指针、审计 append-only 均不得改行为。

## 架构设计

```mermaid
flowchart LR
  WebA[ConsoleA] -->|generate: product_id, clip_category, action, trigger_phrases| A[content_factory]
  WebA -->|status includes product_catalog| A
  A --> Contract[ContentContract v2]
  Contract --> Bundle[ACTIVE bundle manifest]
  Bundle --> Preview[console preview clips]
  WebB[ConsoleB] -->|event: product_id, trigger_phrase| B[broadcast_director]
  B --> Selector[selector with by_product and by_trigger_phrase]
  Selector -->|matched| Play[play_event and OBS media source]
  Selector -->|unmatched| Audit[audit_event spot_check degrade]
  Play --> Metrics[metrics clips]
  Audit --> Metrics
  Metrics --> WebAudit[命中看板]
  B --> Overlay[OBS dynamic product info text]
```

## 目录结构

本次改动新增 1 份规格文档、4 个测试文件，修改后端契约、索引、调度、console、Web 与配置模板。

```text
/Users/marvin/Documents/liveHub/
├── docs/
│   └── architecture_v2/
│       └── 03_sku_clip_extension.md  # [NEW] 记录可选契约字段、事件字段、审计口径、指标接口与边界。
├── src/
│   ├── shared_core/
│   │   ├── content_contract.py       # [MODIFY] 增加 semantic 可选字段校验；保持旧合同通过；product_id 仍取 transcript.product。
│   │   ├── dispatch_index.py         # [MODIFY] 新增 by_product、by_trigger_phrase 派生索引；主索引缺失仍整包拒绝。
│   │   └── compliance_guard.py       # [MODIFY] 支持 has_variable_info 与动态信息词检测；拒绝价格/库存/优惠/倒计时烤进口播。
│   ├── content_factory/
│   │   ├── api.py                    # [MODIFY] SceneParamsModel 增加标注字段；/api/status 返回 product_catalog；/api/generate 传递标注。
│   │   ├── generation_provider.py    # [MODIFY] 将新标注写入 Script/contract semantic；保留 product_db 审核键约束。
│   │   └── job_orchestrator.py       # [MODIFY] 在 SCRIPTED 到 TTS_DONE 前的合规检查中传入 has_variable_info。
│   ├── broadcast_director/
│   │   ├── api.py                    # [MODIFY] EventRequest 增加可选字段；回传 matched/unmatched；写 spot_check degrade 审计；更新动态产品信息文本。
│   │   ├── selector.py               # [MODIFY] 增加 SKU 过滤与触发短语优先；未命中返回明确原因；不改变整包拒绝语义。
│   │   └── obs_client.py             # [MODIFY] 新增产品信息文本源配置名；复用 set_vip_nickname(source=...) 写入动态文本。
│   ├── console/
│   │   ├── preview.py                # [MODIFY] _clip_entry 返回 product_id、category、action、trigger_phrases、可变信息、可打断、姿势、时长。
│   │   ├── routes.py                 # [MODIFY] 注册 /api/metrics/clips 为 local、GET、allow_retry。
│   │   └── local_api.py              # [MODIFY] 实现只读指标聚合；参数化 SQL；DB 缺失返回 503 信封；不读取 detail_json。
│   └── config/ 或 /Users/marvin/Documents/liveHub/config/
│       └── .env.example              # [MODIFY] 增加 OBS_PRODUCT_INFO_TEXT_SOURCE 变量名，不写任何值。
├── web/
│   └── src/
│       ├── types.ts                  # [MODIFY] 扩展 GeneratePayload、EventPayload、PreviewClip、StatusA；新增 ClipMetrics 与 metrics 视图类型。
│       ├── App.tsx                   # [MODIFY] 增加 assetsVersion 与 onAssetsChanged；A 生成成功后通知 B 刷新。
│       ├── components/
│       │   └── Shell.tsx             # [MODIFY] 顶栏显示平台规则人工核对提示；保持 RTMP 输入提交后清空。
│       └── pages/
│           ├── ConsoleA.tsx          # [MODIFY] 新增 SKU 下拉、clip_category、action、trigger_phrases、has_variable_info 表单与警示。
│           ├── ConsoleB.tsx          # [MODIFY] 新增 SKU 过滤、触发短语输入、标签列、命中/未命中日志与事件字段提交。
│           ├── playback.ts           # [MODIFY] 过渡/冷场选择利用 trigger_phrases、interruptible、in_pose/out_pose 提示。
│           └── AuditPage.tsx         # [MODIFY] 新增 kind='metrics' 视图，展示摘要卡、未命中 Top 问法与切片使用分布。
└── tests/
    └── unit/
        ├── test_content_contract_extensions.py  # [NEW] 验证新字段可选、类型/枚举校验、旧合同兼容。
        ├── test_dispatch_product_index.py       # [NEW] 验证 by_product、by_trigger_phrase 与整包拒绝语义。
        ├── test_event_product_filter.py         # [NEW] 验证 SKU 过滤、未命中审计、旧事件请求向后兼容。
        └── test_console_metrics_api.py          # [NEW] 验证 /api/metrics/clips 只读聚合、limit 与 DB 缺失错误。
```

## 验收标准

- `cd /Users/marvin/Documents/liveHub/web && npm run build` 通过。
- `PYTHONPATH=src .venv/bin/python -m pytest -m "smoke or guard"` 通过。
- `PYTHONPATH=src .venv/bin/python -m pytest` 通过，`real_verify` 仍显式 skip 且不计通过。
- `.venv/bin/python -m ruff check src tests` 通过。
- `PYTHONPATH=src .venv/bin/python scripts/guard_all.py` 通过。
- A 页生成请求携带新字段；未知额外字段仍返回 422。
- B 页事件不带 `product_id` 时行为不变；带 `product_id` 时只选对应 SKU 或通用切片。
- 未命中不播放无关切片，产生 `spot_check/degrade/clip_unmatched` 审计记录。
- `/api/preview/clips` 返回新标签字段，Range 206/416 与路径穿越拒绝行为不变。
- SAFE 态下所有播放入口仍被阻断，恢复后可重新播放。
- 不新增依赖，不改 SQLite DDL，不输出 LIVE 合规结论。

## Agent Extensions

### Skill

- **编程专家Pro.Skill**
- Purpose: 按 spec-driven、API 契约与交付保障规则约束实现范围和验收口径。
- Expected outcome: 实现过程保持最小完整改动，接口错误场景完备，验证结果可追溯。

### SubAgent

- **code-explorer**
- Purpose: 实施前复核所有改动文件的调用方、字段消费点与相邻测试。
- Expected outcome: 确认不会破坏旧契约、旧事件请求、preview 兼容性与 SAFE/ACTIVE 不变量。