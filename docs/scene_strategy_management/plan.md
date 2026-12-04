# plan.md — 场景与策略插件化管理：安装与配置执行计划

> 生成日期：2026-12-01 · 本文件是 `docs/scene_strategy_management/` 的安装与配置执行顺序唯一入口。
> 唯一事实源：`00_口径与边界基线.md`。与用户最新口述冲突以口述为准。

## 0. 前置声明

1. 00~05 六份文档是设计文档，**原文没有安装说明，也没有 plan.md/README.md**。本文件与 `README.md` 是本次补齐的可执行计划。
2. 本次范围：**环境准备、依赖安装、参数配置、环境变量契约、B 库 002 迁移能力、最小测试与验证**；不实现插件加载、策略状态机、Admin API/UI 业务代码。
3. 生产口径：`config/policy_config.yaml` 为 `env=GRAY|LIVE`、`provider_mode=real`；无 dry-run、无 mock、无假成功。
4. `deploy/runbook.md` 仍含 DRY_RUN 旧口径，与当前配置冲突；**不作为执行依据**，冲突在 §7 登记。
5. 真机验证 `tests/REAL_VERIFY.md` 的 RV-01~RV-20 仍 OPEN；验证通过不等于上线放行。

## 1. 执行顺序

| 步骤 | 名称 | 主要动作 | 验证点 |
|---|---|---|---|
| 1 | 文档补写 | 生成 `plan.md`、`README.md` | 两文件存在且步骤、验证点、未覆盖处理齐全 |
| 2 | 环境准备 | 检查 Python 3.13、`.venv`、ffmpeg/ffprobe | `bash scripts/bootstrap.sh` 退出 0；`python --version` ≥3.13 |
| 3 | 依赖安装 | 新增 `PyYAML==6.0.2` 到 `requirements/base.txt` 与 `pyproject.toml`；安装依赖 | `pip check` 无冲突；`import yaml` 成功 |
| 4 | 参数配置 | `policy_config.yaml` 新增 `llm_generation_enabled/llm_model/llm_timeout_s/llm_max_retries` | `json.load` 可读；默认值符合设计 |
| 5 | 环境变量契约 | `.env.example`、`env.schema.json` 新增 LLM 变量名；只写名字/用途/格式，不写值 | `scripts/verify_real_env.py` 不因变量名模板失败；无密钥入库 |
| 6 | 迁移能力 | 新增 `migrations/002_scene_strategy.sql`；扩展 `scripts/migrate.sh` 支持 B 库显式迁移 | 临时 B 库上 001→002 幂等；重复执行不再写入 |
| 7 | 最小测试 | 新增 `tests/unit/test_scene_strategy_config.py` | 参数默认、env 契约、002 幂等、缺凭据 fail-loud 通过 |
| 8 | 全量验证 | `ruff check`、`pytest`、`guard_all.py`、`verify.sh` | 全绿或显式 skip；skip 不计通过 |
| 9 | 交付报告 | 输出已完成项、遵循步骤、验证结果、未覆盖处理 | 可复核命令列表完整 |

## 2. 各步骤详细说明

### 2.1 环境准备

```bash
cd /Users/marvin/Documents/liveHub
bash scripts/bootstrap.sh
```

`bootstrap.sh` 会创建/复用 `.venv`、安装 `base+web+worker+dev`、校验 `ffmpeg/ffprobe`。该脚本对缺失的真实后端变量只打印 MISSING，不伪造成功。

### 2.2 依赖安装

设计文档要求严格 JSON/YAML 与 `yaml.safe_load/safe_dump`，但**未指定 YAML 依赖及版本**。本次按“文档未覆盖”处理，采用稳定版本：

- `requirements/base.txt` 新增 `PyYAML==6.0.2`
- `pyproject.toml` 的 `dependencies` 同步新增 `PyYAML==6.0.2`

`httpx` 已在 `requirements/dev.txt`，不重复新增。

### 2.3 参数配置

`config/policy_config.yaml` 是 JSON 子集，只用 `json.load` 读取。新增非敏感参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `llm_generation_enabled` | `false` | 生成功能开关；开启且缺凭据时 fail-loud |
| `llm_model` | `""` | 模型名由宿主填充，不在仓库写值 |
| `llm_timeout_s` | `20` | 超时秒数 |
| `llm_max_retries` | `2` | 有界重试次数 |

### 2.4 环境变量契约

`config/.env.example` 与 `config/env.schema.json` 新增变量名：

| 变量名 | 用途 | 格式 | 是否必填 |
|---|---|---|---|
| `LLM_BASE_URL` | LLM 服务 base URL | url(http/https) | 否（功能开启时由宿主提供） |
| `LLM_MODEL` | 模型名 | token | 否 |
| `LLM_API_KEY` | API key | token | 否（二选一） |
| `LLM_API_KEY_FILE` | 凭据文件路径 | path | 否（二选一） |

