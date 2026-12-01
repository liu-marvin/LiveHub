# 系统 A / B 技术架构设计与任务拆分（V2.0 实施版）

> 版本：V2.0-IMPL **V1.2**｜日期：2026-11-27
> V1.2 变更（2026-11-27 傍晚）：① **目录名全部改为英文、不含中文**——`content_factory/`（内容工厂）、`broadcast_director/`（播出导演），中文仅保留在注释/文档/UI 文案；撤销 V1.1 的中文包名方案，§2.1.1 已重写，Unicode 包路径风险消失、无需 S0 再决策；② 按用户裁决「个人使用、永不涉及商业」**取消许可证筛选门槛**，重做 §1.9 GitHub 选型，此前仅因协议被排除的项目重新纳入评估并给出可直接复用清单；③ 技术栈表、任务拆分与风险表同步更新。
> V1.1 变更（2026-11-27 下午，已被 V1.2 取代）：① 英文目录名短暂改为中文包名（**已撤销**）；② 新增 **§1.9 GitHub 开源方案调研（内容工厂）**，浏览器 + GitHub API 当日实证；③ 新增任务 **S3.2.c**、风险 **T-10 / T-11 / T-12**。
> 上游基线：`系统AB_设计基线V2_全无人预设切片直播.md`（21 章，唯一现行产品/系统基线）
> 本文定位：**实施级技术架构**——回答「用什么技术栈、代码怎么放、模块边界怎么划、任务怎么拆到可直接开工」。不推翻 V2.0 任何裁决，只做工程落地展开。
> 事实来源：`dh_lab/` 22 个源文件（5,292 行）、`.venv` 20 个 dist-info 的 METADATA、7 份基线文档、评审报告 §2 现成方案清单、V2.0 §3/§15/§16。**全部经本地实证核查，非凭印象。**
> **状态：设计与任务拆分已定稿，未编写任何代码、未执行任何开发。** 严格遵守「审核通过后才进入开发」的约束。

---

## 0. 事实基线与三问速答

### 0.1 本文回答的两个问题

| # | 问题 | 结论 |
|---|---|---|
| 1 | 这一套服务中所有的代码实现都是自研吗？没有使用到 GitHub 中的开源方案？ | **不是。自研的只是「业务编排层」，底层能力几乎全是开源件。** 实证：22 个自研 `.py`（5,292 行）全部是纯 Python 标准库 + 6 个第三方库调用；底层 HTTP 框架、WS 客户端、编码器、事件采集、OBS 控制协议、SQLite、TTS/渲染模型、进程守护、告警聚合、定时调度**全部来自 GitHub 开源项目**，且 `dyhub_adapter.py` 第 5 行直接写着 GitHub 仓库地址。详见 §1。 |
| 2 | 出一套完整的技术架构设计 & 任务拆分 | 本文 §2–§6 为技术架构（仓库结构、运行时、数据、接口、关键机制），§7 为任务拆分（阶段 → 任务 → 文件级子任务 → 依赖 → 验收 → Sprint 排布）。 |

### 0.2 一句话定性

> **这套系统从来没有"全自研"，恰恰相反：它的选型思路就是「现成轮子优先、只写业务胶水」。**
> 自研的 5,292 行代码里，没有一行在重写 HTTP 服务器、WebSocket 协议栈、视频编码器、弹幕解码或推理模型——它们只做四件事：**定义契约、编排流程、执行业务规则、串接外部件**。

### 0.3 但有三处「现成轮子没用满」必须如实指出

| # | 实证发现 | 影响 | 归属任务 |
|---|---|---|---|
| G-1 | `obs_director.py::ObsV5Client._req()` 注释原文：「真连时走 obs-websocket v5 Hello/Identified 握手，这里**保留接口位**，实装只需补 op=6 封包」；`dry_run=True` 为默认值，`_req()` 真连时 `return None`。即 **OBS 控制当前只能 dry-run，不能真连** | 现成开源库 `obsws-python`（GitHub，MIT）已实现完整 v5 握手 + 鉴权，这里却半自研且未完工；是本文最实的一处「该用没用」 | S3.3 / S5.2 前置 |
| G-2 | `bench_payload_flashhead.py` / `bench_payload_mingtts.py` 两处 TODO 仍是占位卷积；`torch` **未安装**在 `.venv`，脚本当前无法执行 | V2.0 §S6.1 已列为 P0 门禁，但压测真数仍为零；`≥200 条/晚` 尚是推算 | S6.1 |
| G-3 | V2.0 新增的 `APScheduler` / `supervisord` / `launchd` / `healthchecks.io` / `Alertmanager` / `pydantic-settings` **在 `.venv` 中均未安装** | 属「设计已定、依赖未落地」，不是缺陷，但 S7/S10 开工前必须补依赖清单 | S0.2 / S1.1 |

> 另需澄清一处易误判：`sqlite3` 是 **Python 3.13 标准库内置**（本机实测 3.50.4），不是 site-packages 包，也不需要从 GitHub 装。

### 0.4 当前代码库是 V1 原型，不是 V2.0 实现

`dh_lab/` 是「真人可接管 + 在线生成」母题下的原型，与 V2.0「全无人 + 100% 预设切片」并不等价。`api_renderer.py`、`render_backend.py` 三模式、`scene_compositor.py` 的 chroma 路线、`obs_director.py` 的 `human_scene` 等在 V2.0 下均属删除/缩编范围。**§2.3 给出逐文件处置映射**，这是任务拆分的真实起点——多数任务标注为「改造」而非「新建」，正是 V2.0 工作量重估（85–107 人天，净降仅 15–20%）的成因。

### 0.5 V1.2 两项用户裁决（本版生效）

| # | 裁决 | 落地 |
|---|---|---|
| 1 | **目录名必须是英文、不含中文** | `src/content_factory/`（内容工厂）、`src/broadcast_director/`（播出导演）；中文只留在注释/文档/UI 文案。V1.1 的中文包名方案撤销，§2.1.1 的 Unicode 路径风险与 S0 决策项一并注销 |
| 2 | **GitHub 找项目不用关心协议**（个人使用、永不涉及商业），找到可用轮子直接用 | 许可证从「筛选器」降级为「备注字段」；§1.6 排除项重审、§1.9 重做选型、**§1.9.6 给出 10 个直接采用的轮子及落地任务**；T-5 许可证风险注销 |

> 注意：放宽许可证后，**多数此前被排除的项目仍不采用**——理由换成了架构冲突（P-8 在线生成永久排除 / U-4 零生成式模型）或工程质量，与许可无关。真正因此解锁的是国标隐式标识实现链与弹幕归一化层。

---

## 1. 自研 vs 开源：技术栈全景（问题 1 完整答案）

### 1.1 四类来源划分

| 类别 | 含义 | 数量 | 是否 GitHub 开源 |
|---|---|---|---|
| A | 已 pip 安装并真实 import 的开源库 | 20 个发行包（其中 6 个被自研代码直接 import） | 是 |
| B | 外部开源二进制 / 协议 / 服务（subprocess / WS / HTTP 调用） | ffmpeg+ffprobe、OBS+obs-websocket v5、DyHub、LiveTap、SQLite 标准库 | 是 |
| C | 离线推理模型 / 服务（A 侧生产用） | FlashHead、Ming-3.0-TTS、RMBG-2.0/BiRefNet、faster-whisper/sherpa-onnx | 是（部分按秒计费的商用 API 除外） |
| D | V2.0 新增现成件（设计已定、未安装） | supervisord/launchd、healthchecks.io、Alertmanager、APScheduler、pydantic-settings、litestream（评估未采用） | 是 |
| — | **自研业务胶水层** | 22 个 `.py` / 5,292 行 | 否，且只占能力面很小一部分 |

### 1.2 A 类：已安装开源库（版本与许可证读自 METADATA）

| 包 | 版本 | 许可证 | 用途 | 被哪些自研文件 import |
|---|---|---|---|---|
| fastapi | 0.165.0 | MIT | HTTP API / 路由 / 参数校验 | broadcast_console、content_console、trigger_workbench |
| starlette | 1.10.0 | BSD-3-Clause | FastAPI 底层 ASGI | （间接） |
| uvicorn | 0.54.0 | BSD-3-Clause | ASGI 服务器 | trigger_workbench、content_console、broadcast_console |
| pydantic / pydantic_core | 2.14.4 / 2.50.5 | MIT | 契约与请求模型校验 | （经 FastAPI） |
| requests | 2.34.2 | Apache-2.0 | 事件 POST / 厂商 API | dyhub_adapter |
| urllib3 / certifi / charset-normalizer / idna | 2.8.0 等 | MIT / MPL-2.0 / MIT / BSD-3 | requests 依赖链 | （间接） |
| websocket-client | 1.9.2 | Apache-2.0 | 订阅 DyHub WS、连 OBS WS | dyhub_adapter、obs_director |
| anyio / h11 / click | 4.16.0 / 0.16.0 / 8.5.1 | MIT / MIT / BSD-3 | ASGI/HTTP/CLI 依赖链 | （间接） |
| opentelemetry-api | 1.45.2 | Apache-2.0 | FastAPI 可观测埋点接口 | （间接） |
| annotated-doc / annotated-types / typing_extensions / typing_inspection | — | MIT / MIT / PSF-2.0 / MIT | 类型系统依赖链 | （间接） |
| pip | 25.3 | MIT | 包管理 | — |

> 说明：20 个包中 **19 个为运行/类型/依赖链**，仅 1 个是工具类。许可证栏自 V1.2 起**仅作事实记录，不再作为选型或放行门槛**（用户裁决：个人使用、永不涉及商业）。`pip-licenses` 仍跑一次，用于冻结依赖版本清单，不作合规门禁。

### 1.3 B 类：外部开源二进制 / 协议 / 服务

| 组件 | 来源 | 许可 / 约束 | 集成方式 | 实证证据 | 省掉的自研 |
|---|---|---|---|---|---|
| **ffmpeg / ffprobe** | ffmpeg.org（GitHub mirror） | LGPL-2.1+ / GPL（取决于编译选项） | `subprocess.run(["ffmpeg", ...])` | 本机 `/opt/homebrew/bin/ffmpeg` 已装；`clip_factory.py:123-143` 真调用（含 `loudnorm=I=-16:TP=-1.5:LRA=11`、`blackdetect`）；`content_factory.py:182` 编码基线 | 转码、alpha 切片、过场片、黑帧/静音检测、响度归一化 |
| **OBS + obs-websocket v5** | obsproject/obs-websocket（GitHub） | OBS GPL-2.0（事实记录）；通过 WS 协议调用，不链接二进制 | WS 4455，JSON-RPC | `obs_director.py:42` 常量「逐字来自官方 protocol.md」；`SetCurrentProgramScene` 等 v5 请求 | 双缓冲、Scene 切换、音量/图层控制、7 层场景 |
| **DyHub** | `ymstar/dyhub`（GitHub） | MIT（事实记录） | WS 8757 → 适配器 → POST 8765 | `dyhub_adapter.py:5` 注释直接写仓库 URL；`:159` `websocket.create_connection`；`:187` `requests.post` | protobuf 解码、事件归一化、礼物连击合并、三通道分发 |
| **LiveTap**（备胎） | `Vz7797/LiveTap`（GitHub） | MIT（事实记录） | HTTP `/v1` + WS | 基线 PRD 已评估；V2.0 §S8.1 主备 | 断线补拉、背压 |
| **SQLite (WAL)** | sqlite.org / CPython 标准库 `sqlite3` | 公有领域 | Python 内置，无额外安装 | 实测 `sqlite3.sqlite_version = 3.50.4`；V2.0 §8 定为 21 表持久化 | 自研存储引擎 |
| **Chroma Key / PIL / cv2 / numpy / Redis** | — | — | **均非真实依赖** | `scene_compositor.py`/`alpha_compositor.py` 里的 Chroma 只是方案文字描述；`context_policy.py:36` Redis 只是注释「生产环境建议换成 Redis」；numpy/PIL/cv2 未安装也未 import | 无（不构成轮子，勿误算） |

> **V1.2 口径**：许可证不再作为筛选条件；下表约束统一改为「subprocess / 网络协议调用，不链接、不修改、不分发二进制」的**集成方式记录**，而非法律判断。

### 1.4 C 类：离线推理模型 / 服务（A 侧生产链）

| 能力 | 方案 | 来源 / 许可 | 当前落地状态 |
|---|---|---|---|
| 数字人渲染 | SoulX-FlashHead | `Soul-AILab/SoulX-FlashHead`（GitHub）；Lite 的 LTX VAE 模型卡为 Open-RAIL-M（用途限制如实记录，**不作门禁**） | 压测脚手架；`bench_payload_flashhead.py` 两处 TODO 未闭环、`torch` 未安装 |
| 中文 TTS | Ming-3.0-TTS / CosyVoice2 | `inclusionAI/Ming-3.0-tts`（GitHub，MIT）；CosyVoice2 需查模型卡 | 同上，`bench_payload_mingtts.py` 占位 |
| 离线抠像产 alpha | RMBG-2.0 / BiRefNet | 各自模型卡 | 设计层选型，未落地 |
| 多音字回译校验 | faster-whisper / sherpa-onnx | MIT / Apache-2.0 | 设计层选型，未落地 |
| 商用渲染 API（备选） | Vidu S2 / 可灵 V3 Omni / HeyGen | 按秒计费，需官方授权 | V2.0 已删除 B 侧实时调用，**仅 A 侧离线可用** |

