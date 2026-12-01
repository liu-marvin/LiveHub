---
name: liveHub 去 DRY-RUN 化与 B/C/D 收口
overview: 按当前代码重新盘点 B/C/D 缺口后，彻底移除生产与测试中的 dry_run 模式，改为真实 provider + 环境配置模板 + 启动前置校验 + 真实验证脚本，并同步修正 docs/architecture_v2 与 REAL_VERIFY。
todos:
  - id: reinventory
    content: 使用 [subagent:code-explorer] 重盘 B/C/D 和 dry_run 全量位置
    status: completed
  - id: remove-dryrun
    content: 使用 [subagent:FastAPI Best Practices for AI Agents] 删除 dry_run 生产测试路径
    status: completed
    dependencies:
      - reinventory
  - id: finish-b
    content: 使用 [skill:release-it] 补齐 B 组剩余真实链路和告警
    status: completed
    dependencies:
      - remove-dryrun
  - id: env-gates
    content: 使用 [skill:release-it] 编写环境模板启动校验和验证脚本
    status: completed
    dependencies:
      - finish-b
  - id: sync-docs
    content: 使用 [skill:编程专家Pro.Skill] 修正新版文档和 REAL_VERIFY
    status: completed
    dependencies:
      - env-gates
  - id: final-verify
    content: 使用 [skill:Superpowers] 完成全量验证和交付报告
    status: completed
    dependencies:
      - sync-docs
---

## User Requirements

- 继续执行前一轮缺口清单中的 B、C、D，但以当前代码为基线重新盘点，不按旧截图逐字执行。
- 彻底移除整个 DRY-RUN 模式：生产、配置、接口、测试夹具、文档均不再提供 dry_run 路径；缺少真实依赖时明确失败或真实跳过。
- C 组只提供配置模板、启动前置校验和真实验证脚本，不填写任何密钥、地址或 Token。
- D 组仅修正 `docs/architecture_v2/` 和 `tests/REAL_VERIFY.md`，不改旧版 `docs/architecture/`。

## Product Overview

把 liveHub 从“可 dry-run 演练”收敛为“真实依赖驱动”的运行形态：所有生产路径必须连接真实渲染、打标、OBS、告警、事件源、厂商服务和真机验证条件；任何缺项都不能伪装成功。

## Core Features

- 重新生成 B/C/D 最新缺口清单，并标注已实现、仍 OPEN、环境缺失三类状态。
- 删除 dry_run provider、配置开关、降级回执和 UI 中的 dry_run 选项，统一为真实模式。
- 补齐自动投产、容量告警、授权到期、成本计量、告警外发、性能真值、LIVE 指标等剩余项。
- 提供环境变量模板、启动校验脚本、真实验证脚本和 fail-loud 行为。
- 同步修正新版架构文档与真机验证清单，保证设计、代码、测试、文档一致。

## Tech Stack Selection

- 后端：Python 3.13.12、FastAPI、Pydantic v2、SQLite WAL、APScheduler、httpx、obsws-python、ffmpeg。
- 前端：React 18、TypeScript 5.7、Vite 6；构建产物继续由 console 壳服务。
- 验证：pytest、ruff、guard_all.py、smoke 脚本、unittest 原型、npm build、真机验证标记。
- 配置：`.env.example` 和 JSON 子集 YAML，仅提供占位名和说明，不写入任何真实凭据。

## Implementation Approach

策略为“重盘 -> 去 dry_run -> 补 B -> 建 C 门禁 -> 修 D 文档 -> 全量验证”。

关键决策：

1. **dry_run 全删，不做兼容层**：删除 `dry_run` provider、配置字段、接口字段、测试夹具逃逸开关和 UI 选项。没有真实依赖时直接失败或由真实环境标记跳过。
2. **测试真实性优先**：测试不得用 fake receipt 伪装通过；需真实 GPU、ExifTool、OBS、厂商 API 的用例使用真实环境标记，环境缺失时明确 skip，不计入通过率分母。
3. **配置与凭据隔离**：`.env.example` 只列变量名与用途；启动校验只检查存在性和格式，不输出值。
4. **保留现有架构边界**：三库隔离、ContentContract v2、FS ACTIVE 指针权威、SAFE 终态、统一响应包络、错误双判定、纯英文目录名不变。
5. **文档可追溯**：所有仍 OPEN 的真机项必须在 `tests/REAL_VERIFY.md` 和 `docs/architecture_v2/` 中同步登记，禁止宣称合规或 LIVE 通过。

性能与可靠性：启动校验按环境变量一次扫描完成，复杂度 O(1)；库存和授权扫描依赖现有索引，避免 N+1；告警外发采用 audit-first 加可重试 delivery log；真实验证脚本按模块分批执行，避免一次运行掩盖单项失败。

## Implementation Notes

- `config/policy_config.yaml` 当前仍含 `env=DRY_RUN`、`provider_mode=dry_run`、`label_carrier=sidecar`、`cron_enabled=false`，本轮必须按真实模式调整。
- `src/content_factory/providers/registry.py` 当前仍绑定 `dry_run` 和 `real`，`_VALID_MODES` 包含 `dry_run`，本轮收敛为单一真实绑定。
- `src/broadcast_director/obs_client.py` 当前仍有 `OBS_INTENT_ONLY` 测试逃逸开关，本轮删除；生产无 OBS 配置必须 fail-loud。
- `tests/REAL_VERIFY.md` 当前仍写 LOCAL DRY-RUN ONLY 和 sidecar 演练证据，需改为真实依赖清单与启动门禁。
- 用户只授权修改 `docs/architecture_v2/` 和 `tests/REAL_VERIFY.md`；`migrations/001_init.sql` 历史注释只能在文档中登记，不改 SQL 文件。
- 验证命令包括 `ruff check`、`pytest -q`、`guard_all.py`、smoke、React build、shell React 静态服务检查；缺环境的真机命令只报告 OPEN，不伪造通过。

