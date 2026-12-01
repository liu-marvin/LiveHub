# 【待真机验证】Registry — System A/B + console (V2.0 REAL MODE)

> **Mandatory status banner**
> - 系统**只有真实模式**：`provider_mode=real`、`env=GRAY|LIVE`；生产、配置、接口、测试夹具与 UI 均无 dry-run 路径。
> - 下列每项为 **OPEN / 待真机验证**，**不是通过声明**。`@pytest.mark.real_verify` 用例在真实依赖缺失时**显式 skip**，skip **不计入通过率分母**（D-17 / QA §Go-No-Go）。
> - 本轮开发验收通过 ≠ LIVE 上线放行；**Go-condition #0 sign-off 未完成，状态 = No-Go**；R-1 平台规则冲突 =「已知并接受」而非「已解决」。
> - 生产隐式标识唯一真实 XMP/ExifTool 链路；历史 sidecar bundle 仅为演练留档，**不宣称 GB 45438-2025 合规**。
> - 启动前置门禁：`scripts/verify_real_env.py`（缺项 fail-loud，绝不输出值）；真机命令清单：`scripts/verify_real_verify.py`（逐 RV 单独执行，skip 只报 OPEN）。

## Gate 1 — 启动前置校验（进入真机验证前必须通过）

```bash
PYTHONPATH=src .venv/bin/python scripts/verify_real_env.py
# exit 0 = 真实依赖齐备（GRAY/LIVE + real + 核心后端 + OBS + 告警目标 + ffmpeg/ffprobe）
# exit 3 = 缺项 fail-loud；输出只含变量名与状态，绝不含配置值
```

配置模板 `config/.env.example` 只列变量名与用途（**不含任何值**）；校验规则 `config/env.schema.json`；值由宿主在进程内提供，不写入仓库。LIVE 额外要求 `DOUYIN_RTMP_URL` 与 Go 条件签核。

## Register

状态统一 `OPEN`；Owner 为必须提供真机/工具的角色。

| # | 关联用例/命令 | 依赖真机条件（trigger） | 状态 | 责任人 |
|---|---|---|---|---|
| RV-01 | `scripts/verify_real_verify.py` RV-01 | 装 ExifTool + 验标 CLI；真 MP4 XMP `uuid` box 写入后 transcode，read-back 仍可核验标识 | OPEN | 交付/合规签核 |
| RV-02 | `scripts/verify_real_verify.py` RV-02 | 装 `dsh-ai-label-verify` 类验标 CLI；20/20 逐条出 HTML 验标报告 | OPEN | 交付/合规签核 |
| RV-03 | `scripts/verify_real_verify.py` RV-03（MANUAL） | 装齐 cntc260 / ExifTool XMP / `gtkit/aigc` 音轨写入栈；真容器 + 音轨写入举证 | OPEN | 交付/合规签核 |
| RV-04 | `scripts/verify_real_verify.py` RV-04 | A 侧 GPU 机（torch/FlashHead/Ming-TTS）；720 真规压测 `T_success≤82s`、日更≥200、显存/RTF/FPS 真值 | OPEN | 平台/性能 |
| RV-05 | `scripts/verify_real_verify.py` RV-05（MANUAL） | 带真实 alpha 源的输入（lavfi 无 alpha 时 `yuva420p` 被降级为 `yuv420p`）；分 profile 只校验参数与 QC，降级不判 FAIL（D-16） | OPEN | 平台/媒体 |
| RV-06 | `scripts/verify_real_verify.py` RV-06（MANUAL） | 断网/上行中断 ≤2min 告警触达 + dead-man's switch 真实外发 | OPEN | SRE/运维 |
| RV-07 | `scripts/verify_real_verify.py` RV-07 | CP-09 `WHERE env='LIVE'` 需真实 LIVE 样本求 P99 与 1s SLA；无样本时不得伪造 LIVE 行 | OPEN | 数据/后端 |
| RV-08 | `scripts/verify_real_verify.py` RV-08（MANUAL） | 双层**显式**标识 z=5：真实平台侧主动声明 / 显著标识层叠放与可见性验证（R-1） | OPEN | 交付/合规签核 |
| RV-09 | `scripts/verify_real_verify.py` RV-09（MANUAL） | 循环特征/相似度量验收（S11.2.b）：真机产出循环扰动相似度报告阈值标定 | OPEN | 算法/QA |

## System B / console 追加登记（RV-10 ~ RV-20）