> V2.0 的重要收敛：这些模型**只在 A 侧离线批量产切片时使用**，B 侧（Mac M3 决策层）零 AI 推理、零 GPU。这使 C 类全部退到生产窗口，不再占用 7×24 播出资源。

### 1.5 D 类：V2.0 新增现成件（设计已定，未安装）

| 组件 | 来源 | 许可 | 用途 | 落地状态 |
|---|---|---|---|---|
| supervisord（Linux）/ launchd（Mac） | GitHub / macOS 内置 | MIT / 系统自带 | 六进程崩溃拉起 + 开机自启 | V2.0 §S7.1；`.venv` 无、系统未配 |
| healthchecks.io | GitHub（可自托管） | BSD-3 / SaaS | 死人开关：探针自身存活，断网时靠「心跳消失」判定 | V2.0 §S7.2；未配 |
| Alertmanager | prometheus/alertmanager（GitHub） | Apache-2.0 | grouping / inhibition / route 聚合抑制静默 | V2.0 §S7.2；替代自研 `repeat_count`+游标+冷热分层 |
| APScheduler | agronholm/apscheduler（GitHub） | MIT | A 侧 `CronTrigger` 定时自动投产 | V2.0 §S10.2；未装 |
| pydantic-settings | pydantic/pydantic-settings（GitHub） | MIT | `.env` + KMS 密钥注入、不入库 | V2.0 §S12.1；未装 |
| litestream / `sqlite3 .backup` | benbjohnson/litestream（GitHub） | Apache-2.0 | 备份 | **用户裁决本期不做**（§20-15），仅评估 |

### 1.6 排除项重审（V1.2：许可不再是排除理由）

> 用户裁决「个人使用、永不涉及商业」后，V1.1 中**纯因许可证**被排除的项目全部重新评估。下表给出重审后的唯一有效排除理由（架构契合度 / 工程质量），许可证栏仅留作事实备注。

| 项目 | V1.1 排除理由（作废） | V1.2 重审结论 |
|---|---|---|
| `saermart/DouyinLiveWebFetcher`（1909★，2026-09-08 活跃） | 「仅学习研究，严禁商业谋利」、无 license | **纳入**：个人非商业场景恰与作者声明一致；抖音签名（`a_bogus`）维护到 2026-08，可作事件采集第三备胎与签名实现参考（§1.9.6 / S8.1.b） |
| `Rudrabha/Wav2Lip`（13291★） | 权重禁商用 | **纳入备选**：许可障碍消失，但技术较老；作 FlashHead 的轻量兜底后端，仍按 720 真规/显存门禁筛选 |
| `cyber-xiaoya/cyber-xiaoya-live`（1544★，AGPL，2026-11-16 活跃） | AGPL 传染 | **仍排除，但换理由**：Vidu 云渲染按秒计费 + LLM + 本机 TTS 实时生成，违反 **P-8 在线生成永久排除** 与 **U-4 零生成式模型**——是架构冲突，不是许可问题。其配套弹幕采集器单独纳入（§1.9.6） |
| `azure213231/DouYin-auto-live`（18★，无 license） | 无明确 license | **仍不采用，但换理由**：概念与本项目完全对口（无人直播 + 弹幕触发 OBS 快捷键），但实现是 Chrome 单窗口 + Selenium + Redis 脚本、2025-02 后停更，工程质量不足；仅作架构概念验证 |
| `remotion-dev/remotion`（75999★，2026-11-26 活跃） | 自定义商用许可 | **纳入评估**：许可障碍消失；代价是引入 Node/React 工具链，见 §1.9.3 |
| `feyzilim/clipfactory`（106★） | Elastic License 2.0 | **仍不整体引入，但换理由**：强依赖闭源 SaaS 违反 U-4、Docker 三件套与「单一壳+三库」叠加、停更；流水线设计继续参考 |
| `treeverse/lakeFS`（5594★） | 自定义许可 | **仍排除**：与单机单机 SQLite + 文件系统相比过重，属过度工程（非许可问题） |
| `mozi1924/openblive` | — | **维持排除**：B 站专用，抖音场景零复用（平台不匹配，与许可无关） |
| `SoulX-FlashHead Lite` | Open-RAIL-M 商用前须确认 | **维持主选**：模型卡的用途限制如实记录，不作门禁；真规压测门禁（S6）才是决定项 |

### 1.7 自研边界：5,292 行到底写了什么

| 自研类别 | 代表文件 | 为什么必须自研 |
|---|---|---|
| 契约与规格 | `content_contract.py`、`obs_director.py::UNIFIED_SPEC`、`resource_bundle.py` | 业务语义、字段版本、兼容矩阵，无通用件可替代 |
| 流程编排 | `content_factory.py`（八级 Job）、`clip_factory.py`、`job_orchestrator`（V2.0 新增） | 生产流程是本项目特有逻辑 |
| 业务规则 / 策略 | `context_policy.py`、`topic_engine.py`、`expression_variants.py`、`scenario.py`、`variable_template`（新增） | 选片优先级、意图映射、变量槽规则、合规词表 |
| 场景与调度决策 | `seamless_player.py`、`scene_compositor.py`、`alpha_compositor.py`、`render_backend.py` | 双缓冲、路线判定、后端抽象 |
| 控制台 / 适配器 | `broadcast_console.py`、`content_console.py`、`trigger_workbench.py`、`dyhub_adapter.py` | UI 壳、事件归一化、对外 glue |
| 压测脚手架 | `bench_gpu.py`、`bench_payload_*.py`、`mac_bench_ctl.py` | 本项目特有的真规门禁 |

> **结论**：自研的是「**业务规则 + 编排 + 契约**」，占代码行数 100%，占系统能力面约 20%；**底层能力 80% 由开源件提供**。评审报告 §0 早有同口径判断：「绝大部分现成轮子文档已经找全并集成」，真正该补的只有 SQLite、监控告警、密钥管理三样——V2.0 又补了 4 个现成件。

### 1.8 V1.2 起取消许可证门槛：S0 动作调整

| V1.1 动作 | V1.2 处置 |
|---|---|
| `pip-licenses --format=markdown` 生成 `THIRD_PARTY_NOTICES.md` | **保留但降级**：作为依赖版本与来源的资产清单，不作合规门禁 |
| 记录 ffmpeg / OBS「不链接、不分发二进制」的发行方式声明 | **保留**：属集成方式记录，非法律判断 |
| 对 FlashHead Lite Open-RAIL-M 与商用 API 授权形成书面确认 | **取消**：用户裁决永不涉及商业；模型卡用途限制只在 `gpu.txt` 如实记录 |
| 「商用前书面确认」类 Go 条件 | **删除**：不再进入 §8.2 开工检查单 |
| 隐式标识不得违反 ffmpeg 元数据处理约束 | **保留并强化**：见 §1.9.4 / T-13——真实冲突是「混剪去重清元数据」会抹掉国标标识 |

> 一句话：**许可证从「筛选器」降级为「备注字段」**。此后选型只看三件事：功能是否契合、能否直接集成、是否仍在维护。

---

### 1.9 GitHub 开源方案调研：内容工厂有没有可直接用的？（2026-11-27 浏览器实证）

> 方法：用浏览器打开 GitHub 搜索页 + 调 GitHub REST API 读取仓库元数据（star / 最近 push / 描述），并逐个打开候选仓库 README 核对真实能力。**全部为当日实查，非凭印象。**
> **V1.2 重审前提**：用户裁决「个人使用、永不涉及商业」，**许可证不再作为筛选条件**。因此本版把 V1.1 中仅因协议被排除的项目全部重新纳入，筛选只看三点：功能契合度、能否直接集成、是否仍在维护。结论有**一处被推翻**（§1.9.4 国标隐式标识从「必须自研」改为「现成件组合可解」），并新增**一处真实冲突**（§1.9.5 混剪去重会抹掉标识）。

#### 1.9.1 结论速览（V1.2 重审）

| 问题 | 答案 |
|---|---|
| 有没有「一模一样」的内容工厂？ | **仍然没有。** V2.0 的四条独特约束（100% 预设切片、每切片离线强制审核、不可变版本化资源包 + 单一 ACTIVE、日更自动投产且零生成式模型）无项目同时满足 |
| 有没有高度相似、可参考的？ | **从 2 个增至 5 个**：`feyzilim/clipfactory`、`andyhuo520/digital-human-koubo`、`ddean2009/MoneyPrinterPlus`（7390★ 批量混剪）、`l18259247697-oss/matrix-video`（组合防重复）、`azure213231/DouYin-auto-live`（无人直播概念完全对口） |
| 有没有可直接搬来用的？ | **整链路仍不能直接搬，但本版不再停在「参考」——有 10 个轮子决定直接采用**，覆盖国标标识、弹幕归一化、循环特征度量、模板渲染、渲染后端备选（§1.9.6 给出落地任务与替换关系） |
| 许可放开后最大的变化是什么？ | **国标隐式标识不再是自研缺口**：`cntc260` + `ExifTool` + `gtkit/aigc` + 验标工具可组合覆盖 WAV/MP3/MP4，自研只剩薄编排层（S3.2.c 从 1–2 人天降到约 0.5 人天） |
| 有没有新增风险？ | **有 1 个真实冲突**：`matrix-video` 的「多级去重」含**改 MD5 / 清元数据**，会把刚写入的国标隐式标识抹掉（§1.9.5 / T-13） |

#### 1.9.2 整链路候选重审（star / 最近 push 为 2026-11-27 API 实查）

| 项目 | star / push | 与内容工厂的匹配点 | V1.2 裁定 |
|---|---|---|---|
| **`feyzilim/clipfactory`** | 106 / 2026-08-23 | README 自称 **"Content factory (PRD-driven core)"**：`Topic + Template → Script → Voice → Scene plan → B-roll → Video JSON(validated) → Captions → FFmpeg render → QC`，且 **"Every artifact is versioned"**——与八级 Job、manifest 版本化、逐条 QC 逐环节对应；自带 Offline dry run 假 provider | **参考流水线，不整体引入**。许可障碍已消失，剩余硬点是：强依赖 OpenAI/ElevenLabs/fal.ai 等闭源 SaaS 违反 U-4、Docker 三件套与「单一壳+三库」叠加、停更且社区弱 |
| **`andyhuo520/digital-human-koubo`** | 2241 / 2026-10-31 | ≤15s 分段、whisper 回译 QC + 抽帧检查、语音统一含 **loudness normalisation**（呼应 `loudnorm`）、**Cost gate 先出第 1 段确认再批量**（呼应投产前审核门）、Remotion 模板 + 48 组件、**成片自带「内容由 AI 数字人演绎」标识** | **借鉴 QC / 分段 / 审核门 / 标识四段设计**。TypeScript + Agent Skill 形态、依赖 Renoise MCP/Grok 等商业 API，不是可嵌 Python 库 |
| **`ddean2009/MoneyPrinterPlus`** | 7390 / 2025-03-07 | **一键批量混剪、批量产出「大量不重复」短视频**；30+ 转场、本地素材选择（mp4/jpg/png）、本地 ChatTTS / faster-whisper、批量自动上传多平台 | **只取「批量混剪 + 任务编排」模块**，剔除 AI 生成与自动发布（后者违反 U-4 且本项目是直播不是投稿）。停更近 2 年，按源码裁剪而非依赖升级 |
| **`l18259247697-oss/matrix-video`** | 13 / 2026-06-14 | `开头 + 展示快切 + 随机 N 段中部(乱序) + 结尾(CTA)` 组合批量产出**互不雷同**竖屏视频；**按「相似度上限」约束组合差异 + 出批内相似度报告**；命令行 `python3 src/matrix_gen.py 10 input output`；FastAPI + ffmpeg + librosa | **直接采用其「组合配方 + 相似度报告」用于 S11 循环特征验收**（§1.9.6）。⚠️ 其多级去重含「改 MD5 / 清元数据」，**必须禁用**——见 §1.9.5 |
| **`azure213231/DouYin-auto-live`** | 18 / 2025-02-19 | **概念完全对口**：本项目自述「抖音无人直播，通过监测弹幕，触发 OBS 快捷键」；含关键词→按键映射、点赞阈值触发、定时随机弹幕、按日期落弹幕日志 | **概念验证，不采用代码**。实现是 Chrome 单窗口 + Selenium + Redis 脚本、需 PyCharm 窗口模式，工程可靠性不足；但它反证了「弹幕→选片→OBS」这条架构在开源界已有同类实现 |
| `cyber-xiaoya/cyber-xiaoya-live` | 1544 / 2026-11-16 | 舞台页 + FastAPI 桥 :8795 + 弹幕→动作指令→数字人执行；**Mac 分支**支持 MLX / `say` / edge-tts / siliconflow；ffmpeg 必需 | **仍排除，理由换成架构**：Vidu 云渲染按 1 积分/秒 + LLM 生成话术 + 本机 TTS，是实时生成链路，违反 P-8 与 U-4。但其**配套弹幕采集器直接采用**（下条） |
| `cyber-xiaoya/cyber-xiaoya-danmaku` | 100 / 2026-11-12 | 抖音/B站/YouTube/视频号四平台统一采集；`reader.py` 已实现**昵称缩写、敏感词丢弃、去重、连击礼物合并、VIP 插队、节流**，输出 `POST /api/danmaku` JSON；仅依赖 `requests`/`websockets` | **直接采用归一化层**（§1.9.6 / S8.1.b），省掉 B 侧自研去重与节流 |
| `lipku/LiveTalking` / `OpenAvatarChat` / `yakami129/VirtualWife` | 11348 / 3908 / 2945 | 数字人整链路工程成熟 | **维持排除**：均为实时交互 + 在线 LLM/TTS，与 P-8 冲突（与许可无关） |

