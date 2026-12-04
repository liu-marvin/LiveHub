---
name: scene-strategy-plugin-install-config
overview: 先在 docs/scene_strategy_management/ 补写 plan.md/README.md（安装步骤与顺序），再严格按新计划完成场景与策略插件化的环境准备、依赖安装、参数配置、B 库迁移、实现与验证；真实 LLM 通过宿主环境变量/凭据文件接入，仓库内不写密钥。
todos:
  - id: docs-plan
    content: 补写 plan.md/README.md，固化安装顺序、验证点与未覆盖处理
    status: completed
  - id: deps-config
    content: 在 base.txt 与 pyproject.toml 增加 PyYAML 并更新 policy 参数
    status: completed
    dependencies:
      - docs-plan
  - id: llm-env
    content: 在 env.example 与 env.schema.json 增加 LLM 变量名和 fail-loud 规则
    status: completed
    dependencies:
      - docs-plan
  - id: migration
    content: 新增 002 迁移并扩展 db.py 与 migrate.sh 的 B 库门禁
    status: completed
    dependencies:
      - docs-plan
  - id: tests
    content: 新增配置与迁移最小测试，覆盖幂等和缺凭据失败
    status: completed
    dependencies:
      - deps-config
      - llm-env
      - migration
  - id: verify-report
    content: 执行 bootstrap、迁移、pytest、guard、verify 并输出可复核报告
    status: completed
    dependencies:
      - tests
---

## User Requirements

- 基于 `docs/scene_strategy_management/` 的 00~05 设计文档，先补写 `plan.md` 与 `README.md`，固化安装步骤、顺序与验证点，再严格按新计划执行。
- 执行范围聚焦环境准备、依赖安装、参数配置、迁移前置和验证；不实现插件加载、策略状态机、Admin API/UI 业务代码，除非后续另行确认。
- 真实 LLM 通过宿主提供的环境变量或凭据文件接入；仓库仅维护变量名与失败规则，不写入密钥、端点值或模型值。
- 对文档未覆盖或与现状冲突的事项，必须在计划与最终报告中显式登记，并说明处理方式。
- 最终报告需包含已完成安装项、遵循的计划步骤、逐步验证结果、未覆盖事项与可复核命令。

## Product Overview

- 产物是“场景与策略插件化管理系统”的安装配置基线：可执行计划、依赖清单、配置参数、环境变量契约、B 库迁移、验证门禁。
- 视觉上不新增页面；后台页面属于后续业务实现阶段，本次仅形成配置与数据前置条件。

## Core Features

- 先文档化安装顺序，再按序执行。
- 补齐 YAML 解析依赖与 LLM 真实接入变量模板。
- 新增 B 库 002 迁移与 schema 版本门禁。
- 用项目既有 `pytest`、`guard_all.py`、`verify.sh` 完成验证闭环。

## Tech Stack Selection

- Python 3.13、独立 `.venv`；现有 `requirements/{base,web,worker,dev}.txt` 与 `pyproject.toml` 继续作为依赖真源。
- FastAPI、Pydantic v2、SQLite WAL、APScheduler、httpx 沿用当前 liveHub 栈。
- YAML 解析新增 PyYAML，建议 pin `PyYAML==6.0.2`；设计文档未指定版本，按“文档未覆盖”登记并采用安全稳定版本。
- 测试与门禁沿用 `pytest==9.2.0`、`ruff==0.17.6`、`scripts/guard_all.py`、`scripts/verify.sh`。

## Implementation Approach

- 采用“先补计划、再执行、最后审计式报告”的顺序策略。先生成 `plan.md/README.md`，把文档缺失的安装说明转化为可复核步骤；之后每一步执行前记录输入，执行后记录命令与结果。
- 配置层坚持 `config/policy_config.yaml` 为参数层，只放非敏感参数；密钥只通过宿主环境变量或凭据文件注入，遵循 fail-loud，不提供 dry-run 或 mock。
- 迁移采用显式维护窗口触发，不隐式迁移。当前 `scripts/migrate.sh` 只迁移 A 库，设计文档要求 B 库新增三表，因此需最小扩展迁移脚本和 `infra/db.py` 的版本门禁。
- 不新增进程；LLM 适配器未来在 B-core 内实现，符合 00 文档部署约束和 G2 护栏。

## Implementation Notes

- `deploy/runbook.md` 仍写 DRY_RUN 旧口径，与当前 `config/policy_config.yaml` 的 `env=GRAY|LIVE`、`provider_mode=real` 冲突；本次以当前配置、源码和 `docs/architecture_v2/` 为准，runbook 冲突登记为待同步，不作为执行依据。
- `config/.env.example`、`config/env.schema.json` 当前无 LLM 变量；本次只新增变量名与格式规则，绝不读取或输出 `.env` 实际值。
- `tests/REAL_VERIFY.md` 的 RV-01~RV-20 仍 OPEN；验证通过不得表述为上线放行。
- `httpx` 已在 `requirements/dev.txt`，无需重复安装；PyYAML 需新增到 `requirements/base.txt` 与 `pyproject.toml`。
- 修改后按顺序执行：`ruff check`、`pytest`、`guard_all.py`、`verify.sh`；真实 LLM 调用验证仅在宿主提供凭据后进行，缺凭据显式 skip 或失败，不伪造成功。

## Architecture Design

```mermaid
flowchart LR
  D[00~05 设计文档] --> P[plan.md / README.md\n安装步骤与验证点]
  P --> E[环境准备\nPython/venv/ffmpeg/ffprobe]
  E --> I[依赖安装\nrequirements + PyYAML]
  I --> C[参数配置\npolicy_config + env 模板]
  C --> M[B 库 002 迁移\nscene/strategy/generation_job]
  M --> V[验证门禁\nruff/pytest/guard/verify]
  V --> R[执行报告\n安装项/步骤/结果/未覆盖]
```

## Directory Structure

```text
docs/scene_strategy_management/
├── plan.md                         # [NEW] 安装与配置执行计划：步骤、顺序、前置、验证点、未覆盖处理
└── README.md                       # [NEW] 文档导读与快速执行入口，引用 00~05 与 plan.md

requirements/
└── base.txt                        # [MODIFY] 新增 PyYAML==6.0.2，供严格 JSON/YAML 插件解析使用

pyproject.toml                      # [MODIFY] dependencies 增加 PyYAML==6.0.2，与 requirements 保持一致

config/
├── policy_config.yaml              # [MODIFY] 新增 llm_generation_enabled、llm_model、llm_timeout_s、llm_max_retries 等非敏感参数
├── .env.example                    # [MODIFY] 新增 LLM_BASE_URL、LLM_MODEL、LLM_API_KEY 或 LLM_API_KEY_FILE 变量名，不写值
└── env.schema.json                 # [MODIFY] 新增 LLM 变量用途、required=false、format=url/token/path 规则

src/infra/
└── db.py                           # [MODIFY] EXPECTED_SCHEMA_VERSION 升至 002；支持 001→002 幂等迁移与版本断言

scripts/
├── migrate.sh                      # [MODIFY] 显式维护窗口下迁移 A 库 001 与 B 库 002，输出 schema_version
└── verify.sh                       # [MODIFY] 可选增强：加入 002 schema 与 LLM 变量契约检查，保留既有门禁顺序

migrations/
└── 002_scene_strategy.sql          # [NEW] B 库 DDL：scene、strategy、generation_job 三表、索引、schema_version 002

tests/unit/
└── test_scene_strategy_config.py   # [NEW] 验证 policy 参数默认值、env schema 变量名、002 迁移幂等与版本断言
```