> 同一 Mandatory status banner 完全适用于本节。下列每行状态一律 `OPEN / 待真机验证`，**不是通过声明**。
> B/console 的 `real_verify` 用例必须真 skip 并写明真机原因；**skip 不伪装通过**，不计入完成度分母。
> OBS 客户端已是 `obsws-python ReqClient` 真连（`ObsReceipt(accepted,detail)`），无 `OBS_INTENT_ONLY` 逃逸开关；缺 OBS 配置 fail-loud。

| # | 关联用例/命令 | 依赖真机条件（trigger） | 状态 | 责任人 |
|---|---|---|---|---|
| RV-10 | `scripts/verify_real_verify.py` RV-10 | 真连 OBS / obs-websocket v5（真 `SetCurrentProgramScene`、`GetCurrentProgramScene` 回执） | OPEN | 直播平台/运维 |
| RV-11 | `scripts/verify_real_verify.py` RV-11 | CP-09 需 `env='LIVE'` 的真实样本求 P99 与 1s SLA；`latency_ms` 为单调钟遥测，不作 SLA 声明 | OPEN | 数据/后端 |
| RV-12 | `scripts/verify_real_verify.py` RV-12 | 真实 DyHub / LiveTap 主备链路、真实上行切换与断流注入 | OPEN | 直播平台/SRE |
| RV-13 | `scripts/verify_real_verify.py` RV-13 | 真机首帧 <50ms 与场景切换 120ms 计时（含采集端与编码端） | OPEN | 平台/性能 |
| RV-14 | `scripts/verify_real_verify.py` RV-14（MANUAL） | 真 OBS 中双层**显式**标识 z=5 层叠顺序、遮挡与可见性验证 | OPEN | 交付/合规签核 |
| RV-15 | `scripts/verify_real_verify.py` RV-15 | 隐式标识**真容器写入**（MP4 XMP `uuid` box / 音轨）并 transcode 后 read-back；历史 sidecar 不作合规证据 | OPEN | 交付/合规签核 |
| RV-16 | `scripts/verify_real_verify.py` RV-16 | A 侧 GPU 720 真规压测（`T_success≤82s`、日更≥200、显存/RTF/FPS）与 B 侧选片/播控联动真值 | OPEN | 平台/性能 |
| RV-17 | `scripts/verify_real_verify.py` RV-17（MANUAL） | 告警外发 ≤2min 触达 + dead-man's switch；`alert_event` audit-first + delivered/retry 真实外发 | OPEN | SRE/运维 |
| RV-18 | `scripts/verify_real_verify.py` RV-18 | 灰度 72h 观测、回滚判定与 **Go 条件第 0 条签核**（R-1 知情接受 + AI 双层标识范围 + 平台侧主动声明归属）；当前 No-Go | OPEN | 主理人/合规签核 |
| RV-19 | `scripts/verify_real_verify.py` RV-19 | 真浏览器 LCP ≤2.5s / INP ≤200ms / CLS ≤0.1 / 0 黑帧 / Range 206 / WCAG AA 4.5:1 / 完整五态 | OPEN | 前端/QA |
| RV-20 | `scripts/verify_real_verify.py` RV-20 | `os.replace` 写 ACTIVE 指针时的**真并发读一致性**与压力计时 | OPEN | 平台/QA |

## Trigger conditions（何时离开 OPEN）

仅当**全部**满足时该项才可标 `VERIFIED`（本轮均不满足）：

1. 指定真机/工具已安装且可达（ExifTool、验标 CLI、GPU+torch、真 alpha 源、XMP/音轨写入栈、真实告警通道、真实 LIVE 环境），并通过 `scripts/verify_real_env.py`。
2. Go-condition #0 签核完成（R-1 知情接受 + AI 双层标识范围 + 平台侧主动声明归属），整体状态离开 **No-Go**。
3. 对该真实环境执行 `pytest -m real_verify` 得到**非 skip** 的真实结果并归档证据；在此之前的行为是 `skip`，**不计为通过**。

## 本轮确实已验证的部分（对照，避免混淆）

- 标签顺序 / 字段完整性 / 非 xmp carrier 拒绝 / 静态 T-13 护栏 / 合同结构 / 幂等与状态机 / 壳转发与 React 静态服务 / 启动门禁 fail-loud / 值不外泄 —— 均由真实单元测试与静态护栏覆盖。
- **真实元数据写入与转码后 read-back**、GPU 性能真值、OBS 真连、LIVE 指标与告警外发仍为上述 OPEN 项。
- `pytest` 对 `real_verify` 显式 skip；guard/unit/contract/integration 门禁不消费这些 OPEN 行。