#### 1.9.3 按环节拆开：现成件覆盖度

| 内容工厂环节 | 现成开源方案（star / 最近 push，2026-11-27 实查） | V1.2 处置 |
|---|---|---|
| 话术模板 × 变量槽扩容 | **无对应通用件**（业务特有） | 自研 `expansion_matrix.py`，U-4 零生成式模型不变 |
| 中文 TTS | `QwenAudio/CosyVoice` 24530、`inclusionAI/Ming-3.0-tts` 655、`myshell-ai/MeloTTS` 7730、`k2-fsa/sherpa-onnx` 16268 | 基线已选 Ming-3.0-TTS / CosyVoice2，保持 |
| 数字人渲染 | `Soul-AILab/SoulX-FlashHead` 1249 / 11-26；`TMElyralab/MuseTalk` 7056 / 11-19；`antgroup/echomimic` 4339 / 11-17；`bytedance/LatentSync` 6334 / 06-20；`Rudrabha/Wav2Lip` 13291 / 2025-06-22；`OpenTalker/SadTalker` 14226 / 2024-06 | **主选 FlashHead 不变**；许可放开后 Wav2Lip / EchoMimic / MuseTalk 全部可作备选，但统一按 S6 的 720 真规 + 显存门禁筛选，不因 star 高就换 |
| 编码 / alpha / 过场 / 黑帧 / 响度 | ffmpeg + ffprobe（外部二进制） | 已真调用，保留 |
| 模板化剪辑 / 批量渲染 | `Zulko/moviepy` 15218 / 08-26；`remotion-dev/remotion` 75999 / 11-26；`midrender/revideo` 4246 / 07-15；`kkroening/ffmpeg-python` 11023 / 2024-08（停更） | **MoviePy 直接采用**（Python 原生）；Remotion 许可障碍消失、可评估但需引入 Node/React 工具链，列 P2；`ffmpeg-python` 停更且 `dh_lab` 已直接 subprocess 调 ffmpeg，不引入 |
| 批量混剪 / 组合防重复 | `ddean2009/MoneyPrinterPlus` 7390 / 2025-03；`l18259247697-oss/matrix-video` 13 / 2026-06 | **采用 matrix-video 的相似度报告**；MoneyPrinterPlus 只参考批量任务编排（§1.9.6） |
| 事件采集 / 归一化 | `ymstar/dyhub` 66 / 11-25（主）；`Vz7797/LiveTap`（备）；`saermart/DouyinLiveWebFetcher` 1909 / 09-08；`jwwsjlm/douyinLive` 567 / 10-23（Go，ws 1089）；`cyber-xiaoya/cyber-xiaoya-danmaku` 100 / 11-12 | **新增第三备胎 + 复用归一化层**（§1.9.6 / S8.1.b）；`DouyinLiveWebFetcher` 作者声明「严禁商业谋利」，个人非商业场景正好符合 |
| ASR 回译 QC | `SYSTRAN/faster-whisper` 27048、`k2-fsa/sherpa-onnx` 16268 | 基线已评估，未落地 |
| 八级 Job 编排 / 断点续跑 | `PrefectHQ/prefect` 24251、`dagster-io/dagster` 16478、`APScheduler` | **维持 APScheduler**：八级 Job 是线性状态机而非 DAG，引入重编排器属过度工程（与许可无关） |
| 不可变资产版本 / 哈希校验 | `treeverse/dvc` 16002 / 11-24；`treeverse/lakeFS` 5594 / 11-26 | DVC 可评估（对应 bundle + CHECKSUMS）；lakeFS 对单机过重，**维持排除** |
| **AI 隐式标识（国标）** | `OPN48/cntc260`（Python，附录 E 七要素）、`gtkit/aigc`（Go，WAV/MP3）、`ExifTool/exiftool` 5324 / 11-16（**MP4 XMP uuid box**）、`feely0208/dsh-ai-label-stamp` + `dsh-ai-label-verify`、`AIPlayerDayu/aigc-tag-tool` 7、`feely0208/dsh-cn-ai-labeling` 1 | **V1.1「必须自研」结论作废——现成件组合可解**，详见 §1.9.4；`contentauth/c2pa-python` 110 / 11-25 仅作国际分发补充 |

> 实证附带发现：`FunAudioLLM/CosyVoice` 已迁至 `QwenAudio/CosyVoice`、`iterative/dvc` 已迁至 `treeverse/dvc`（本次 API 实查 16002★、11-24 活跃）、`RVC-Project/GPT-SoVITS` 当前 404。基线文档中的旧链接需在 S0 复核更新（T-11）。

#### 1.9.4 结论推翻：国标隐式标识不需要自研，现成件组合可解

**V1.1 的误判**：当时只搜了 `GB 45438`（14 个仓库，多为检测/去除小工具），得出「视频侧无成熟开源写入库、必须自研」的结论。**V1.2 放宽关键词后证实该结论不成立**——不是没有实现，而是实现分散在「字段规范」「容器写入」「验标」三层，没有单一 turnkey 库。

| 层 | 现成件 | 实证能力 | 覆盖 |
|---|---|---|---|
| 字段规范 / 校验 | **`OPN48/cntc260`**（Python，`pip install cntc260`） | `GBxmp` 写入附录 E 七要素：`Label` / `ContentProducer` / `ProduceID` / `ReservedCode1` / `ContentPropagator` / `PropagateID` / `ReservedCode2`；`Label` 取值 1/2/3，**与 V2.0 S3.2.c 要求的字段逐字一致**；基于 `python-xmp-toolkit` + `exempi` 写 XMP | 字段构造与取值规范 |
| 音频容器写入 | **`gtkit/aigc`**（Go，v1.1.0） | WAV 写 RIFF `AIGC` chunk（同时写 `LIST/INFO` 降险）、MP3 写 ID3v2.4 `TXXX`；附录 E j) 强制字符集校验、`ErrAlreadyLabeled` 重复打标保护；显式标识可拼摩斯提示音；纯 Go 零外部进程 | 音频轨（切片自带音轨可单独打标） |
| **视频容器写入** | **`ExifTool/exiftool`**（5324★，2026-11-16 活跃） | 官方 QuickTime TagNames 原文：**「When writing video files, ExifTool creates both QuickTime and XMP tags by default」**，且 `'uuid'` atom 对应 XMP → **MP4/MOV 可用 uuid box 承载国标 XMP 字段** | **V1.1 判定为空白的那一环，实际有现成件** |
| 验标 / 回归 | `feely0208/dsh-ai-label-verify`（npm）、`AIPlayerDayu/aigc-tag-tool`（Python，图片/视频 AIGC 标识检测）、ExifTool 读回 | 按附录 E 校验 AIGC 关键词 + 五要素；支持 HTML 报告、只读本机不联网 | 逐条 QC 与转码后核验 |
| 文档/图片侧补充 | `feely0208/dsh-ai-label-stamp`（docx/png/txt/md 打标）、`gtkit/aigc` | 与验标端闭环 | 非切片类产物 |
| 合规自检规则 | **`feely0208/dsh-cn-ai-labeling`**（DSH 插件，5 条规则） | 规则来自官方原文：`AILABEL-NO-DISCLOSURE` / `MISSING-TEXT` / `NO-REVIEW` / `NO-IMPLICIT-META` / `VAGUE-GENERATED`；带 when 守卫，不适用≠通过 | S0 自检，替代人工逐条核对 |

**由此产生的三处设计修正**：

1. **S3.2.c 降级**：从「写视频侧 chunk + 水印评估，1–2 人天全自研」改为「**薄编排层，约 0.5 人天**」——用 `cntc260` 生成/校验七要素 → 调 ExifTool 写 MP4 XMP → 音频轨交给 `gtkit/aigc` → 验标工具做逐条 QC 与转码后回归。C2PA（`contentauth/c2pa-python`）仍只作国际分发补充，**不能替代国标**（C2PA 由 CA 背书、字段不同）。
2. **数字水印口径需澄清**：V1.1 据解读写「国标鼓励数字水印」；本次 `dsh-cn-ai-labeling` 对标准原文的整理指出**附录 A.2 明确数字水印「不做要求」、附录 E 才是唯一规范性附录**。两者口径不一，**S0 由法务复核标准原文**；工程侧按「元数据隐式标识为必做、数字水印为可选增强」实现，**不把水印写进 Go 条件**。
3. **真正的风险不是「没轮子」，而是「元数据会丢」**：转码、混剪、去重都可能抹掉文件元数据。因此打标必须是**打包流水线最后一步**，且 `bundle_builder` 的 CHECKSUMS 与 B 侧导入复核都要包含「验标通过」判据。这直接引出 §1.9.5 的冲突。

> 保留 V1.1 的正确部分：GB 45438-2025 的隐式标识是**纯文本 JSON/XMP 字段**，由编码自证、无需 CA；C2PA 不能当作国标交付物。Go 条件第 0 条的判据仍改为「符合 GB 45438-2025」。

#### 1.9.5 新增真实冲突：混剪「清元数据」会抹掉国标标识

`l18259247697-oss/matrix-video` 的 README 明确把多级去重列为卖点：**变速 / 轻微缩放 / 极轻调色 + 改 MD5 / 清元数据**，用于产出「互不雷同」的短视频。这与 V2.0 的两条硬约束正面相撞：

- 国标隐式标识**就写在文件元数据里**，「清元数据」= 把刚打上的 AIGC 标识删掉，切片变成未标识内容；
- 「改 MD5 / 清元数据」正是平台判定「规避录播检测」的典型信号，而 V2.0 已把真实感策略重新定性为**平台判定风险项**（R-1）。

**裁定**：直接采用该项目的**「组合配方 + 批内相似度报告」做循环特征质量度量**，但**禁用其 `清元数据` / `改 MD5` 步骤**；流水线顺序固定为 `组合渲染 → 转码 → 国标打标（最后一步）→ 验标 → CHECKSUMS → 打包`，并加一条 CI 静态护栏：任何在打标之后调用 `ffmpeg -map_metadata -1` 或等价清元数据操作即 FAIL。已记为风险 **T-13**、任务 **S11.2.b**。

#### 1.9.6 V1.2 决定「直接使用」的轮子清单（落地到任务）

| # | 轮子 | 落地位置 | 替换掉的自研 | 集成方式 | 验收 |
|---|---|---|---|---|---|
| 1 | `OPN48/cntc260` | S3.2.c `src/content_factory/implicit_label.py` | 自研附录 E 七要素构造/校验 | `pip install cntc260` + `python-xmp-toolkit`/`exempi` | 字段抽样 100% 合规、`Label=1` |
| 2 | `ExifTool/exiftool` | S3.2.c MP4 容器写入 | 自研 MP4 atom 写入层 | `subprocess` 写 XMP `uuid` box | 转码后 read-back 仍可核验 |
| 3 | `gtkit/aigc` | S3.2.c 音频轨 | 自研 WAV/MP3 AIGC chunk | Go 库或独立 CLI | `ErrAlreadyLabeled` 重复打标保护生效 |
| 4 | `dsh-ai-label-verify` + `aigc-tag-tool` | **S3.2.d（新增）** 验标回归 | 自研验标脚本 | npm CLI / Python 工具，出 HTML 报告 | 100% 切片验标通过 |
| 5 | `dsh-cn-ai-labeling` | S0 合规自检 | 人工逐条核对 | `dsh-ai-labeling --root` | 报告无高危项 |
| 6 | `cyber-xiaoya-danmaku::reader.py` | **S8.1.b（新增）** `src/broadcast_director/event_adapter.py` | 自研昵称清洗 / 去重 / 礼物连击合并 / 节流 | 复用归一化层，输出映射为 `/event` 契约 | 100 次重放零重复、四平台事件可解析 |
| 7 | `DouyinLiveWebFetcher` + `jwwsjlm/douyinLive` | S8.1.b 第三备胎 | 自研抖音签名适配 | 本地 ws 1089，参考 `a_bogus` 实现 | 主→备→第三源切换无丢事件 |
| 8 | `matrix-video::matrix_gen.py` | **S11.2.b（新增）** 循环特征度量 | 自研相似度抽样脚本 | 只取配方组合 + 批内相似度报告，**禁用清元数据/改 MD5** | 相似度上限约束生效、标识未丢失 |
| 9 | `Zulko/moviepy` | S10.1 模板合成（可选） | 手写 ffmpeg `filter_complex` 拼装 | `pip install moviepy` | 模板渲染可复现 |
| 10 | `Wav2Lip` / `EchoMimic` / `MuseTalk` | S6 渲染后端备选池 | 无备选 | 按 720 真规门禁 A/B 实测 | 主选 FlashHead 不变，备选可用 |

