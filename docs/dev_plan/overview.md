# 交付总览 — 系统 A/B 内容工厂与播出导演（V3 收口）

> **范围变更登记（2026-11-28，功能优先）**：用户明确推翻「仅运行现有系统 / LIVE No-Go」的旧约束，要求增量实现「图片+主题调大模型生成切片、ffmpeg 推抖音 RTMP、Web 切换 DRY_RUN/LIVE」，并把 ExifTool、GPU 推理、OBS WS、DyHub、抖音推流五项纳入功能实现；合规问题本阶段不作为推迟理由。下方正文中的「LIVE No-Go / 不接真实 OBS、DyHub / 零生成式模型」均为 **V2 历史裁决**，仅作背景，不再代表现行范围。新增能力的接口与行为登记见本文档末节《范围变更登记》。

**状态**：本地 DRY-RUN 开发验收通过；LIVE 上线放行维持 **No-Go**（V2 历史口径，已被上述范围变更覆盖；合规放行留待功能跑通后再逐条清 RV 清单）。

## 做了什么

在既有系统 A 内容工厂（已验收，159 passed / 5 skipped）之上，扩展：
- **系统 B**：只读选片调度器 11 个模块（事件归一化与幂等 → 五索引组合选片 → 双缓冲调度 → 三态门 / 紧急制动 → 一键回退）。
- **console**：8765 单一运维壳，16 条最长前缀路由、原样透传、只读冷启动 503、紧急制动顶栏。
- **交付保障**：QA 6 个交付物、DevOps 运维脚本 / CI 11 步 / runbook §11、静态护栏 G1~G7。

本轮起点经用户确认：**保留现有库，扩展 B 与 console**，未重写系统 A。

## 实测门禁（主理人独立复跑，非成员上报）

| 门禁 | 结果 |
|---|---|
| `ruff check src tests scripts` | All checks passed! |
| `pytest -q` | **218 passed / 9 skipped / 0 failed** |
| `guard_all.py` | 7/7 PASS + 7/7 DETECTED，ALL PASS |
| `verify.sh` 7 步 | VERIFY OK，RC=0 |
| A→B smoke | 6/6 篡改变体整包拒收、旧 ACTIVE 字节一致 |
| console + B 契约 | 25 passed（含 D-B15 10 例） |

9 个 skip 全是 `REAL_VERIFY.md` 的 RV 真机 OPEN 占位，明确不计入完成度分母。

## 关键决策

1. **D-B15 前后端契约**（本轮最长阻塞）：console 真实 payload 带 `kind`/`operator`，B 侧 `extra="forbid"` 原模型会 422 / 400。改 `_resolve_identity()` 三形态解析，recover 从 `session_state` / `audit_event` 恢复上次制动真实身份，绝不造 `system`/`unknown` 占位。
2. **takeover 别名兜底**：audit 兜底 SQL 放宽为 `IN('emergency_stop','legacy_takeover')`，排除 `other`（recover 行自身即 other/restore，含入会把恢复误认为其前置制动）。
3. **三库显式隔离**：`db_path` 缺省会连到 A 库并让 `assert_schema()` 假阳性通过，B/M 必须显式传 `db_path_b` / `db_path_m`。
4. **ACTIVE 写入边界**：A 侧 `activate()` 是唯一正常写入口，B 侧 `import_bundle()` 零 FS 写，仅 `rollback_bundle()` 一次 `os.replace`。
5. **时钟口径**：`latency_ms = mono_delta_ms()`，禁止两墙钟列相减。
6. **G3 护栏调整**：允许 B/console 复用 `infra`，仅保留跨系统 import 禁令。

完整决策与被否决方案见《系统AB_交付方案_V3_收口.md》第 10 章。

## 未完成 / 后续

- RV-01~RV-20 共 20 项真机验证全部 OPEN（OBS / DyHub / GPU / ExifTool / 双层显式标识 / 浏览器指标 / LIVE P99 / 灰度 72h）。
- Go 条件第 0 条未签核；R-1 平台规则冲突维持「已知并接受」，非「已解决」。
- 不接真实 OBS / DyHub、不 LIVE、不灰度；`env` 恒 `DRY_RUN`，未伪造 LIVE 行。
- watchdog 真实 180ms 时序、进程内单例分布式化、真实守护与告警外发均属后续迭代。

## 交付物

- `docs/dev_plan/系统AB_交付方案_V3_收口.md` — 完整交付方案（11 章）
- `docs/dev_plan/overview.md` — 本总览

## 范围变更登记（2026-11-28）

用户在本日推翻 V2 的「零生成式模型 / 不 LIVE」约束，功能实现优先。以下是代码已具备、旧正文未登记的能力：

| 能力 | 入口 | 行为 | 关键配置 |
|---|---|---|---|
| 图片+主题生成切片 | `POST /api/generate`（A 侧 8767） | 图片 + 主题 → Script → 复用八级流水线；默认 LocalGeneration 模板拼接 | `GENERATION_BASE_URL` / `GENERATION_API_KEY` / `GENERATION_MODEL`（真模型） |
| 运行时模式切换 | `POST /api/mode`（B 侧 8766） | 进程内切 `dry_run`/`live`，LIVE 需 RTMP URL，URL 只存内存并脱敏 | 请求体 `rtmp_url` 或环境变量 `DOUYIN_RTMP_URL` |
| RTMP 推流 | `POST /api/stream/play|stop|status`（B 侧） | LIVE 下 ffmpeg 循环推流到 RTMP；后台守护线程每 3s 检测、有界自动重连（≤3 次） | ffmpeg（已装） |
| Web 入口 | `console_a.html` / `console_b.html` / `app.js` | 生成表单、DRY_RUN/LIVE 选择、RTMP 输入、开始/停止 | console 8765 转发 |

真机外连五项（ExifTool XMP、GPU 推理、OBS v5 WS、DyHub 事件接入、抖音推流）按《功能架构差异报告》P1/P3/P4 落地；凭证由用户提供，不写入任何受 git 跟踪的文件。`env` 恒 `DRY_RUN`、`provider_mode` 由服务端写入的口径保持不变，避免触发启动脚本的 exit-2 守卫。合规放行（Go 条件第 0 条、RV-01~RV-20、GB 45438-2025 宣称）留待功能跑通后处理。
