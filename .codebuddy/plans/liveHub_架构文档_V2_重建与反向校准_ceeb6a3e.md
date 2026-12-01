---
name: liveHub 架构文档 V2 重建与反向校准
overview: 在 docs/architecture_v2/ 全新生成一套可追溯的技术架构文档集（README 索引 + 00 基线 + 01-05 子文档 + plan.md），基于全量 docs、历史决策与源码交叉分析，并用 3 个关键原型做生成-验证反向校准；不覆盖现有 docs/architecture/。
todos:
  - id: survey-sources
    content: 使用 [subagent:code-explorer] 通读全量源文档与源码，生成冲突裁决表
    status: completed
  - id: draft-baseline-docs
    content: 使用 [skill:clean-architecture] 生成 README、00 与 01-05 文档
    status: completed
    dependencies:
      - survey-sources
  - id: draft-api-contract
    content: 使用 [subagent:FastAPI Best Practices for AI Agents] 校准接口契约
    status: completed
    dependencies:
      - survey-sources
  - id: build-prototypes
    content: 使用 [skill:Superpowers] 实现四个原型并运行自测
    status: completed
    dependencies:
      - survey-sources
  - id: reverse-calibrate
    content: 使用 [skill:编程专家Pro.Skill] 按原型结果回校并修正文档
    status: completed
    dependencies:
      - draft-baseline-docs
      - draft-api-contract
      - build-prototypes
  - id: author-plan
    content: 使用 [skill:Superpowers] 生成 plan.md 阶段、依赖与验证点
    status: completed
    dependencies:
      - reverse-calibrate
  - id: final-verify
    content: 运行文档链接、原型、pytest、ruff、guard 与 smoke 验证
    status: completed
    dependencies:
      - author-plan
---

## 用户要求

- 通读并交叉分析指定的 11 组设计文档、PRD、研究材料与压测方案，并纳入全部历史决策与现有源码事实。
- 新建独立版本目录，完整重生成一套技术架构文档集，不覆盖现有 `docs/architecture/`。
- 采用 `README.md` 作为索引入口，`00_口径与边界基线.md` 作为唯一事实源，`01-05` 按职责拆分。
- 交付需求说明、接口契约、数据库表结构、UI与编码规范、边界与决断、可落地任务清单。
- 明确系统边界、关键架构决断、不做什么、异常分支、降级策略、版本冲突裁决与待确认项。
- 采用生成-验证反向校准：先形成关键模块最小原型并真实运行，再用运行结果回校并修正文档。
- 所有内容需清晰、可追溯、可供后续 AI 开发执行与人工评审。

## 产品概述

产出一套面向 liveHub 数字人直播系统的新版技术架构文档集。文档集以版本裁决、系统边界、接口事实、数据事实和源码实证为基础，把分散在 PRD、差异报告、实施版、历史基线与运行代码中的口径统一为可执行规范。

## 核心功能

- 形成唯一事实源与文档索引，统一版本主线、系统边界和三库边界。
- 按职责拆分需求、接口、数据库、UI与编码规范、边界决断五类子文档。
- 逐端点定义接口入参、出参、状态码、幂等键、异常分支与错误双判定。
- 基于实际迁移脚本定义数据库表结构、约束、索引、追加写与时序口径。
- 生成分阶段任务清单，标注依赖顺序、验证点、人天基线与首批开工任务。
- 用事件契约、紧急制动、媒体路径兼容、ContentContract v2 原型完成反向校准。

## Tech Stack Selection

- 文档交付：Markdown 文件集，新建于 `docs/architecture_v2/`。
- 原型实现：Python 3.13 标准库优先，复用项目现有 `pytest`、`ruff`、`guard_all.py` 验证体系。
- 被描述系统的既有技术基线：Python 3.13.12、FastAPI、SQLite WAL、APScheduler、obsws-python、ffmpeg、DyHub Node/TS、原生 HTML/JS。
- 用户已确认：不覆盖 `docs/architecture/`，采用 `README.md` 索引加 `00` 基线的组织形态。

## Implementation Approach

整体策略为“全量取证 → 冲突裁决 → 文档生成 → 原型验证 → 反向校准 → 计划落地”。

关键决策：