> 说明：`feyzilim/clipfactory`、`MoneyPrinterPlus`、`Remotion`、`DVC`、`C2PA` 仍为**参考/可选**，不进「直接使用」清单——它们的排除理由（依赖闭源 SaaS / 引入重工具链 / 单机过重 / 非国标）与许可证无关，V1.2 不放宽。

#### 1.9.7 对 V2.0 的影响清单（不推翻既有裁决）

| 项 | V1.2 处置 |
|---|---|
| U-4「全规则化扩容、零生成式模型」 | **不改**。整链路候选因依赖 LLM/SaaS 仍不引入 |
| P-8「在线生成永久排除」 | **不改**。赛博小雅 / LiveTalking / VirtualWife 等实时方案仍排除，理由换成架构冲突 |
| APScheduler 选型 | **不改**。不引入 Prefect / Dagster |
| 双层 AI 标识 P0 硬门禁 | **不改**，但实现路径从自研改为现成件组合；Go 条件第 0 条判据为「符合 GB 45438-2025」 |
| 数字水印 | 从「可行性评估」降为**可选增强**，S0 法务复核标准原文后定，不进 Go 条件 |
| 任务变更 | **S3.2.c 降级**（0.5 人天）、新增 **S3.2.d / S8.1.b / S11.2.b** |
| 风险变更 | **T-5 许可证风险注销**、**T-10 改为「现成件组合的验标完整性」**、**T-12 中文目录风险注销**、新增 **T-13**（清元数据冲突）、**T-14**（小众 0★ 工具的维护风险） |
| 工作量 | S3 因采用现成件净减约 1 人天；新增三条任务约 +2 人天；**总量维持 85–107 人天区间不变**（在折减缓冲内吸收） |

---

## 2. 代码仓库结构与模块边界

### 2.1 目标目录树（V2.0 实施布局）

```
repo/
├── pyproject.toml                  # 统一构建/依赖/工具配置
├── requirements/
│   ├── base.txt                    # 标准库外最小集：pydantic、pydantic-settings
│   ├── web.txt                     # fastapi、uvicorn、starlette、websocket-client、requests
│   ├── worker.txt                  # APScheduler、ffmpeg（外部二进制，仅声明校验）
│   ├── gpu.txt                     # torch + FlashHead/Ming TTS（**仅 A 侧 GPU 机，隔离安装**）
│   └── dev.txt                     # pytest、ruff、pip-licenses、mypy
├── THIRD_PARTY_NOTICES.md          # S0 生成，许可证冻结
├── config/
│   ├── unified_spec.yaml           # 25fps / loudnorm / 两 profile / 隐式标识字段
│   ├── intent_taxonomy.json        # 意图→关键词唯一映射源
│   ├── compliance_lexicon.json     # 广告法词库 / 敏感话题 / 商品数字
│   ├── ref_data_registry.json      # 资产版本注册表 + 话术模板/变量槽词表
│   ├── policy_config.yaml          # 参数层（热更新，不含运行时状态）
│   └── rules.example.json          # 覆盖层（只读区由 ComplianceGate 锁）
├── src/
│   ├── shared_core/                # 【源码级共享】不依赖 A / B
│   │   ├── unified_spec.py
│   │   ├── content_contract.py     # v2 schema + 兼容矩阵 + validator registry
│   │   ├── ref_data_registry.py
│   │   ├── media_compositor.py     # scene_compositor + alpha_compositor 合并后的唯一实现
│   │   ├── topic_engine.py         # 仅保留 L1/L2，删 L3 LLM
│   │   ├── variable_template.py    # 变量槽填充唯一实现（规则化扩容核心）
│   │   ├── render_backend.py       # 收敛为 A 侧单一 batch 后端
│   │   ├── dispatch_index.py       # 五索引 / 版本指针 / read-copy-verify / 回滚
│   │   ├── manifest.py             # 含每切片审核标记 + 隐式标识标记
│   │   ├── compliance_guard.py     # 仅 compliance_check() 离线逐切片审核
│   │   └── policy_config.py
│   ├── content_factory/            # 内容工厂：离线生产预设切片，进程 8767
│   │   ├── job_orchestrator.py     # 八级 Job / 断点续跑 / 幂等
│   │   ├── production_scheduler.py # APScheduler 定时自动投产
│   │   ├── expansion_matrix.py     # 模板 × 变量槽 × 表达变体（纯函数）
│   │   ├── bundle_builder.py       # 不可变目录 / CHECKSUMS / 流水线编排
│   │   ├── implicit_label.py       # 薄编排：cntc260 + ExifTool + gtkit/aigc + 验标
│   │   ├── bench_gate.py
│   │   ├── cost_ledger.py / license_ledger.py / inventory_turnover.py
│   │   └── api.py                  # 该包内不再用 a/b 前缀自标身份
│   ├── broadcast_director/         # 播出导演：只读选片调度，进程 8766
│   │   ├── event_adapter.py        # DyHub/LiveTap/第三备胎 + 复用 danmaku reader 归一化
│   │   ├── context_policy.py       # 五索引组合选片 + 序列打散
│   │   ├── scheduler.py            # 优先级队列 / 双缓冲
│   │   ├── compliance_gate.py      # 紧急制动闸门（独占 OBS 停止权）
│   │   ├── obs_client.py           # 【改用 obsws-python，替换半自研 ObsV5Client】
│   │   ├── safe_scene.py           # 含 AI 标识的安全态画面源
│   │   └── api.py
│   ├── console/                    # 单一壳 8765
│   │   ├── shell.py                # /api 前缀路由 + 最长前缀优先转发
│   │   └── pages/                  # 两 profile + 紧急制动顶栏 + env 审计筛选
│   └── infra/                      # 独立进程，不依赖 B-core / 壳
│       ├── monitor.py              # 四类业务探针（健康/业务/合规/切换失败）
│       ├── alerter.py              # 薄封装：Alertmanager + healthchecks.io
│       ├── db.py                   # SQLite 三库连接 / PRAGMA / 迁移器
│       ├── timebase.py             # monotonic_ns / time_ns 分离 + audit_id 时序
│       └── idem.py                 # 五类幂等键统一登记
├── deploy/
│   ├── supervisord.conf / launchd/*.plist
│   ├── alertmanager.yml
│   ├── healthchecks.env.example
│   └── runbook.md                  # 值班排班、平台侧 AI 声明、断网处置
├── migrations/                     # 幂等 DDL 迁移，仅 DRY-RUN 窗口执行
│   └── 001_init.sql → 21 表 + schema_version
├── bundles/                        # 不可变版本目录 + 单一 active_bundle.json
├── vendor/                         # V1.2 现成轮子源码快照（锁版本，防上游停更/失效）
│   ├── danmaku_reader/             # cyber-xiaoya-danmaku::reader.py 归一化层
│   ├── matrix_gen/                 # matrix-video 组合配方 + 相似度报告（已禁用清元数据）
│   └── label_tools/                # cntc260 / dsh-ai-label-verify / aigc-tag-tool
├── tests/
│   ├── unit/ contract/ integration/ fault_injection/ perf/ label_verify/ similarity_report/
│   └── fixtures/
└── scripts/                        # bench_payload_* / mac_bench_ctl / 导入导出工具
```

### 2.1.1 目录命名约定（V1.2 定版：纯英文目录名）

| 物理目录 | 业务角色 | 进程 | 职责 |
|---|---|---|---|
| `src/content_factory/` | 内容工厂（系统 A） | 8767 | 离线生产预设切片、逐条审核、打包资源包 |
| `src/broadcast_director/` | 播出导演（系统 B） | 8766 | 在线只读选片调度、紧急制动 |

**规则**：

- 目录名、包名、文件名**一律 ASCII 英文，不含中文**；中文只出现在注释、文档与 UI 文案中。
- V1.1 曾采用中文包名，本版**撤销**：Unicode 包路径在打包器、静态分析、CI 缓存键、Windows 控制台编码上的兼容性风险随之消失，**不再需要 S0 决策**。
- 包内入口统一 `api.py`，不再用 `api_a.py` / `api_b.py` 前缀自标身份；进程身份由部署配置区分。
- 逻辑角色名与物理路径解耦：V2.0 基线中的「系统 A / 系统 B」「内容工厂 / 播出导演」指**角色**，不等于路径；本文凡出现 `xxx/` 形式的均为物理路径。
- 全文 **34 处**路径引用已同步，中文目录路径残留为 0。

### 2.2 依赖铁律（V2.0 §P-1，不可违反）

```
shared_core  ──（不依赖 A / B / console）
     ▲   ▲
     │   └──── 播出导演（只读选片；禁止任何指向 shared_core 之外生成能力的调用边）
     └──────── 内容工厂（离线生产）
console ──── 壳，只做路由/转发/展示，不承载播出数据面
infra ────── 独立进程；B-core 或壳挂掉，告警链路仍须可达
```

- 禁止循环依赖；`shared_core` 内禁止出现 `内容工厂` / `播出导演` 的 import；
- **B 侧不得 import `torch` / 任何渲染或 TTS 模块**（V2.0 硬约束，CI 加静态检查）；
- `gpu.txt` 只允许安装在 A 侧 GPU 机，Mac 决策层不安装。

### 2.3 现有 22 个原型文件 → V2.0 处置映射（任务拆分的真实起点）

| 原型文件 | 行数 | V2.0 处置 | 目标位置 | 说明 |
|---|---|---|---|---|
| content_contract.py | ~200 | **改造** | shared_core/content_contract.py | 加 schema v2、review/implicit_label、审核标记 |
| obs_director.py | ~330 | **拆分+重写** | broadcast_director/obs_client.py + safe_scene.py | 删 `human_scene`/chroma；**用 `obsws-python` 替换半自研 WS 客户端**；UNIFIED_SPEC 抽到 shared_core |
| resource_bundle.py | ~330 | **改造** | content_factory/bundle_builder.py + shared_core/dispatch_index.py | 加审核标记、隐式标识、CHECKSUMS 覆盖媒体 |
| context_policy.py | ~350 | **改造** | broadcast_director/context_policy.py | 删在线生成相关；加序列打散、五索引 |
| topic_engine.py | ~330 | **缩编** | shared_core/topic_engine.py | 仅保留 L1/L2；删 L3 LLM 与预算熔断 |
| expression_variants.py | ~230 | **保留+强化** | content_factory/expansion_matrix.py | 规则化扩容核心（U-4 裁决：零生成式模型） |
| content_factory.py | ~350 | **改造** | content_factory/job_orchestrator.py | 八级 Job + 断点续跑 + batch_id |
| clip_factory.py | ~240 | **改造** | shared_core/media_compositor.py | 与下面两者合并，保留真 ffmpeg 调用 |
| scene_compositor.py | ~220 | **合并** | shared_core/media_compositor.py | 删 chroma / 真人实时源路线 |
| alpha_compositor.py | ~230 | **合并** | shared_core/media_compositor.py | 删 chroma；保留 alpha/bake 判定 |
| render_backend.py | ~260 | **缩编** | shared_core/render_backend.py | 收敛为 A 侧单一 batch；删 BackendRouter 与 preload/rpc/stream |
| seamless_player.py | ~270 | **改造** | broadcast_director/scheduler.py | 双缓冲 + 通用无画面兜底 |
| scenario.py | ~330 | **保留** | shared_core/（场景定义） | SceneRegistry 单一实现 |
| dyhub_adapter.py | ~210 | **保留+主备** | broadcast_director/event_adapter.py | 加 LiveTap 备胎、Cookie 失效告警 |
| api_renderer.py | ~240 | **删除** | — | 在线渲染 API，V2.0 母题下无对象 |
| content_console.py | ~300 | **改造** | console/pages（A profile） | 收敛进单一壳 |
| broadcast_console.py | ~660 | **改造** | console/pages（B profile） | 接管顶栏 → 紧急制动顶栏；删真人 Scene |
| trigger_workbench.py | ~490 | **改造** | console/shell.py | 单一壳 8765，/api 前缀 + 最长前缀转发 |
| bench_payload_flashhead.py | ~140 | **补 TODO** | scripts/ | S6.1 两处 TODO 之一 |
| bench_payload_mingtts.py | ~140 | **补 TODO** | scripts/ | S6.1 两处 TODO 之二 |
| bench_gpu.py / mac_bench_ctl.py | ~300 | **改造** | scripts/ | 720 真规离线门禁脚手架 |
| rules.example.json | ~40 | **保留** | config/ | 覆盖层样例 |

