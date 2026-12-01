# liveHub 数字人直播 —— 技术架构文档集 V2

> 生成日期：2026-11-29 · 基于用户点名的 11 组源文档 + `docs/dev_plan/` + `reports/` + `requirements/` + `.workbuddy` 历史决策 + 当前 `src/` 源码实证
> 用途：把散落在 PRD、差异报告、实施版、历史基线与运行代码中的口径统一成一套可执行规范，供后续 AI 开发执行与人工评审。
> 本目录为**新建版本目录**，旧版 `docs/architecture/` 只读保留，便于对照；本文不覆盖旧版。

## 阅读顺序（建议）

| 序 | 文档 | 解决问题 | 谁先看 |
|---|---|---|---|
| 0 | [00_口径与边界基线.md](00_口径与边界基线.md) | **唯一事实源**：版本主线、系统边界、三库边界、全局不做、当前源码已修复项 | 所有人，必读 |
| 1 | [01_需求说明.md](01_需求说明.md) | 做什么：用户故事、P0-P3 功能、非功能指标、验收标准、范围变更 | 产品/测试/全员 |
| 2 | [05_边界与决断.md](05_边界与决断.md) | 不做什么、关键架构决断（含推翻了什么）、异常分支总表、降级策略 | 架构/全员，开工前必读 |
| 3 | [02_接口契约.md](02_接口契约.md) | 系统怎么对话：对外端点入参/出参/状态码/幂等键/异常分支 + 内部函数接口 | 前后端/联调 |
| 4 | [03_数据库表结构.md](03_数据库表结构.md) | 数据怎么存：三库 21 表、硬约束、时间基准、ContentContract v2 | 后端/DB |
| 5 | [04_UI与编码规范.md](04_UI与编码规范.md) | 代码怎么写：目录命名、依赖铁律、G1~G7 护栏、Web UI、凭据规范 | 前后端 |
| 6 | [plan.md](plan.md) | 怎么干：分阶段任务、依赖顺序、验证点、人天基线 | 项目负责人/开发 |

## 三个最关键的版本决断（先看这里，别用错基线）

1. **V2 的“零生成式模型 / 不 LIVE / HUMAN 态 / 200ms 切真人”是历史裁决，已被 2026-11-28 用户新口径推翻。** 现口径：功能实现优先，合规降级为备注。`POST /api/generate`、`/api/mode`、`/api/stream/*` + Web 入口是正式范围，不是越界。
2. **紧急制动当前口径 = SAFE 终态**（不停播、不黑屏、含 AI 标识），CP-09 `P99(latency_ms)≤1s`、50 样本零容忍、`env='LIVE'`；`200ms` 现在是 watchdog 回执阈值，不是“切真人画面”。真人接管降级为运营层外部动作，不再是系统状态。
3. **FS 指针（`active_bundle.json`）是唯一权威**，DB 只是投影；DB 失败置 `projection_dirty=1` 后台补偿，绝不回滚 FS。三库不共享 DB 文件。

## 相对旧版 docs/architecture 的核心纠偏

| 项 | 旧版口径 | 本版事实 | 依据 |
|---|---|---|---|
| LIVE 推流 D1/D2/D3 | 写成“当前 P0 缺陷/必须最先修” | **源码已修复，降为回归验证项** | `src/broadcast_director/streamer.py:114-165,174-181,275-326` |
| 数据库表名 | `qc_result`/`expansion_matrix`/`hash_archive` | 以 DDL 为准：`qc_review`、`ref_data_registry`+`intent_taxonomy`、`clip_hash_archive` | `migrations/001_init.sql` |
| 三库归属 | `audit_event` 属 B 库、三库投影表述混乱 | `audit_event`/`event_idem`/`bundle_version`/`schema_version`/`clip_hash_archive` 均 `@LIB ALL` | `migrations/001_init.sql:45-49` |
| `/api/preview` | 旧版写壳 404 / 待落地 | 当前源码已实现壳内媒体面，Range 206/416，零上游调用 | `src/console/preview.py`、`src/console/shell.py` |
| 测试基线 | 多版本 159/218/275/284/322/330/375 并存 | 去 dry-run 后实跑 `295 passed / 103 skipped / 1 warning`（2026-11-30；skip 为真实依赖缺失的显式跳过，不计入通过声明） | 本次实跑 |
| DyHub | 早期文档出现 Go 表述 | Node.js/TypeScript v0.3.1 | `vendor/dyhub/package.json` |

## 生成-验证反向校准

[prototypes/](prototypes/) 下包含 4 组最小可运行原型：