1. **事实源优先级**：当前源码与迁移脚本优先于历史文档；历史文档之间冲突时写入裁决表，不静默覆盖。
2. **完整重生成但保留旧版对照**：所有新文件写入 `docs/architecture_v2/`，旧版目录只读参考，避免污染既有成果。
3. **原型聚焦高风险契约**：选择事件双标识校验、紧急制动状态机、D1 媒体路径兼容、ContentContract v2 四个最小原型，均为纯函数或临时目录测试，不改生产代码。
4. **版本口径继承**：2026-11-28 用户新口径优先，生成、模式切换、RTMP 推流和 Web 入口属于正式范围；合规风险作为备注与已知接受项，不作为本轮阻塞。
5. **SAFE 终态口径**：紧急制动为不停播、不黑屏、含 AI 标识的 SAFE 终态；`200ms` 是 watchdog 回执阈值，不是切真人画面。
6. **FS 权威口径**：`active_bundle.json` 是唯一权威，数据库仅投影；投影失败置 `projection_dirty=1` 后台补偿，绝不回滚文件系统指针。

性能与可靠性：文档生成本身无运行时热点；原型均为 O(1) 或 O(n) 小样本判据，瓶颈在跨文档冲突裁决。通过逐条来源标注、`【待补】` 标记、原型测试对拍和脚本化验证降低遗漏风险。

## Implementation Notes

- 以 `migrations/001_init.sql` 作为 21 张表的运行时事实；其中 B/M 库注释与实际 B API 访问存在潜在冲突，需登记为待确认，不自行裁决。
- `src/content_factory/api.py` 已实现统一包络、错误码映射、`/api/batch`、`/api/generate`、`/api/bundle`，其中 `/api/generate` 支持六场景、FAILED 重跑和请求载荷幂等。
- `src/broadcast_director/api.py` 已实现事件红线：空 `source` 返回 400，双标识皆空返回 400，双标识不等返回 409，服务端不生成兜底 UUID；重放返回首次决策且不重复调度。
- `src/broadcast_director/compliance_gate.py` 已定义 `AI_LIVE/EMERGENCY_STOP/SAFE` 三态、显式转移表、180ms 软触发与 200ms 硬上限；Scheduler 仅有提案权。
- `src/broadcast_director/streamer.py` 当前源码已包含 D1 字符串与字典 `media` 兼容、D2 日志重定向、D3 有界重连；新版文档需纠正旧版“未修复 P0”表述，计划中保留回归验证。
- `src/console/routes.py` 采用最长前缀路由，`/api/preview/` 为壳内媒体面，预览不调用上游 A/B；接口文档需写明该零上游不变量。
- 所有关键数字、字段、端点都要标注来源；原文未给全的字段标 `【待补】`。
- 验证命令建议：
- `python3 -m unittest discover -s docs/architecture_v2/prototypes -v`
- `ruff check src tests scripts docs/architecture_v2/prototypes`
- `PYTHONPATH=src python scripts/guard_all.py`
- `PYTHONPATH=src python -m pytest -q`
- `python scripts/smoke_pipeline.py`
- `python scripts/smoke_ab_pipeline.py`

## Architecture Design

文档集采用“事实源 → 职责子文档 → 原型 → 反向校准 → 实施计划”的单向主链与反向反馈环。

```mermaid
flowchart TD
    S[全量源文档与历史决策] --> E[源码与迁移脚本实证]
    E --> B[00 口径与边界基线]
    B --> R[README 文档索引]
    B --> D1[01 需求说明]
    B --> D2[02 接口契约]
    B --> D3[03 数据库表结构]
    B --> D4[04 UI与编码规范]
    B --> D5[05 边界与决断]
    D1 --> P[关键模块原型]
    D2 --> P
    D3 --> P
    D5 --> P
    P --> C[反向校准结果]
    C --> B
    C --> PLAN[plan.md 分阶段任务清单]
```

## Directory Structure