> 统计结论：**删除 1 个、合并 2 个、缩编 2 个、改造 13 个、保留 2 个、补 TODO 2 个**。V2.0 的多数任务是「改造」而非「新建」，这是 85–107 人天估算只比 V1.1 净降 15–20% 的直接证据（§7.4）。

### 2.4 依赖清单分层（S0.2 交付）

| 文件 | 关键包 | 安装位置 |
|---|---|---|
| base.txt | pydantic 2.14、pydantic-settings | 全部进程 |
| web.txt | fastapi 0.165、uvicorn 0.54、websocket-client 1.9.2、requests 2.34 | A / B / console |
| worker.txt | APScheduler（新增）、`obsws-python`（新增，替换半自研） | A / B |
| gpu.txt | torch + FlashHead / Ming TTS | **仅 A 侧 GPU 机** |
| dev.txt | pytest、ruff、mypy、pip-licenses | 开发机 |
| 外部二进制 | ffmpeg / ffprobe（Homebrew）、OBS + obs-websocket v5、DyHub 8757 | 系统层，不入 pip |

---

## 3. 运行时架构

### 3.1 进程清单与端口（V2.0 §3.3）

| 进程 | 端口 | 运行位置 | 守护 | 崩溃行为 |
|---|---|---|---|---|
| console shell | 8765 | Mac M3 | supervisord / launchd | 自动拉起；**壳挂不影响播出与告警** |
| B-core（只读选片） | 8766 | Mac M3 | 同上 | 从 SQLite `play_event` / `session_state` 断点恢复 |
| A-core（内容工厂） | 8767 | GPU 机（离线窗口） | 同上 | 从 `job_stage_event` 断点续跑 |
| DyHub | 8757 | Mac M3 | 同上 | LiveTap 主备；Cookie 失效告警 |
| OBS | WS 4455 | Mac M3 | 同上 | 通用「无画面 > 阈值 → 回基线循环」兜底 |
| monitor / alerter | 独立进程 | Mac M3 | 同上 | 自身存活由 healthchecks.io 死人开关兜底 |

**统一对外 base**：`CONSOLE_API_BASE = 8765`；壳内 `BACKEND_A_URL=8767` / `BACKEND_B_URL=8766`；`/api/bundle/import`、`/api/bundle/rollback` 强制转 B-core（最长前缀优先）。

### 3.2 部署拓扑

```mermaid
flowchart TB
  subgraph EXT["外部开源件（不可控，协议/二进制调用）"]
    DH["DyHub 8757 (MIT)<br/>备: LiveTap"]
    OBS["OBS WS 4455<br/>obs-websocket v5"]
    FF["ffmpeg / ffprobe<br/>subprocess"]
    GPU["FlashHead / Ming TTS<br/>仅 A 侧 GPU 机"]
  end

  subgraph MAC["Mac M3 决策层（零 AI 推理 / 零 GPU / 7×24）"]
    SH["console shell 8765"]
    B["B-core 8766<br/>只读选片调度器"]
    CG["ComplianceGate<br/>紧急制动 / 独占 OBS 停止权"]
    MON["monitor / alerter 独立进程"]
    IDX["bundles/ 不可变版本目录<br/>单一 active_bundle.json（FS 唯一权威）"]
  end

  subgraph A["A-core 8767（离线生产窗口）"]
    APS["APScheduler 定时投产"]
    ORCH["八级 Job 编排"]
    REV["compliance_check 离线逐切片审核<br/>+ 隐式标识写入"]
    PACK["BundleBuilder 打包"]
  end

  subgraph INFRA["基础设施"]
    DB["SQLite WAL 三库 21表<br/>A生产 / B播出 / 监控"]
    AM["supervisord/launchd 守护<br/>healthchecks.io 死人开关<br/>Alertmanager 聚合"]
  end

  DH --> B
  GPU --> ORCH
  FF --> ORCH
  APS --> ORCH --> REV --> PACK --> IDX
  IDX --> B
  B --> CG --> OBS
  SH -.转发.-> B
  SH -.转发.-> A
  MON -.探针.-> B
  MON -.探针.-> CG
  MON --> AM
  A --> DB
  B --> DB
  MON --> DB
```

### 3.3 三条主数据流

**① 生产流（离线窗口，A 侧）**
`APScheduler / 手工投料(batch_id)` → 规则化扩容矩阵产出话术 → `compliance_check()` 每切片强制审核（不过即丢弃，永不入库）→ TTS → 渲染 → ffmpeg 归一化（25fps / loudnorm）→ **【最后一步】国标隐式标识打标（cntc260 + ExifTool + gtkit/aigc）→ 逐条验标** → QC 逐条校验 → `BundleBuilder` 写不可变版本目录 + CHECKSUMS（含验标判据）→ manifest 带审核标记。

**② 播出流（7×24，B 侧只读）**
`DyHub 事件(dedup_id 幂等)` → `context_policy` 按显式 `intent/role/topic` 查五索引 → 组合选片 → 序列打散 → 优先级队列 → 双缓冲 prepare → OBS 切 Scene → 写 `play_event` → 基线条目在无事件时循环。

**③ 紧急制动流（全时段，独立于调度器）**
`运营手动 / 平台·监管指令 / 系统自检` → `ComplianceGate` 独占 ObsClient → 1s 内停止当前切片 → 切含 AI 标识的安全态画面（不停播、不黑屏） → `audit_event`（`takeover` 兼容别名 + `action_kind=emergency_stop`） → 双时间戳打点 → 告警 → 运营 `/api/recover` 恢复。

### 3.4 环境分层

| 层 | 用途 | 告警外发 | 写操作 | 审计 `env` |
|---|---|---|---|---|
| DRY-RUN | 全功能演练、DDL 迁移窗口 | 静默 | 二次确认 | `DRY_RUN` |
| 灰度 | 小流量影子比对 + 72h 观察 | 全发 | 二次确认 | `GRAY` |
| LIVE | 正式播出 | 全发 | 二次确认 | `LIVE` |

> `env` 由**服务端按运行上下文写入，禁止客户端传**；CP-09 与 Go 条件采样分母固定 `WHERE env='LIVE'`（§6.7）。

---

## 4. 数据架构

### 4.1 三库边界与 21 表分组

| 库 | 表（21 张） | 说明 |
|---|---|---|
| **A 生产库** | `content_batch`、`content_job`、`job_stage_event`、`content_contract`、`qc_result`、`license_ledger`、`cost_ledger`、`bundle_version`(生产投影)、`ref_data_registry`、`intent_taxonomy`、`expansion_matrix` | 生产侧；`projection_dirty` 记录 DB 投影补偿状态 |
| **B 播出库** | `broadcast_event`、`play_event`、`cooldown_state`、`session_state`、`clip_policy`、`policy_config`、`event_idem`、`bundle_version`(只读投影)、`audit_event`、`hash_archive` | 播出侧；`audit_event` 为合规验收唯一证据源 |
| **监控库** | `alert_event` | append-only 触达流水，加 `channel`(webhook/deadman) |
| 跨库 | `schema_version` | 各库一份，启动前校验 |

> **唯一流转通道**：ContentContract v2 + 不可变版本化资源包 + 单一 ACTIVE 指针。三库**不共享 DB 文件**；FS 指针为唯一权威源，DB `bundle_version.state='active'` 仅查询/审计投影；DB 失败置 `projection_dirty=1` 后台补偿，**绝不回滚 FS**。

### 4.2 关键约束（实施时逐条落 DDL）

| 约束 | 内容 |
|---|---|
| 身份四列 | `actor` / `actor_role` / `actor_source` / `occurred_at` **全 NOT NULL**，不做 `system/unknown` 兜底 |
| `actor_role` 二值断言 | 合规事件只能 `operator` 或 `gate`；出现 `scheduler` 判 FAIL；`auditor` 仅用于 `spot_check` |
| `audit_event` 27 列 | 25 列基线 + `env`(NOT NULL, 服务端写) + `action_kind` |
| 8 类 `event_type` | 全部保留在 DDL；`output_guard_block` **保留但不再写入**；`takeover` 作为紧急制动兼容别名 + `action_kind=emergency_stop` |
| append-only | 双 TRIGGER 禁 `UPDATE` / `DELETE` |
| 五类幂等键 | `batch_id`（客户端 UUID）、`H(job_id\|stage\|attempt)`、`H(source\|dedup_id)`、`bundle_version+content_sha256`、`request_id` |
| `job_stage_event` 双约束 | `idem_key PRIMARY KEY` + `UNIQUE(job_id,stage,attempt,event_type)`（多事件留痕，非分歧） |
| `alert_event` | append-only 触达流水 + `channel`；**删除** `repeat_count` 聚合/游标/冷热分层（交 Alertmanager） |
| `/event` 红线 | `source` 与 `upstream_event_id\|event_id` 二选一必传；两者都传须相等否则 409；皆空 400；**服务端绝不 fallback uuid** |

### 4.3 时间基准与 DDL 演进（V2.0 补齐的新债）

| 项 | 裁定 |
|---|---|
| 耗时 | `latency_ms` = `time.monotonic_ns()` 差值（handler 入口 → OBS 生效），**CP-09 唯一验收口径** |
| 事件时刻 | `time.time_ns()` 墙钟，仅用于展示与粗略筛选 |
| 时序真值 | `/api/audit` 排序与筛选以自增 `audit_id` 为准，**不再依赖 `occurred_at`**（NTP 回拨会让记录凭空消失） |
| 三量口径 | `elapsed_ms` 与 `latency_ms` 同源同值（仅面板即时呈现）；`e2e_ms` 前端体验观测，不参与 SLA |
| P99 SQL | SQLite 无 `percentile()`；用 `ROW_NUMBER() OVER + COUNT(*) OVER + CEIL(n*0.99)`；50 样本取最大值 = **零容忍**；V2.0 追加 `AND env='LIVE'` |
| DDL 迁移 | `schema_version` 表 + 幂等 migration 脚本，启动前校验；**只在 DRY-RUN 窗口执行**（SQLite 改列需建新表→拷贝→rename，期间锁库） |
| VACUUM | 30 天滚动用 `DELETE` + 惰性页复用；**VACUUM 只在维护窗口手工执行，禁止线上调度**（锁库重建文件，与 7×24 冲突） |

### 4.4 容量、留存与举证边界

- 常量入库：`CLIP_DURATION_S = 8`（V2.0 §4 实测）、`C = 1`（单路串行，GPU 独占）。
- 生产吞吐：`N_max = 16524 / T_success`，`T_success ≤ 82s` → 日更 ≥200 条；**「200 条」是起步库存 / 生产 KPI，不是播出覆盖度承诺**。
- 播出循环特征：200 条 ÷ 8s ≈ 10,800 播次/天 → 每片日重复约 **54 次**，列为已知平台风险（R-1 关联），靠日更轮换 + 序列打散缓解。
- 留存：`audit_event` append-only 不删；弹幕 30 天（采纳/播放事件 + 昵称脱敏）；切片 hash 永久；`alert_event` 30 天清理。
- **用户裁决：本期不做备份**。因此三处「DB 可举证」承诺统一限定为「**在 DB 完好期间**」的 best-effort，风险清单记录 RPO=全量丢失且标注「已知并接受」。禁止 `cp *.db`（WAL 模式会丢未 checkpoint 数据）。

---

## 5. 接口契约

### 5.1 对外 API（统一 `/api` 前缀，壳 8765）

| 端点 | 方法 | 转发目标 | 关键参数 | 幂等键 | 备注 |
|---|---|---|---|---|---|
| `/api/batch` | POST | A-core 8767 | `batch_id`, `scripts[]` | `batch_id` | 手工补料；与 APScheduler 共用 |
| `/api/bundle/import` | POST | **强制 B-core** | `bundle_version`, `content_sha256` | 版本+hash | 逐条复核审核标记/隐式标识，未审包整包拒收 |
| `/api/bundle/rollback` | POST | **强制 B-core** | `prev_version`, `request_id` | `request_id` | 单一 `os.replace` 回退 |
| `/api/event` | POST | B-core | `source`, `kind`, `event_id\|upstream_event_id` | `H(source\|dedup_id)` | 见 §4.2 红线；响应 `replay:true\|false` |
| `/api/emergency_stop` | POST | B-core | `request_id`, `reason` | `request_id` | 顶栏常驻、不置灰、无 RBAC 门槛 |
| `/api/recover` | POST | B-core | `request_id` | `request_id` | 从 SAFE 回 AI_LIVE |
| `/api/preview` | GET | B-core | — | — | 只读 |
| `/api/status` | GET | A/B（`profile=A\|B`） | — | — | 依赖健康 |
| `/api/audit` | GET | 壳本地 | `from/to/event_type/env/actor/limit/cursor` | — | `audit_id` 时序；`env` 筛选 |
| `/api/alerts` | GET | 壳本地 | `since?/limit/cursor(ts,alert_id)` | — | 薄封装：Alertmanager 聚合 + 触达流水 |
| `/api/debug/ratelimit`、`/api/debug/active-bundle` | GET | 壳本地 | — | — | **LIVE 关闭** |
| `WS /ws` | WS | B-core | 订阅 | — | play/status/alert 推送 |
| `/health`、`/ready` | GET | 探针 | — | — | 200/503 |