1. `content_contract_v2.py` / `test_content_contract_v2.py` — ContentContract v2 拒收硬条件。
2. `event_contract_dual_id.py` / `test_event_contract_dual_id.py` — `/api/event` 双标识 400/409/通过判据，禁止 UUID 兜底。
3. `emergency_brake_state.py` / `test_emergency_brake_state.py` — 三态制动状态机、SAFE 终态、200ms watchdog 回执阈值。
4. `stream_media_path.py` / `test_stream_media_path.py` — D1 媒体路径字符串/dict 兼容与越界拒绝。

运行方式：

```bash
python3 -m unittest discover -s docs/architecture_v2/prototypes -v
```

原型是为了**验证文档判据自洽**，不是生产代码。

### 校准证据（2026-11-29 实测）

```bash
$ cd /Users/marvin/Documents/liveHub && python3 -m unittest discover -s docs/architecture_v2/prototypes -v
Ran 25 tests in 0.008s
OK
```

采用 TDD 反向校准：先写 4 组测试并确认红灯（4/4 ImportError），再实现模块至绿灯（25/25 OK）。校准发现并已修正的文档问题：

1. `02_接口契约.md`：`WS /ws` 归属由“B-core”改为 **DyHub 8757**，删除不存在的 play/status/alert 推送与环形缓冲表述；同步修正 `04_UI与编码规范.md`。
2. `02_接口契约.md`：`emergency_stop`/`takeover`/`recover` 出参字段按源码改为 `latency_ms`/`audit_id`/`alias_of` 等；补充 `400` 分支。
3. `02_接口契约.md`：`stream/play` 为真实 RTMP 推流（无 dry-run 分支），删除未返回的 `media_found`；`/api/status` 删除未实现的 `stage/limit`；`/api/audit`、`/api/alerts` 入参按源码修正。
4. `02_接口契约.md`：补充壳层 `X-Request-Id` 复用规则、两类 `trace_id` 口径；`Depends` 注入与壳 `asyncio.to_thread` 转发已落地。
5. `04_UI与编码规范.md`：事件源章节同步纠正 WebSocket 归属；Web 前端已切换 React 18 + TypeScript 5.7 + Vite 6，构建产物由 console 壳服务。

原型验证通过的设计判据：ContentContract v2 的 11 条拒收硬条件 + 缺 role 物化 `single`；事件双标识 400/409/通过判据与禁止 UUID 兜底；紧急制动三态转移、scheduler 拒绝、180ms/200ms watchdog 阈值、SAFE 画面 AI 标识、P99 零容忍；D1 字符串/dict `media` 兼容与绝对路径/URL/目录穿越拒绝。

### 最终验证（2026-11-29 实测）

| 命令 | 结果 |
|---|---|
| `.venv/bin/ruff check src tests scripts docs/architecture_v2/prototypes` | All checks passed! |
| `PYTHONPATH=src .venv/bin/python scripts/guard_all.py` | 7/7 PASS + 7/7 反假绿 DETECTED，RESULT: ALL PASS |
| `PYTHONPATH=src .venv/bin/python -m pytest -q` | 295 passed / 103 skipped / 1 warning（去 dry-run 后，skip 均为真实依赖缺失的显式跳过） |
| `.venv/bin/python scripts/smoke_pipeline.py` | 缺真实后端时显式 SKIP（不伪造通过） |
| `.venv/bin/python scripts/smoke_ab_pipeline.py` | 缺真实后端时显式 SKIP（不伪造通过） |
| 文档相对链接检查 | ALL_LINKS_OK |

> 去 dry-run 后生产、配置、接口、测试夹具与 UI 均不再提供 dry_run 路径。启动前置校验见 `scripts/verify_real_env.py`，真机命令清单见 `scripts/verify_real_verify.py`。

## 文档纪律

- **单一事实源**：所有子文档以 `00` 为准，冲突显式标注，不各说各话。
- **逐条标来源**：关键数字/字段/端点标原始文档章节代号或源码文件行号；原文未给全的标【待补】，禁止编造。
- **源码核对优先**：接口契约与表结构以当前 `src/` 与 `migrations/001_init.sql` 为运行时真值。
- **反向校准**：文档判据先落成最小原型并真实运行，运行结果回写文档，确保设计与实现一致。

## 尚未落地 / 客观未提供

- 抖音 RTMP 地址与推流码、OBS WS 主机/端口/密码、DyHub Cookie、厂商 API key、模型权重来源、llama.cpp 镜像：均属客观未提供；只提供 `config/.env.example` 变量名模板，不填值、不指派、不编造。
- 真机验证 RV-01~RV-20 仍 OPEN，不计入通过率分母；Go 条件第 0 条未签核，但本轮不阻塞。缺真实依赖时启动门禁 fail-loud，相关测试显式 skip。
- 85–107 人天为对外唯一口径，WBS 118.5 人天属逐项累加，折减假设待复核。
- `active_bundle.json.env` 在 LIVE 切换后是否应更新：当前源码不写 FS，登记为【待确认】。