```text
docs/architecture_v2/
├── README.md
│   # [NEW] 文档索引与阅读顺序。说明本套文档的版本、事实源优先级、原型校准入口、验证命令、与旧版 docs/architecture/ 的对照关系。
├── 00_口径与边界基线.md
│   # [NEW] 唯一事实源。固化版本主线、系统边界、三库边界、11-28 新口径、SAFE 终态、FS 权威、不做清单、冲突裁决规则。
├── 01_需求说明.md
│   # [NEW] 功能需求与非功能需求。覆盖用户故事、P0-P3 功能、六场景生成、播出导演、控制台、验收标准、范围变更与明确不做项。
├── 02_接口契约.md
│   # [NEW] 接口权威文档。逐端点写清入参、出参、状态码、错误码、幂等键、异常分支、A/B/壳目标、预览 Range、事件双标识红线。
├── 03_数据库表结构.md
│   # [NEW] 数据库事实文档。基于 001_init.sql 描述三库 21 表、字段、约束、索引、触发器、审计追加写、时间基准与投影脏标记。
├── 04_UI与编码规范.md
│   # [NEW] UI与工程规范。描述控制台页面块、模式下拉、预览、事件台、多场景生成，以及目录命名、分层、依赖铁律、凭据与日志规范。
├── 05_边界与决断.md
│   # [NEW] 边界与异常总表。集中记录关键架构决断、推翻的历史口径、异常分支、降级策略、已知风险、待确认项和人工签核点。
├── plan.md
│   # [NEW] 分阶段实施计划。按阶段列出任务、依赖、文件范围、验收点、验证命令、关键路径、人天基线与首批开工项。
└── prototypes/
    ├── content_contract_v2.py
    │   # [NEW] 从旧版只读迁移的契约校验原型。把 ContentContract v2 拒收硬条件转为可运行判据。
    ├── test_content_contract_v2.py
    │   # [NEW] 契约校验器自测。覆盖 11 条拒收条件与缺 role 物化 single 规则。
    ├── event_contract_dual_id.py
    │   # [NEW] 事件双标识校验原型。实现 source、upstream_event_id、event_id 的 400/409/通过判据，禁止 UUID 兜底。
    ├── test_event_contract_dual_id.py
    │   # [NEW] 事件契约自测。覆盖空 source、双空标识、双标识不等、相等标识、仅单标识与重放语义。
    ├── emergency_brake_state.py
    │   # [NEW] 紧急制动状态机原型。实现三态转移表、SAFE 终态、recover 约束、scheduler 提案拒绝与 watchdog 阈值。
    ├── test_emergency_brake_state.py
    │   # [NEW] 制动状态机自测。覆盖合法转移、非法转移、重放、提案拒绝、200ms 硬上限与 SAFE 不黑屏判据。
    ├── stream_media_path.py
    │   # [NEW] 媒体路径兼容原型。支持字符串与字典 media，拒绝绝对路径、URL、目录穿越与无路径条目。
    └── test_stream_media_path.py
        # [NEW] 媒体路径自测。使用临时目录覆盖 v2 字符串、legacy 字典、越界、绝对路径、URL 与缺失文件。
```

## Key Code Structures

```python
def validate_event_ids(
    source: str,
    upstream_event_id: str | None,
    event_id: str | None,
) -> tuple[int, str]:
    ...
```

```python
def apply_transition(
    state: str,
    action: str,
    actor: str,
    source: str,
) -> TransitionDecision:
    ...
```

```python
def resolve_clip_path(
    bundles_dir: Path,
    active: dict[str, object] | None,
    clip_id: str,
) -> Path | None:
    ...
```

## Agent Extensions

### Skill

- **编程专家Pro.Skill**
- Purpose: 按工程专题规则完成文档交叉分析、根因核对、反向校准和交付自检。
- Expected outcome: 形成可追溯冲突裁决表、一致的新版文档集和真实验证记录。
- **clean-architecture**
- Purpose: 约束系统边界、层依赖、职责划分和“不做什么”裁决。
- Expected outcome: `00` 与 `05` 中的边界、决断、依赖铁律不与既有架构冲突。
- **Superpowers**
- Purpose: 采用生成-验证闭环组织原型、`plan.md` 分阶段任务与验收点。
- Expected outcome: 每个文档阶段都有明确验证方式，原型测试通过后再回校文档。

### SubAgent

- **code-explorer**
- Purpose: 跨 `docs/`、`docs/dev_plan/`、`src/`、`tests/`、`migrations/` 快速定位事实源与冲突点。
- Expected outcome: 输出文件清单、端点清单、表结构事实、历史决策冲突点和来源位置。
- **FastAPI Best Practices for AI Agents**
- Purpose: 校核接口契约中的 Pydantic 模型、状态码、依赖注入、异步边界和错误处理规范。
- Expected outcome: `02_接口契约.md` 与实际 FastAPI 实现一致，且符合开发规范。