**统一响应包络**：`{code, message, data, trace_id, ts}`；**错误双判定** = HTTP 2xx **且** `code == 0` 才算成功。持久化时间统一 INTEGER 毫秒，API 层转换。所有接口含可选 `room_id`（服务端归一化为 `default`）。

### 5.2 内部模块接口（函数级，供任务拆分引用）

| 模块 | 关键函数 | 输入 → 输出 | 失败路径 |
|---|---|---|---|
| `content_contract` | `validate_v2()` / `migrate_v1_to_v2()` | contract dict → `Validated\|Rejected(reason)` | `ai_label_required=false` 或缺 key **拒收**，不得补 1 |
| `compliance_guard` | `compliance_check(clip)` | clip dict → `{passed, matched_rule, review_mark}` | 不过 → 该条永不入库、永不打包；**无「测试跳过」开关** |
| `bundle_builder` | `build()` / `write_implicit_label()` | 已审切片集 → 不可变目录 + CHECKSUMS | 任一 QC 失败 → 单条 FAILED，非整批回滚 |
| `dispatch_index` | `build_five_indexes()` / `activate()` / `rollback()` | manifest → 五索引 + 单一 ACTIVE | 索引整体缺 `role` → 整包拒收；单切片缺 → 物化 `single` + 告警 |
| `event_adapter` | `normalize()` / `dedup()` | DyHub `DanmakuEvent` → 归一化 Event | 断线 → LiveTap 备胎；Cookie 失效 → 告警 |
| `context_policy` | `pick()` / `_pick_composed()` | Event + 五索引 → `clip_id` | 缺 role/topic → 降级 single + 可见告警 |
| `compliance_gate` | `propose()` / `emergency_stop()` / `watchdog()` | 触发源 → EMERGENCY_STOP/SAFE | watchdog ≤200ms 未回执 → 强制硬切安全态 |
| `obs_client` | `call()`（**基于 obsws-python**） | v5 request → OBS 回执 | 断连 → 通用无画面兜底 |
| `expansion_matrix` | `expand()` | 模板 × 变量槽 × 表达变体 → 话术集 | 词表容量余量 <3× → 告警 |
| `production_scheduler` | `cron_job()` | CronTrigger → `POST /api/batch` | 连续失败 → 暂停投产 + 告警 |
| `timebase` | `mono_ms()` / `wall_ms()` / `audit_id()` | — | NTP 回拨不产生负 latency |
| `idem` | `check_and_register(key)` | 幂等键 → `first\|replay` | 命中 replay 返回首次 decision，不重新调度 |

### 5.3 错误码（最小集）

| code | 含义 | HTTP |
|---|---|---|
| 0 | 成功 | 2xx |
| 400 | 参数缺失（如 `/event` 皆空） | 400 |
| 401 / 403 | 未认证 / 无 capability | 401 / 403 |
| 409 | 幂等冲突（两 ID 不相等）/ 版本冲突 | 409 |
| 422 | 契约校验失败 / 未审包拒收 | 422 |
| 503 | 依赖不健康 / 闸门制动中 | 503 |

---

## 6. 关键机制实现要点

> 每项按「输入 → 关键步骤 → 失败路径 → 验收」给出，供 §7 子任务直接引用。

### 6.1 原子热加载（S5）

- **输入**：A 侧产出的不可变版本目录（含 manifest、CHECKSUMS 覆盖媒体、每切片审核标记与隐式标识标记）。
- **步骤**：`verify()` 逐条复核 → 写入 `bundles/<version>/`（目录不可变）→ `read-copy-verify` 读全量索引 → **一次 `os.replace` 切 `active_bundle.json`** → DB 投影更新。
- **失败路径**：verify 任一失败 → 整包拒收、不碰 ACTIVE；DB 投影失败 → `projection_dirty=1` 后台补偿，**绝不回滚 FS**；OBS 正在播的包按引用计数延迟删除，保留 7 天。
- **验收**：`os.replace` 瞬间读不一致组合 = 0；一键回退可用；`activate ≡ import`。

### 6.2 离线合规审核 + 双层 AI 标识（S3，V1.2 改用现成件组合）

- **输入**：待入库切片（文本 + 媒体 + manifest 字段）。
- **步骤**：`compliance_check()` 三类规则（广告法词库 / 商品数字一致性 / 敏感话题黑名单）→ 写 `review_mark` 进 manifest → **组合渲染 / 转码全部完成后才打标（流水线最后一步）** → `cntc260` 生成并校验 GB 45438-2025 附录 E 七要素 → ExifTool 写 MP4 XMP `uuid` box → `gtkit/aigc` 写 WAV/MP3 音轨 → `dsh-ai-label-verify` 逐条验标 → QC 校验 → B 侧导入逐条复核。
- **顺序铁律**：`渲染 → 转码 → 打标 → 验标 → CHECKSUMS → 打包`。任何打标之后的清元数据操作（`ffmpeg -map_metadata -1`、改 MD5 去重）都会抹掉标识，CI 静态护栏直接判 FAIL（T-13）。
- **失败路径**：任一未通过 → 该条永不入库、永不打包；隐式标识缺失或验标失败 → QC FAIL；**合规无「测试跳过」开关**。C2PA 仅作国际分发补充，不能替代国标。
- **显式标识**：B 侧 OBS 图层 `z=5` 常驻、`visible=true`，周期 5s `check_ai_label()` + 每次场景切换后自检；被隐藏 → 自动恢复 + 拒收本帧 + `audit_event(result=restore)` + P0 告警。
- **平台侧声明**：开播时按平台 AI 内容标识功能申报，写进 `deploy/runbook.md`（运营动作，系统不做技术实现）。
- **验收**：100 次隐藏尝试 = 0 成功；未审切片零入库；隐式标识验标 100% 通过；转码/混剪后 read-back 仍可核验。数字水印为可选增强，口径待 S0 法务复核，不进 Go 条件。

### 6.3 紧急制动闸门（S3，V2.0 语义重写）

- **触发源**：运营手动 / 平台·监管指令 / 系统自检（AI 标识隐藏、授权到期、bundle 校验失败）。
- **状态机**：`AI_LIVE` → `EMERGENCY_STOP` → `SAFE` →（`/api/recover`）→ `AI_LIVE`。**删除** `HUMAN` / `HOLD` / `switch_to_human` / 真人 Scene / 绿幕。
- **步骤**：`propose()` → ComplianceGate 独占 `ObsClient` 执行停止 → 切含 AI 标识的安全态画面 → `watchdog ≤200ms` 未回执则强制硬切 → 打点 `request_ts_ms`(单调钟) → `effective_ts_ms` → `latency_ms` → `audit_event`。
- **权限隔离**：受限 `ObsClient` 白名单 vs `FullObsClient`；Scheduler 只有 `propose()` 提议权，**无 OBS 写权限**。
- **验收**：CP-09 P99(`latency_ms`) ≤1s（50 样本零容忍、`env='LIVE'`）；不停播、不黑屏；AI 标识在 SAFE 态仍可见。

### 6.4 规则化扩容矩阵 + 自动投产（S10，A 侧重心）

- **输入**：`config/` 下话术模板 / 变量槽词表 / 表达变体组 / `intent_taxonomy`。
- **步骤**：纯函数 `expand()` 做模板 × 变量槽 × 表达变体笛卡尔积（**零生成式模型**，U-4 裁决）→ 生成 `scripts[]` → `APScheduler` `CronTrigger` 触发 `POST /api/batch`（与手工投料共用 `batch_id`）→ **投产前强制过 `compliance_check()`**。
- **失败路径**：连续失败 → 暂停投产 + 告警；词表容量余量 <3× → 告警；未审切片 → 永不入库。
- **验收**：连续 7 天自动投产、无重复投产、无未审切片；日更 ≥200 条有真数支撑。

### 6.5 组合选片五索引 + 循环扰动（S4 / S11）

- **五索引**：`by_intent` / `by_role` / `by_topic` / `by_intent_role` / `by_clip_id`；`role` 五值 `ack/core/tail/repeat/single`，由 importer 从 `response_key` 前缀物化，运行时真值为 `semantic.intent/role/topic` 显式字段。
- **原缺陷**：V1 缺 `role` 导致 `_pick_composed()` 全退化 `single`，「24 条组合 240 表达」塌成单条轮播 → V2.0 修复后 **240 表达复现 ≥200 种**。
- **循环扰动**：同一 `clip_id` 最小重播间隔 + 序列打散 + 每场开场/收尾变体 + 背景/贴片节奏扰动 + 日更轮换 / 老片退役 / bundle 按版本轮换。
- **验收**：帧级/话术级相似度抽样、固定讲解顺序检测；无「每晚新产 200 条但永远只播旧包」。

### 6.6 告警与守护链路（S7，现成件优先）

- **进程守护**：supervisord（Linux）/ launchd（Mac）配置六进程 `autorestart=true` + 开机自启。
- **探针存活**：healthchecks.io dead-man's switch，超时未上报即告警；**断网时靠「心跳消失」判定，比本地外推更可靠**。
- **聚合抑制**：Alertmanager `grouping + inhibition + route`；`alert_event` 仅作 append-only 触达流水 + `channel`。
- **四类业务探针**（自研保留）：健康（OBS/DyHub/编码进程）、业务（队列/命中率/黑帧）、合规（AI 标识/制动时效）、**切换失败**。
- **第 6 类故障注入：断网／上行中断** —— 本地自动切安全态继续播（不黑屏、不停机、不等待人工）；「≤2 分钟触达」分「网络可达按 webhook 计时」与「断网按外部死人开关检测延迟计时」两种举证。
- **验收**：B-core/壳停机仍告警；进程崩溃自动拉起；6 类注入均不黑屏。

### 6.7 时间基准、审计与授权（S2 / S9）

- `timebase.py` 分离单调钟/墙钟；`audit_id` 为时序真值；`env` 服务端写、`WHERE env='LIVE'` 为 CP-09 分母。
- `license_ledger` 到期扫描 → `hard_offline` 硬下线联动；到期违规播出 = 0。
- 审计字段完整率 100%（谁/何时/bundle/切片/责任人）；**举证能力受「本期不备份」限制，为 best-effort**。

---

## 7. 任务拆分（实施级）

### 7.1 拆分原则与口径

| 项 | 规则 |
|---|---|
| 编号 | 沿用 V2.0 §15/§16 的 `S<阶段>.<任务>`；本文新增子任务编号 `Sx.y.a/b/c` |
| 粒度 | 每个子任务必须落到**具体产出文件 + 可验证验收**，不允许「研究一下」「适当优化」这类不可验收动作 |
| 阶段人天 | 直接引用 V2.0 §16 WBS 值，**不另造第三个数字** |
| 总量口径 | V2.0 §14 承诺 **P0 70–85 / P1-P2 15–22 / 合计 85–107 人天**；§16 表内逐项相加为 118.5 人天（P0 104.5 + P1 10 + P2 4），差额来自 §14 明示的「关键路径并行 + 共享内核复用折减，非逐包简单相加」。**对外排期以 85–107 为准，S0 复核一次折减假设** |
| 人力 | 1 主程 + 0.5 前端 + 0.5 运维兼职；Mac M3 + 一台 4060（GPU 机仅 A 侧离线窗口） |
| 优先级 | P0 = 上线门禁；P1/P2 = 灰度后可排 |

### 7.2 逐阶段任务与文件级子任务

#### S0 决策门（0.5 人天，关键路径起点）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S0.1.a | 拍板 §20 共 21 项待确认；合规前置第 0 条风险接受签核 | `docs/decisions.md` | — | 决策记录冻结、风险接受签字 |
| S0.1.b | 用 `pip-licenses` 冻结**依赖版本与来源清单**（许可证仅作备注、不作门禁）；记录 ffmpeg/OBS 的 subprocess/WS 集成方式；**新增**：法务复核 GB 45438-2025 附录 E 与数字水印口径 | `THIRD_PARTY_NOTICES.md`、`docs/label_compliance.md` | — | 清单与 METADATA 一致；水印是否必做有书面结论 |
| S0.1.c | 复核 §14 折减假设（并行度/复用率），确认排期基线 | `docs/schedule_baseline.md` | S0.1.a | 人天口径唯一 |
| S0.2 | 生成 5 层依赖清单 + 锁定版本；**新增现成件**：`cntc260`+`python-xmp-toolkit`/`exempi`、ExifTool CLI、`moviepy`、npm 验标工具、Go 工具链（`gtkit/aigc`） | `pyproject.toml`、`requirements/*.txt`、`package.json`、`tools/` | — | 全新环境一次装成；ExifTool 可写 MP4 XMP |
| S0.3 | CI 静态护栏：禁 B 侧 import torch / 禁循环依赖 / 身份四列 NOT NULL 断言 / **禁打标后清元数据**（T-13） | `.github/workflows/ci.yml` | S0.2 | 违规 import 或 `-map_metadata -1` 即 FAIL |
| S0.4 | 跑 `dsh-ai-labeling --root` 合规自检（5 条规则）+ 复核 §1.9.6 十个轮子的当前可用版本 | `reports/label_selfcheck.md` | S0.2 | 无高危项；轮子版本冻结 |