## Architecture Design

```mermaid
flowchart TD
    A[重新盘点 B/C/D 与 dry_run] --> B[删除 dry_run 配置和降级路径]
    B --> C[统一真实 provider 与启动校验]
    C --> D[补齐 B 组剩余真实链路]
    D --> E[生成 C 组环境模板和验证脚本]
    E --> F[同步 docs/architecture_v2 和 REAL_VERIFY]
    F --> G[全量验证和交付报告]
```

## Directory Structure

```text
liveHub/
├── config/
│   ├── policy_config.yaml                 # 修改：移除 dry_run 模式，启用真实模式与必要开关
│   ├── .env.example                       # 新增：真实依赖变量模板，不含任何值
│   └── env.schema.json                    # 新增：变量名、用途、是否必填、校验规则
├── scripts/
│   ├── verify_real_env.py                 # 新增：启动前置校验，缺项 fail-loud
│   ├── verify_real_verify.py              # 新增：按 RV 项生成真实验证命令清单
│   ├── smoke_pipeline.py                  # 修改：去掉 dry-run 语义，仅真实 provider
│   └── smoke_ab_pipeline.py               # 修改：去掉 OBS_INTENT_ONLY 测试逃逸
├── src/
│   ├── content_factory/
│   │   ├── providers/
│   │   │   ├── registry.py                # 修改：只绑定真实 provider
│   │   │   └── dry_run.py                 # 删除：dry_run provider 实现
│   │   ├── api.py                         # 修改：移除 dry_run 状态字段，保留真实接口
│   │   ├── implicit_label.py              # 修改：默认真实 XMP 与验标
│   │   ├── production_scheduler.py        # 修改：真实启用、容量不足告警
│   │   └── license_ledger.py              # 修改：到期扫描和硬下线联动
│   ├── broadcast_director/
│   │   ├── obs_client.py                  # 修改：删除 OBS_INTENT_ONLY 和 dry_run 回执
│   │   ├── api.py                         # 修改：移除 response.dry_run，保留 SAFE 终态
│   │   └── streamer.py                    # 修改：仅真实推流状态
│   ├── console/
│   │   ├── shell.py                       # 修改：移除 dry_run 健康状态文案
│   │   ├── local_api.py                   # 修改：移除 dry_run 查询字段
│   │   └── pages/dist/                    # 保留：React 构建产物
│   └── infra/
│       ├── startup_check.py               # 新增：统一启动校验入口
│       ├── alerter.py                     # 修改：delivered 状态与重试闭环验收
│       └── monitor.py                     # 修改：真实探针分组和 unconfigured 语义
├── tests/
│   ├── conftest.py                        # 修改：删除 dry_run 夹具和 fake provider
│   ├── REAL_VERIFY.md                     # 修改：真实依赖清单与 RV 状态
│   └── unit/                              # 修改：去除 dry_run 断言，改为真实环境 skip
├── web/
│   ├── src/components/Shell.tsx           # 修改：删除 DRY_RUN 选项，仅展示真实运行态
│   └── src/pages/ConsoleB.tsx             # 修改：去除 dry_run 文案
└── docs/architecture_v2/
    ├── 00_口径与边界基线.md               # 修改：新增去 dry_run 裁决
    ├── 01_需求说明.md                     # 修改：验收口径改为真实依赖
    ├── 02_接口契约.md                     # 修改：移除 dry_run 字段，登记新增端点
    ├── 03_数据库表结构.md                 # 修改：登记 provider_mode 真实口径
    ├── 04_UI与编码规范.md                 # 修改：修正路径、变量名、目录树
    ├── 05_边界与决断.md                   # 修改：修正调度、环境、DryRun 裁决
    └── plan.md                            # 修改：验证基线和阶段状态
```

## Key Code Structures

```python
@dataclass(frozen=True)
class EnvCheckResult:
    ok: bool
    missing: tuple[str, ...]
    detail: dict[str, str]
```

```python
def verify_real_environment(config_path: str) -> EnvCheckResult:
    ...
```

## Agent Extensions

- **编程专家Pro.Skill**
- Purpose: 统筹工程取舍、风险边界、反向验证和交付自检。
- Expected outcome: 方案符合现有架构与用户红线，交付报告区分真实现、环境缺失和无法验证。
- **code-explorer**
- Purpose: 按当前代码重新盘点 B/C/D 和所有 dry_run 出现位置。
- Expected outcome: 输出可执行的仍 OPEN 清单、影响路径和来源证据。
- **FastAPI Best Practices for AI Agents**
- Purpose: 约束 provider、配置、API、测试夹具和错误处理重构。
- Expected outcome: 去除 dry_run 后仍保持类型安全、Pydantic v2、异常上下文和错误双判定。
- **release-it**
- Purpose: 设计启动前置校验、fail-loud、超时、重试和真机验证门禁。
- Expected outcome: 缺少真实依赖时明确失败，不产生伪成功或虚假 LIVE 证据。
- **Superpowers**
- Purpose: 用 TDD 和分阶段验收推进重构与验证。
- Expected outcome: 每个阶段有测试先行、真实命令输出和回校记录。