**禁止**在仓库、配置响应、日志或前端写入/回显密钥值。

### 2.5 B 库 002 迁移

- 新增 `migrations/002_scene_strategy.sql`，三表：`scene`、`strategy`、`generation_job`，所有语句标记 `-- @LIB B`。
- `scripts/migrate.sh` 在显式维护窗口内：先迁移 A 库 001，再用显式 B 库路径（`policy_config.yaml` 的 `db_path_b`）迁移 001，再迁移 002，最后断言版本。
- 新增 `db.EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY = "002"`，**不改动** `EXPECTED_SCHEMA_VERSION="001"`，避免破坏 A 库与既有冻结测试（见 §7）。
- 本次只在临时 B 库验证 002 迁移；不在验证阶段改写生产 B 库，也不切换运行时 schema 门禁。

### 2.6 最小测试

`tests/unit/test_scene_strategy_config.py` 覆盖：

1. policy 新参数存在且默认值正确；
2. env schema 包含四个 LLM 变量名且无敏感值；
3. `db.migrate(..., version="002", lib="B")` 在临时 B 库幂等，重复执行返回 `False`；
4. 功能开启且无凭据时，生成适配器接口应显式失败（后续业务实现阶段接入真实调用，本次只验证契约层）。

### 2.7 全量验证

按顺序执行：

```bash
PYTHONPATH=src .venv/bin/python -m ruff check src tests scripts
PYTHONPATH=src .venv/bin/python -m pytest -q
PYTHONPATH=src .venv/bin/python scripts/guard_all.py
bash scripts/verify.sh 2
```

真实 LLM 调用验证需宿主提供凭据后执行；缺凭据时显式 skip 或 fail-loud，不伪造成功。

## 3. 成功判定

- 每条命令退出码 0；`pytest` 无新增失败；skip 项为真实依赖缺失的显式跳过。
- 003 个新表在临时 B 库可见；重复迁移不再写入。
- `.env.example`/`env.schema.json` 只含变量名与格式，无实际值。
- 无密钥出现在响应、日志、测试输出或报告。

## 4. 失败处理

| 失败 | 处理 |
|---|---|
| `bootstrap.sh` 缺 ffmpeg/ffprobe | 按脚本提示安装后重试，不以 mock 替代 |
| 依赖安装冲突 | 保留 pin 版本，停止并报告冲突，不降级依赖 |
| `schema_version` 不匹配 | 停止，显式维护窗口迁移；不隐式迁移 |
| LLM 凭据缺失 | 功能保持关闭或任务 fail-loud；不以假成功通过 |
| 既有测试因新表失败 | 优先不改冻结测试；通过新增测试与临时库隔离验证 |

## 5. 复核命令清单

```bash
cd /Users/marvin/Documents/liveHub
python3 --version
bash scripts/bootstrap.sh
PYTHONPATH=src .venv/bin/python -c 'import yaml; print(yaml.__version__)'
PYTHONPATH=src .venv/bin/python -c 'import json; c=json.load(open("config/policy_config.yaml")); print(c["llm_generation_enabled"], c["llm_timeout_s"])'
PYTHONPATH=src .venv/bin/python -m pytest -q tests/unit/test_scene_strategy_config.py
PYTHONPATH=src .venv/bin/python -m ruff check src tests scripts
PYTHONPATH=src .venv/bin/python -m pytest -q
PYTHONPATH=src .venv/bin/python scripts/guard_all.py
bash scripts/verify.sh 2
```

## 6. 文档未覆盖与冲突处理（执行期登记）

| # | 事项 | 处理 |
|---|---|---|
| U-01 | 00~05 无安装说明/plan | 本文件与 README.md 补齐步骤顺序 |
| U-02 | LLM 提供方/模型/凭据未提供 | 只定义环境变量名与 fail-loud；宿主注入，不写值 |
| U-03 | PyYAML 版本未指定 | 采用 `PyYAML==6.0.2`，登记为假设 |
| U-04 | 002 迁移脚本与 B 库连接未定义 | 新增显式维护窗口脚本；临时库验证 |
| U-05 | `deploy/runbook.md` 仍为 DRY_RUN 旧口径 | 以当前配置/源码/architecture_v2 为准，runbook 待同步 |
| U-06 | 计划草拟“EXPECTED_SCHEMA_VERSION 升至 002”与 A 库及冻结测试冲突 | 采用新增 `EXPECTED_SCHEMA_VERSION_SCENE_STRATEGY`，保持 001 基线；运行时门禁切换延后到业务实现阶段 |
| U-07 | 真机 RV-01~20 仍 OPEN | 验证结果不宣称上线放行 |