#### S1 契约地基（10 人天，关键路径）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S1.1.a | 抽 `UNIFIED_SPEC` 常量：25fps、loudnorm、两 profile、隐式标识字段 | `src/shared_core/unified_spec.py`、`config/unified_spec.yaml` | S0 | 两 profile 参数可枚举 |
| S1.1.b | `normalize.py` 统一 ffmpeg 参数（消除三处不一致） | `src/shared_core/normalize.py` | S1.1.a | 同一输入全链路参数唯一 |
| S1.2.a | 契约 v2 schema：`schema_version`、`spec_profile`、`semantic.intent/role/topic`、`ref_versions_json`、`media.sha256`、`review_mark`、`implicit_label` | `src/shared_core/content_contract.py` | S0 | schema 可加载、字段齐 |
| S1.2.b | 1.0→2.0 兼容矩阵 + validator registry | `src/shared_core/contract_v2/` | S1.2.a | `ai_label_required=false` 或缺 key **拒收** |
| S1.2.c | importer 从 `response_key` 前缀物化 intent/role/topic | `src/shared_core/contract_v2/importer.py` | S1.2.b | 物化率 100% |
| S1.3.a | 21 表 DDL + PRAGMA（WAL、foreign_keys、busy_timeout） | `migrations/001_init.sql` | S0 | 三库均建表成功 |
| S1.3.b | 索引 + 双 TRIGGER + `schema_version` + 身份四列 NOT NULL + `env`/`action_kind`/`channel` | `migrations/001_init.sql` | S1.3.a | UPDATE/DELETE 被拒 |
| S1.4.a | `intent_taxonomy` 唯一映射源 | `config/intent_taxonomy.json` | S0 | 映射无二义 |
| S1.4.b | `ref_data_registry` + 话术模板/变量槽/表达变体组 + 合规词库 | `config/ref_data_registry.json`、`config/compliance_lexicon.json` | S1.4.a | 版本可追溯 |

> **阶段门禁**：v1→v2 importer 跑通、字段完整率 100%。

#### S2 持久化与幂等（12 人天，关键路径）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S2.1.a | 八级 Job 状态机 + `batch_id` 登记 | `src/content_factory/job_orchestrator.py` | S1.2,S1.3 | 强杀重启从 stage 续跑 |
| S2.2.a | 五类幂等键统一登记 + `event_idem` | `src/infra/idem.py` | S1.3 | 100 次重放零重复 |
| S2.2.b | `/event` 红线校验（source 与 upstream 二选一、皆空 400、不等 409） | `src/broadcast_director/api.py` | S2.2.a | 四类边界用例全过 |
| S2.3.a | 单调钟/墙钟分离 + `audit_id` 时序 | `src/infra/timebase.py` | S1.3 | NTP 回拨不出负 latency |
| S2.4.a | 幂等 migration + 启动版本校验 | `src/infra/db.py`、`migrations/` | S1.3 | 重复执行无副作用 |
| S2.5.a | PolicyConfig 参数层 + 热更新不重置运行时状态 | `src/shared_core/policy_config.py` | S1.3 | 热更新后 cooldown 不清零 |
| S2.5.b | VACUUM 策略：滚动 `DELETE` + 维护窗口手工 VACUUM | `deploy/runbook.md` | S1.3 | 线上无 VACUUM 调度 |

#### S3 离线合规与紧急制动（13 人天，关键路径）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S3.1.a | `compliance_check()` 三类规则 + 无跳过路径 + 审核标记写 manifest | `src/shared_core/compliance_guard.py`、`manifest.py` | S1.4 | 未审切片零入库 |
| S3.2.a | 隐式标识写媒体元数据 + QC 逐条校验（**打标固定为打包流水线最后一步**） | `src/content_factory/bundle_builder.py` | S1.1 | 抽样 100% 存在；转码/混剪后不丢 |
| S3.2.b | B 侧导入逐条复核 + 未审包整包拒收（含验标判据） | `src/shared_core/dispatch_index.py` | S3.1,S3.2.a | 拒收可用；未打标包拒收 |
| **S3.2.c** | **改用现成件组合**（原「全自研」作废）：`cntc260` 生成/校验附录 E 七要素 → ExifTool 写 MP4 XMP `uuid` box → `gtkit/aigc` 写 WAV/MP3 音轨 → C2PA 仅国际分发补充；自研仅薄编排层 | `src/content_factory/implicit_label.py`、`config/label_profile.json` | S3.2.a、S0.1.b | 标准字段抽样 100% 合规；`Label=1`；重复打标被拒；转码后仍可核验 |
| **S3.2.d** | **验标回归**：`dsh-ai-label-verify` + `aigc-tag-tool` 逐条验标、出 HTML 报告；接入 bundle CHECKSUMS | `tests/label_verify/`、`src/content_factory/bundle_builder.py` | S3.2.c | 100% 切片验标通过；回归报告可归档 |
| S3.3.a | **替换半自研 `ObsV5Client` 为 `obsws-python`**，实现完整 v5 握手 + 鉴权 | `src/broadcast_director/obs_client.py` | S0.2 | **真连 OBS 成功（非 dry-run）**，修复 G-1 |
| S3.3.b | ComplianceGate 状态机 `AI_LIVE/EMERGENCY_STOP/SAFE` + 双 client 白名单 | `src/broadcast_director/compliance_gate.py` | S3.3.a | Scheduler 无 OBS 写权限 |
| S3.3.c | watchdog ≤200ms + 强制硬切安全态 | `src/broadcast_director/compliance_gate.py` | S3.3.b | 超时注入生效 |
| S3.4.a | 安全态画面源（含 AI 标识）+ 周期自检 + `/api/recover` | `src/broadcast_director/safe_scene.py` | S3.3 | 100 次隐藏=0；不黑屏 |
| S3.5.a | 双时间戳打点 + `audit_event` 写入（`takeover` + `action_kind`） | `src/infra/`、`src/broadcast_director/` | S1.3,S3.3 | P99≤1s 可测、`env='LIVE'` |

#### S4 组合功能修复（5 人天）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S4.1.a | role 五值物化 + 五索引（新增 `by_role`/`by_intent_role`） | `src/shared_core/dispatch_index.py` | S1.2,S1.4 | 五索引非空 |
| S4.1.b | 修复 `_pick_composed()` 退化 single | `src/broadcast_director/context_policy.py` | S4.1.a | **240 表达复现 ≥200 种** |
| S4.2.a | 语气连贯预设组 + 缺值边界（索引整体缺失拒收 / 单切片缺 role 物化 single+告警） | `src/shared_core/contract_v2/` | S4.1 | 两类边界分别验证 |

#### S5 原子热加载（12 人天，关键路径）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S5.1.a | BundleBuilder 不可变版本目录 + CHECKSUMS 覆盖媒体 | `src/content_factory/bundle_builder.py` | S1.2 | 媒体篡改可检出 |
| S5.2.a | BundleImporter verify + **单一 `os.replace` 切 ACTIVE** + read-copy-verify | `src/shared_core/dispatch_index.py` | S2.2,S5.1 | replace 瞬间读一致=0 错配 |
| S5.3.a | 审核标记/隐式标识逐条复核 | `src/shared_core/dispatch_index.py` | S3.1,S5.2 | 未审包整包拒收 |
| S5.4.a | 引用计数延迟删除（7 天）+ `prev_version` 一键回退 | `src/shared_core/dispatch_index.py` | S5.2 | 在播包不删、回退可用 |
| S5.4.b | FS 唯一权威 + DB 投影 `projection_dirty` 后台补偿（**不回滚 FS**） | `src/infra/db.py` | S5.2 | DB 失败注入后 FS 不变 |

#### S6 离线压测门禁（7 人天）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S6.1.a | **补 `bench_payload_flashhead.py::run_one_step()` 真实推理**（修复 G-2） | `scripts/bench_payload_flashhead.py` | gpu.txt | 非占位、显存读数真实 |
| S6.1.b | **补 `bench_payload_mingtts.py::synthesize()` 真实合成** | `scripts/bench_payload_mingtts.py` | gpu.txt | 非占位 |
| S6.1.c | 离线四项 gate 脚本（删实时 FPS/RTF 门禁） | `src/content_factory/bench_gate.py` | S1.1 | 四项可自动判定 |
| S6.2.a | **720×1280/25fps + bake/alpha 真规复测**（512/256 仅脚手架，不作放行依据） | `reports/perf_720.md` | S6.1 | FlashHead≤7000MB、TTS Q8≤2500MB |
| S6.3.a | Mac 24h 稳定性 + `C=1` 显式标注 + 日更吞吐验证 | `reports/stability.md`、§5.5 常量 | S6.1 | `T_success≤82s` 有真数 |

#### S7 可观测与守护（8 人天）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S7.1.a | supervisord / launchd 六进程守护 + 开机自启 | `deploy/supervisord.conf`、`deploy/launchd/*.plist` | S0.2 | 杀进程后自动拉起 |
| S7.2.a | healthchecks.io 死人开关 + Alertmanager grouping/inhibition/route | `deploy/alertmanager.yml`、`deploy/healthchecks.env.example` | S3.5,S5.2 | 断网时外部判定生效 |
| S7.2.b | 四类业务探针（新增「切换失败」） | `src/infra/monitor.py` | S7.2.a | 四类均有指标 |
| S7.3.a | `alert_event` 触达流水 + `channel` + `/api/alerts` 薄封装 + debug 端点（LIVE 关闭） | `src/infra/alerter.py`、`src/console/shell.py` | S1.3 | 聚合交 Alertmanager |
| S7.4.a | 6 类故障注入（含**断网/上行中断**）验证 ≤2 分钟触达、双口径举证 | `tests/fault_injection/` | S7.2 | B-core/壳停机仍告警 |

#### S8 降级与主备（6 人天）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S8.1.a | DyHub→LiveTap 主备 + Cookie 失效告警 + 游客态 | `src/broadcast_director/event_adapter.py` | S7.2 | 主挂切备无丢事件 |
| **S8.1.b** | **复用 `cyber-xiaoya-danmaku::reader.py` 归一化层**（昵称清洗/敏感词丢弃/去重/礼物连击合并/节流）+ 第三备胎 `DouyinLiveWebFetcher` / `jwwsjlm/douyinLive`(ws 1089) → 映射为 `/event` 契约 | `src/broadcast_director/event_adapter.py`、`vendor/danmaku_reader/` | S8.1.a | 四平台事件可解析；100 次重放零重复；三级切换无丢事件 |
| S8.2.a | 通用无画面兜底（末帧→过场片→基线循环→安全态） | `src/broadcast_director/scheduler.py` | S5.2,S7.4 | 6 类注入均不黑屏 |
| S8.2.b | 断网切本地安全态（不等待人工、不停机） | `src/broadcast_director/scheduler.py` | S8.2.a | 断网演练通过 |

#### S9 授权与审计（6 人天）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S9.1.a | `license_ledger` 到期扫描 + `hard_offline` 联动 | `src/content_factory/license_ledger.py` | S1.3 | 到期违规播出=0 |
| S9.2.a | `audit_event` 27 列 append-only + `env` 隔离 + `/api/audit`（`audit_id` 时序） | `src/infra/db.py`、`src/console/shell.py` | S2.2,S3.5 | 演练数据不进 CP-09 分母 |

#### S10 内容供给（9 人天，关键路径，A 侧重心）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S10.1.a | 规则化扩容矩阵（模板×变量槽×表达变体，**纯函数、零生成式模型**）；模板合成直接采用 `moviepy`，不手写 ffmpeg `filter_complex` | `src/content_factory/expansion_matrix.py` | S1.4 | 输出可全审；模板渲染可复现 |
| S10.2.a | APScheduler `CronTrigger` 定时投产 + 投产前审核门 + 连续失败暂停 | `src/content_factory/production_scheduler.py` | S3.1,S6 | 连续 7 天无重复投产 |
| S10.3.a | 词表维护台 + 矩阵容量余量监控（≥3×） | `src/console/pages/` | S10.1 | 余量不足告警 |

