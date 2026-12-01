# deploy/launchd/ — 本轮不启用真实守护

> Owner: 部署运维工程师「陆上线」(devops-engineer). 对应 `deploy/runbook.md` §11。

## 当前状态（本轮）

本目录**刻意保持为空，仅保留本 README**：本轮是**本地 DRY-RUN**，三个 web 进程全部由 `scripts/run_content_factory.sh` / `run_b.sh` / `run_console.sh` **前台启动**，停止用 `scripts/stop_a.sh` / `stop_b.sh` 或前台 Ctrl-C / SIGTERM。

- **未注册任何 launchd 服务，未写任何 plist，未启用 supervisord。**
- 未接 healthchecks.io、未接 Alertmanager 外发、未接集中日志 / APM / 链路追踪。
- 未做灰度 / 金丝雀 / 蓝绿 / LIVE 上线，也未做上线放行与回滚演练。
- `env` 恒 `DRY_RUN`、`provider_mode` 恒 `dry_run`，服务端写、客户端禁传；不接真实 OBS(WS 4455) / DyHub(8757)，零真实平台地址与密钥。

因此本目录**没有任何可加载的守护配置**；这里也不提供虚构的 plist 样例（本轮无既存 A 侧 plist 可参照，凭空编造 Label / ProgramArguments / KeepAlive 会误导后续接入）。

## 未来接入要点（上线阶段单独动作，本轮不实施）

以下只是**要点清单**，不是配置；真实 plist 须在 Go 条件第 0 条签核、压测 gate、灰度 72h 无 P0 之后另行评审产出：

1. **先解单进程约束**：System B 的状态机 / 调度队列 / `ComplianceGate` 是进程内单例，当前 `run_b.sh` 固定 `--workers 1`。启用 `KeepAlive` 自动拉起前必须先保证不会同时存在两个 B 实例，否则会分叉内存态。
2. **入口用绝对路径**：plist 若引用 `.venv/bin/python` 与 `scripts/*.sh`，一律用绝对路径；启动脚本自身已做 `env` / `provider_mode` fail-fast（`exit 2` ABORT），守护层不得绕过该门禁。
3. **环境变量服务端写**：`ENV=DRY_RUN` / `PROVIDER_MODE=dry_run` 由启动脚本 `export`，不得由守护配置或任何请求注入；密钥走注入、不进仓、不进 plist。
4. **三库路径显式分离**：`db_path` / `db_path_b` / `db_path_m` 三个 DB 文件绝不共享；漏传 `db_path_b` / `db_path_m` 会连到 A 库文件并使 `assert_schema` 假阳性通过（见 runbook §11.2）。
5. **日志与告警**：日志落本地文件、不含密钥与媒体字节；healthchecks.io / Alertmanager 外发、告警分级、值班与复盘机制均属上线阶段，本轮一律静默桩。
6. **回退与演练**：一键回退入口仍为 `scripts/rollback_active.sh`（ACTIVE 指针一次 `os.replace`）；真实守护上线前需单独做回滚演练。

**本轮开发验收通过 ≠ LIVE 上线放行；R-1 平台规则冲突是「已知并接受」，不是「已解决」。**
