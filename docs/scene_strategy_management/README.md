# README — 场景与策略插件化管理文档导读

> 生成日期：2026-12-01 · 本目录是场景与策略插件化管理的独立设计/实施文档区。
> 唯一事实源：`00_口径与边界基线.md`。安装与配置执行顺序见 `plan.md`。

## 1. 阅读顺序

1. `00_口径与边界基线.md` — 先读，确认口径、边界与“不做什么”。
2. `01_需求说明.md` — 需求、用户故事、P0-P3 与验收标准。
3. `02_接口契约.md` — 插件文件格式、Admin API、错误码与异常分支。
4. `03_数据库表结构.md` — B 库新增三表、状态机与迁移约束。
5. `04_UI与编码规范.md` — 目录、分层、护栏、LLM 适配器与后台 UI 规范。
6. `05_边界与决断.md` — 决断表、异常分支、降级、风险与待确认。
7. `plan.md` — 安装与配置执行顺序、验证点、未覆盖处理。

## 2. 本次安装配置范围

本次只完成**前置条件**：环境、依赖、参数、环境变量契约、B 库 002 迁移能力与验证门禁。

不包含（需后续单独确认）：插件加载器、策略状态机、LLM 生成服务、Admin API/UI 业务实现。

## 3. 快速执行入口

```bash
cd /Users/marvin/Documents/liveHub
bash scripts/bootstrap.sh
PYTHONPATH=src .venv/bin/python -m pytest -q tests/unit/test_scene_strategy_config.py
PYTHONPATH=src .venv/bin/python scripts/guard_all.py
```

完整顺序与复核命令见 `plan.md` §1 与 §5。

## 4. 关键约束

- 严格 JSON/YAML；禁脚本、禁 YAML 自定义标签/锚点。
- 一场景一策略实例；每场景运行期仅一个 ENABLED 策略。
- 新增场景只写插件包，不改核心代码。
- LLM 生成物只进草稿，人工校验、发布、启用。
- 密钥由宿主环境变量或凭据文件提供；仓库不写值、不回显。
- 无 dry-run、无 mock 假成功；缺真实依赖 fail-loud 或真实 skip。

## 5. 与旧文档的关系

- `docs/architecture/`、`docs/architecture_v2/` 保留，不覆盖。
- V2“撤回多场景插件语义”已被用户 2026-12-01 明确覆盖。
- `deploy/runbook.md` 的 DRY_RUN 表述与当前配置冲突，本目录以当前 `config/policy_config.yaml`、源码与 `docs/architecture_v2/` 为准。
- `tests/REAL_VERIFY.md` 的 RV-01~RV-20 仍 OPEN；本目录验证不宣称上线放行。