#### S11 库存与循环扰动（5 人天）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S11.1.a | 日更率 / 老片退役 / bundle 版本轮换 | `src/content_factory/inventory_turnover.py` | S5.2,S10 | 无「只播旧包」 |
| S11.2.a | 开场收尾变体 + 序列打散 + 帧级/话术级相似度抽样 | `src/broadcast_director/context_policy.py`、`tests/` | S11.1 | 循环特征抽样通过 |
| **S11.2.b** | **采用 `matrix-video::matrix_gen.py` 的组合配方 + 批内相似度报告**做循环特征度量；**禁用其「清元数据/改 MD5」去重步骤**（T-13），打标顺序固定在最后 | `tests/similarity_report/`、`src/content_factory/bundle_builder.py` | S11.1,S3.2.c | 相似度上限约束生效；打标后标识 100% 仍在 |

#### S12 控制台与灰度上线（11 人天，关键路径终点）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S12.1.a | `.env`/KMS 注入 + 密钥零入库校验 + 平台侧 AI 主动声明 runbook 签核 | `deploy/runbook.md`、`src/console/shell.py` | S1.3 | 扫描无明文密钥 |
| S12.2.a | 单一壳两 profile + 紧急制动顶栏（常驻不置灰）+ `env` 审计筛选 + 错误双判定 | `src/console/shell.py`、`src/console/pages/` | S3,S5 | 12 页面可用 |
| S12.3.a | 灰度小流量 + 一键回退演练 + **§12.7 十条 Go 条件**检查（含第 0 条签核） | `reports/gray_release.md` | S7,S8,S9,S10 | 72h 灰度无 P0 |

#### S13 / S14（P1 10 人天 / P2 4 人天，非首上线必须）

| 子任务 | 动作 | 产出文件 | 依赖 | 验收 |
|---|---|---|---|---|
| S13.1.a | 能力实现类抽 `shared_core`（含 `render_backend` 缩编、双实现合并） | `src/shared_core/` | S12 | 模块唯一实现 |
| S13.2.a | PolicyConfig 参数集中 + A 侧单侧成本账 + 存量迁移收尾 | `src/shared_core/policy_config.py`、`cost_ledger.py` | S12 | 成本归属准确 |
| S14.1.a | 策略 A/B 实验归因 + 规则热重载闭环 | `src/broadcast_director/` | S13 | 实验可回放 |

### 7.3 关键路径与可并行度

```
S0 → S1 ─┬→ S2 ─┬→ S5 ─┬→ S6 ──→ S10 ──→ S12 ──→ LIVE
         │      │      └→ S7 → S8 ─┘        ↑
         │      └────────→ S9 ──────────────┘
         ├→ S3（合规闸门，与 S2 并行但必须先于 S10）
         └→ S4（组合修复，非关键路径）
                         S11 依赖 S5+S10
```

| 可并行组 | 说明 |
|---|---|
| S2 ∥ S3 ∥ S4 | 三者只依赖 S1，可三线并行；但 S3 必须先于 S10（否则调度器会批量产出未审内容） |
| S6 ∥ S7 | 压测在 GPU 机、告警在 Mac，无资源冲突 |
| S9 ∥ S8 | 均只依赖 S1/S5/S7，可并行 |
| **不可并行** | S1 → 全部；S5 → S8/S11；S6 → S10（不过线可能换后端，反向改变 spec 与成本模型）；S10 → S12（无稳定内容供给则 7×24 播不出） |

### 7.4 Sprint 排布（建议，S0 拍板后启动）

按 1.5 人有效投入、85–107 人天、含约 20% 缓冲，**约 7 个 Sprint × 2 周 ≈ 14 周**。

| Sprint | 阶段 | 交付主题 | 里程碑 |
|---|---|---|---|
| 1 | S0 + S1 | 决策冻结 + 契约地基 | importer 跑通、字段完整率 100% |
| 2 | S2 + S3（并行） | 持久化幂等 + 离线合规/紧急制动 | 强杀重启不丢；P99 可测；**真连 OBS** |
| 3 | S4 + S5 | 组合修复 + 原子热加载 | 240 表达 ≥200；replace 零错配 |
| 4 | S6 + S7（并行） | 离线压测门禁 + 守护告警 | 720 真规真数；6 类注入达标 |
| 5 | S8 + S9 + S10 | 降级主备 + 审计 + 自动投产 | 连续 7 天自动投产 |
| 6 | S11 + S12 | 循环扰动 + 控制台 + 灰度 | 十条 Go 条件满足、72h 无 P0 |
| 7 | S13 + 缓冲 | 共享内核收敛、成本账、回退演练 | LIVE 放行 |

### 7.5 第一批可直接开工的任务（Sprint 1，审核通过后）

| 序 | 子任务 | 第一动作 | 完成判据 |
|---|---|---|---|
| 1 | S0.1.a | 拍板 §20 的 21 项 + 第 0 条合规风险接受签核 | 决策记录冻结 |
| 2 | S0.1.b / S0.2 / S0.4 | `pip-licenses` 出**依赖版本与来源清单**（非合规门禁）；生成 `requirements/*.txt`+`package.json`+`tools/` 并锁定版本；vendor §1.9.6 轮子快照 | 全新 venv 一次装成；ExifTool 可写 MP4 XMP |
| 3 | S0.3 | CI 加三条静态护栏（禁 B 侧 torch / 禁循环依赖 / 身份四列断言） | 故意违规即 FAIL |
| 4 | S1.1.a | 从 `obs_director.py` 抽 `UNIFIED_SPEC` 到 `shared_core` | 单测可枚举两 profile |
| 5 | S1.2.a/b | 落契约 v2 schema 与兼容矩阵 | `ai_label_required=false` 被拒收 |
| 6 | S1.3.a/b | 落 21 表 DDL + 双 TRIGGER + `env`/`action_kind`/`channel` | 三库建表、UPDATE/DELETE 被拒 |
| 7 | S1.4.a/b | 落 `intent_taxonomy` 与 `ref_data_registry` | 映射唯一、版本可追溯 |

> 建议先做 S1（契约地基）试点：它是全部包前置，且能最早暴露「V1 原型 → V2.0」的契约不兼容面。

---

## 8. 技术风险与开工检查单

### 8.1 风险登记

| ID | 风险 | 等级 | 处置 |
|---|---|---|---|
| T-1 | **R-1 平台规则冲突**：抖音《AI 生成内容平台规范暨倡议》要求真人驱动实时互动；本系统全无人 + 预设循环 | **阻断** | Go 条件第 0 条一票否决式签核，标注「已知并接受」，非「设计已合规」 |
| T-2 | **G-1 OBS 半自研**：`ObsV5Client` 未实现 v5 握手、默认 dry_run | 高 | S3.3.a 用 `obsws-python` 替换；未真连则 S3 不得验收 |
| T-3 | **G-2 压测无真数**：两处 TODO 占位、`torch` 未装 | 高 | S6.1；未过 halt → 换后端 → 重定日更承诺 |
| T-4 | **G-3 依赖未落地**：APScheduler / supervisord / healthchecks.io / Alertmanager / pydantic-settings 均未安装 | 中 | S0.2 锁定；S7/S10 开工前复核 |
| T-5 | ~~许可证：ffmpeg/OBS GPL 系、FlashHead Lite Open-RAIL-M~~ | **注销** | V1.2 用户裁决「个人使用、永不涉及商业」，许可证降级为备注字段，不再是筛选器或放行门禁（§1.8） |
| T-6 | 审计单点：本期不备份，盘坏即证据全丢 | 中 | 三处「可举证」改 best-effort；风险清单记录 RPO=全量丢失，**已接受** |
| T-7 | 循环特征：200 条 ÷ 8s ≈ 每片日重复 54 次，命中平台录播判定信号 | 中 | S11 循环扰动 + 日更轮换；真实感策略重定性为风险项 |
| T-8 | 排期口径：WBS 逐项 118.5 人天 vs §14 折减后 85–107 | 低 | S0.1.c 复核折减假设，全文以 85–107 对外 |
| T-9 | 真实 Cookie / 测试直播间资源未协调 | 中 | §20-23；S8.2 主备只能在 DRY-RUN 验证，LIVE 灰度前提不满足 |
| **T-10** | ~~国标隐式标识无现成库、必须自研~~ → **改为：现成件组合的验标完整性**。`cntc260`+ExifTool+`gtkit/aigc` 可覆盖字段/容器/音轨，但转码、混剪、去重都会抹掉元数据 | 中 | S3.2.c/d 固定「打标为最后一步 + 逐条验标 + CHECKSUMS 含验标判据」；S0.1.b 由法务复核附录 E 与水印口径；Go 条件第 0 条判据仍为「符合 GB 45438-2025」 |
| **T-11** | 基线文档中部分 GitHub 链接已失效/迁组织（CosyVoice→QwenAudio、dvc→treeverse、GPT-SoVITS 404） | 低 | S0 复核并更新 `THIRD_PARTY_NOTICES.md`，不照旧地址装依赖 |
| ~~T-12~~ | ~~中文目录名的工具链兼容性~~ | **注销** | V1.2 已改纯英文目录名（§2.1.1），Unicode 包路径/CI 缓存键/Windows 编码风险全部消失，无需 S0 决策 |
| **T-13** | **混剪去重会抹掉国标标识**：`matrix-video` 的「改 MD5 / 清元数据」与双层标识 P0 冲突，且「清元数据」本身是平台判定规避检测的信号 | **高** | S11.2.b 禁用该步骤；流水线固定「渲染→转码→打标→验标→CHECKSUMS→打包」；S0.3 加 CI 护栏（打标后清元数据即 FAIL） |
| **T-14** | 本次采用的部分现成件**star 极低/停更**（`cntc260`/`dsh-*` 0–1★、`matrix-video` 13★、`MoneyPrinterPlus` 2025-03 停更、`ffmpeg-python` 2024-08 停更） | 中 | 一律 **vendor 源码快照进仓 + 锁定版本**，不依赖上游在线可用；S0.4 冻结版本；关键能力（验标）保留 ExifTool 原生读回作为独立兜底，避免单点 |

### 8.2 开工检查单（全部满足方可进入开发）

- [ ] 用户审核通过 **V2.0 设计基线**（§0.3 合规前置、§0.7 裁决清单、§20 的 21 项）与**本文技术架构 + 任务拆分**
- [ ] 第 0 条合规风险接受已签核，双层标识范围与平台侧声明归属明确
- [ ] `requirements/*.txt` / `package.json` / `tools/` 与 `THIRD_PARTY_NOTICES.md` 已冻结（**许可证仅备注、不作门禁**）；§1.9.6 十个轮子已 vendor 快照 + 锁版本；GPU 依赖与 Mac 决策层隔离确认
- [ ] CI 三条静态护栏 + **禁打标后清元数据**（T-13）生效
- [ ] GB 45438-2025 附录 E 字段与数字水印口径已由法务复核；`dsh-ai-labeling` 自检无高危项
- [ ] 真实 DyHub Cookie / 测试直播间资源已确认（否则 LIVE 灰度不可排）
- [ ] 试点范围确认：建议 S1 契约地基先行

---

## 9. 与 V2.0 的对应关系及状态声明

| 本文章节 | 对应 V2.0 | 关系 |
|---|---|---|
| §1 技术栈全景 | §0.6 / §P-6 / §20 | **实证补强**：把「现成件」从名称清单落到版本、集成方式、真实 import 与落地状态；V1.2 起许可证仅作备注，新增 §1.9 重审与「直接使用」清单 |
| §2 仓库结构 | §3.1 / §3.2 / 删除清单 | **落地展开**：新增目录树、依赖铁律、22 文件处置映射 |
| §3 运行时 | §3.3 / §4 流程 / §11 | 一致，补部署拓扑图与三条数据流 |
| §4 数据架构 | §8（21 表）/ §8.8/8.9 | 一致，补 27 列、时间基准、举证边界 |
| §5 接口契约 | §9 接口清单 | 一致，补内部函数级接口与错误码最小集 |
| §6 关键机制 | §4/§5/§6/§10/§11/§12 | 补「输入→步骤→失败路径→验收」实现要点 |
| §7 任务拆分 | §15 阶段 / §16 WBS / §14 工作量 | **细化**：45 个 WBS 任务 → 60+ 文件级子任务 + Sprint 排布 + 首批开工清单 |
| §8 风险 | §18 风险 / §12.7 Go 条件 | 一致，补实施级技术风险；V1.2 注销 T-5/T-12、改写 T-10、新增 T-13/T-14 |
| §1.9 / §2.1.1（V1.2 新增） | §0.6 / §3.1 / §20 | **两项用户裁决的落地**：纯英文目录名；取消许可证门槛后重做 GitHub 选型并直接采用 10 个轮子。均不推翻 V2.0 产品裁决 |

> **状态：本文为设计与任务拆分交付物。截至交付时，未编写任何代码文件、未安装任何新依赖、未执行任何开发动作。**
> 工作区代码文件数 = 0；`dh_lab/` 仍为 V1 原型，保持原样未改动。
> 下一步需用户：审核本架构与任务拆分 → 拍板 §20 待确认 + 第 0 条合规签核 → 明确试点阶段 → 方可进入开发。

---
