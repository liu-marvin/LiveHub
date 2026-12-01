# 系统 B：播出导演（Broadcast Director）—— 独立架构说明与产品 PRD

> 版本：v1.0　｜　日期：2026-11-27　｜　独立性：可与内容工厂完全分离部署
> 一句话定位：**把"直播事件 + 切片库"变成流畅、真实、合规的直播画面的在线系统。**
> 配套实现：`dh_lab/obs_director.py`、`trigger_workbench.py`、`dyhub_adapter.py`、`context_policy.py`、`topic_engine.py`、`scenario.py`、`seamless_player.py`、`alpha_compositor.py`
> 本文包含：架构设计图、交互图、数据流转图、状态图、详细功能说明、产品 PRD、四字诀技术实现（演得好 / 卖得好）。

---

## 0. 系统边界（先划清"它是什么、不是什么"）

| 维度 | 播出导演（系统 B） | 内容工厂（系统 A） |
|---|---|---|
| 运行时机 | 在线、直播时段、7×24 | 离线、夜间批量 |
| 核心目标 | 稳定（0 黑帧、1 秒可接管） | 吞吐（每晚 ≥200 条） |
| 算力 | 零 AI 推理；Mac CPU + 视频编码器 | GPU 独占 |
| 失败后果 | 直播事故，必须有兜底 | 重跑即可 |
| 部署位置 | Mac 本机（决策层） | 4060 / 云卡 / API |
| 唯一耦合点 | **ContentContract（JSON + mp4/webm）** | 同左 |

**系统 B 不负责**：生成切片、跑 TTS、跑数字人推理、训练模型。
**系统 B 必须保证**：任何状态 1 秒内切真人；AI 标识常驻不被隐藏；切换 0 黑帧、无爆音。

---

## 1. 四字诀技术实现（二）：演得好 + 卖得好

这是美团智播四字诀中**属于播出导演**的两项。核心判断：**这两项是纯 CPU 逻辑，与显卡无关——再强的 GPU 也救不了机器人感的调度。**

### 1.1 演得好 —— 六种机制，全部有实测数据

| 机制 | 技术实现 | 实测参数 | 为什么有效 |
|---|---|---|---|
| **选择性回应** | `context_policy.RESPONSE_RATE` 按事件类型抽样 | chat 0.22、gift 0.85、enter 0.12、like 0.05、follow 0.35 | 真人不会每条都回，全回就是机器人。实测 6 条弹幕只回应 4 条 |
| **延迟抖动** | `DELAY_PROFILE` 高斯采样，不同意图不同延迟 | price 0.8±0.3s、buy 1.0±0.4s、faq 2.2±0.9s、unknown 2.8±1.2s | 价格秒回，复杂问题"想一下"；实测 walker 延迟 4.2 秒模拟走神 |
| **组合切片** | 引子 × 主体 × 收尾按顺序播 | 24 条基础切片组合出 240 种表达 | 同一句价格话术每次说法不同 |
| **用户记忆** | `SessionMemory` 记录同一用户历史互动 | 8 秒去重、跨切片上下文 | 回头客被记住，不是每次都"欢迎新来的" |
| **话题三层供给** | `topic_engine`：裸库 → 变量扩容 → LLM 兜底 | 重复率 73.9% → 2.2%（8 小时模拟） | 冷场不重复；45 秒无事件主动抛话题 |
| **才艺模块** | `Topic.kind` 统一（跳舞/唱歌/笑话/八卦/调侃） | 走同一条调度管线，不是新架构 | 场景扩展不动内核 |
| **防刷屏** | 三道闸：用户去重 / 切片冷却 / 队列限长 | 每用户 8s、切片各自 cooldown、MAX_SWITCH_PER_MIN=12 | 防止机器人式高频切换 |

**一个反直觉但关键的判断**：延迟是**主动加的**，不是性能问题。`context_policy.py` 里 `DELAY_PROFILE` 故意让价格类 518ms 回应、礼物 969ms、晚安 4.2s——去掉这些延迟，观众会立刻感觉"这是机器"。

### 1.2 卖得好 —— 靠调度策略，不靠渲染

| 动作 | 技术实现 | 参数/判据 |
|---|---|---|
| 商品知识库 | SKU/价格/卖点/适用人群/FAQ 结构化入库 | 合同 `semantic.sku` 绑定切片 |
| 变量话术注入 | 事件触发时填 `{product}/{price}/{feature}/{user}` | 与内容工厂共用 fill_variables 语义 |
| show_cart 副作用 | 切片播放同时弹对应商品卡片 | `Action.side_effect="show_cart"` |
| 切品过场 | 场景不兼容时播 0.6s 过场片 | `compatibility_check()` 命中即触发 |
| 转化数据反馈 | 记录哪条切片带来点击/成交，周级调权重 | 反馈给系统 A 重产切片 |
| 合规硬约束 | AI 标识常驻、真人可接管 | 标识层在 OBS z=5，调度器无权隐藏 |

**关键**：卖得好的一半在内容工厂（变量话术生产），一半在播出导演（何时弹什么商品）。系统 B 负责的是"时机"——用户问价格时 0.8 秒内弹出对应商品，而不是预先固定顺序轮播。

---

## 2. 架构设计图

```mermaid
graph TB
    subgraph 事件接入层
        A1[DyHub<br/>浏览器CDP 弹幕/礼物]
        A2[人工控制台<br/>一键接管/插播]
        A3[定时器<br/>冷场检测 45s]
    end

    subgraph 决策层 Mac纯CPU
        B1[事件归一化<br/>去重/礼物分档]
        B2[真实感策略<br/>选择性回应/延迟抖动]
        B3[场景插件路由<br/>带货/才艺/陪聊/知识]
        B4[优先级调度<br/>人工>礼物>话术>冷场]
        B5[话题引擎<br/>三层供给]
    end

    subgraph 播出层
        C1[OBS 导演<br/>A/B双缓冲]
        C2[音频淡入淡出<br/>SetInputVolume 120ms]
        C3[图层合成<br/>背景/货架/数字人/贴片/标识]
        C4[真人接管源<br/>最高优先级]
    end

    subgraph 数据层
        D1[(manifest.json<br/>切片索引)]
        D2[(ContentContract<br/>元数据)]
        D3[OBS WebSocket v5<br/>协议接口]
    end

    A1 --> B1
    A2 --> B4
    A3 --> B5
    B1 --> B2 --> B3 --> B4
    B5 --> B4
    D1 --> B4
    D2 --> B4
    B4 --> C1 --> C2 --> C3
    A2 --> C4
    C1 --> D3
    C3 --> OUT[RTMP 推流]
    C4 --> OUT
```

**分层职责**：事件接入层把外部信号归一化；决策层纯 CPU，不知道推理跑在哪；播出层只执行"播哪条、怎么切"；数据层是切片库。关键边界：**决策层只读 manifest 和合同，不碰 GPU**。

---

## 3. 交互图（一条弹幕到一次无感切换）

```mermaid
sequenceDiagram
    participant U as 观众
    participant D as DyHub 适配器
    participant P as 真实感策略
    participant S as 调度器
    participant O as OBS 导演
    participant OB as OBS WebSocket v5
    participant V as 观众屏幕

    U->>D: 弹幕"这个多少钱？"
    D->>D: 去重（8s内同用户跳过）
    D->>P: 归一化事件 kind=chat, intent=price
    P->>P: 抽样回应率 0.22 → 本次命中
    P->>P: 采样延迟 0.8±0.3s → 518ms
    P-->>S: Decision(accept=true, delay_ms=518, clip_ids=[price_001])
    S->>S: 查 manifest：price_001 是否在冷却？
    S->>S: 查合同：scene 兼容性 OK
    S->>O: prepare(price_001) 提前预加载
    O->>OB: SetInputSettings(overlay=true)
    OB-->>O: 解码完成，停首帧，静音 -60dB
    Note over O,OB: 等待 518ms（模拟真人思考）
    O->>OB: 旧源音频淡出（-24→-18→-12→-6 dB）
    O->>OB: SetSourceRender(A=false, B=true) 视频硬切
    O->>OB: 新源 PLAY + 音频淡入（-60→0 dB）
    O->>OB: TriggerMediaInputAction(show_cart)
    OB-->>V: 画面无黑帧切换，商品卡片弹出
    V->>U: 看到回应（总延迟 ≈518ms，感觉自然）
```

**关键时序**：`prepare()` 在延迟窗口内完成，所以 518ms 的"思考时间"不是浪费——它被用来提前解码切片。切换本身只花 120ms。

---

## 4. 数据流转图

```mermaid
graph LR
    E[DyHub 事件] --> N[事件归一化<br/>去重/分档]
    N --> R[真实感策略<br/>是否回应/延迟]
    R --> SC[场景插件<br/>映射到内容类型]
    SC --> Q[优先级队列]
    MF[(manifest)] --> Q
    CT[(ContentContract)] --> CK[兼容性检查]
    Q --> CK
    CK -->|通过| PL[预加载<br/>prepare]
    CK -->|不兼容| TR[过场片]
    TR --> PL
    PL --> SW[切换<br/>双缓冲+淡入]
    SW --> OB[OBS WebSocket]
    OB --> L[图层合成]
    L --> RT[RTMP 推流]
    HU[人工接管] --> L
    RT -.回放数据.-> FB[转化反馈]
    FB -.周级.-> OUT2[(回写系统A话题库)]
```

**两条关键路径**：
1. **主路径**：事件 → 决策 → 预加载 → 切换 → 推流。全程 CPU，无 GPU 推理。
2. **旁路**：人工接管随时插入图层合成，绕过所有决策逻辑——这是合规硬状态。

---

## 5. 状态图（播出状态机）

```mermaid
stateDiagram-v2
    [*] --> 基线循环: 开播（无事件也要有画面）
    基线循环 --> 基线循环: 当前片播完 → 轮播下一条兜底切片
    基线循环 --> 播事件切片: 弹幕/礼物/进场高优先级抢占
    播事件切片 --> 基线循环: 事件片播完 → 自动回基线
    基线循环 --> 播过场片: 场景不兼容
    播过场片 --> 基线循环
    基线循环 --> 实时兜底: 命中动态话题需云端渲染
    实时兜底 --> 基线循环: 渲染返回并播完
    基线循环 --> 人工接管: 一键切换
    播事件切片 --> 人工接管: 一键切换
    播过场片 --> 人工接管: 一键切换
    实时兜底 --> 人工接管: 一键切换
    人工接管 --> 基线循环: 交还控制权 → 立即续播
    基线循环 --> 下播: 结束
    人工接管 --> 下播: 结束
```

**红线**：
1. `人工接管` 是任意状态可进入的硬状态，这不是产品选项，是抖音合规上线前提。`obs_director.switch_to_human()` 用 `SetCurrentProgramScene` 切到独立 Scene。
2. **`基线循环` 是开播默认状态，永不退出**——直播中没有任何画面比低质量画面更致命。任何状态结束后都必须回到基线，不允许停帧/黑屏。

---

## 6. 详细功能说明

| 编号 | 功能 | 实现 | 关键参数/判据 |
|---|---|---|---|
| B-F1 | 抖音事件接入 | `dyhub_adapter.py` | WS/SSE/Webhook；礼物需登录态 Cookie |
| B-F2 | 事件去重/分档 | `dyhub_adapter.py` | 8s 用户去重；礼物按钻石数分档 |
| B-F3 | 断线重连 | `dyhub_adapter.py` | 指数退避 |
| B-F4 | 选择性回应 | `context_policy.py` | RESPONSE_RATE 按事件类型 |
| B-F5 | 延迟抖动 | `context_policy.py` | DELAY_PROFILE 高斯采样 |
| B-F6 | 场景插件路由 | `scenario.py` | 6 场景：带货/才艺/陪聊/知识/本地生活/矩阵 |
| B-F7 | 优先级调度 | `trigger_workbench.py` | 人工>礼物>话术>冷场 |
| B-F8 | 话题引擎 | `topic_engine.py` | 三层供给，重复率 2.2% |
| B-F9 | 防刷屏三闸 | `trigger_workbench.py` | 用户去重/切片冷却/队列限长 |
| B-F10 | 无缝切换 | `obs_director.py` + `seamless_player.py` | A/B 双缓冲，0 黑帧 |
| B-F11 | 音频淡入淡出 | `obs_director.switch()` | SetInputVolume 4 步 120ms |
| B-F12 | OBS 程序化控制 | `ObsV5Client` | v5 合法请求名（已修正 v4 遗留 bug） |
| B-F13 | 图层合成 | `alpha_compositor.obs_layers()` | 7 层，AI 标识 z=5 常驻 |
| B-F14 | 真人接管 | `switch_to_human()` | 任意状态 1s 内生效 |
| B-F15 | 场景兼容检查 | `compatibility_check()` | 色差>800K/光向/阴影/发丝 4 类 |
| B-F16 | HTTP 事件接口 | `trigger_workbench.py` | FastAPI `/event`、`/status` |
| B-F17 | 渲染后端路由 | `render_backend.py` | 预渲染/同步RPC/流式，延迟账本 |
| B-F18 | 合规硬状态 | 状态机 | AI 标识不可隐藏，人工接管优先级最高 |
| B-F19 | 资源包导入 | `resource_bundle.BundleImporter` | 校验 CHECKSUMS → 建索引 → 原子切换，热加载不重启 |
| B-F20 | 表达变体选择 | `context_policy._pick_composed()` | 按事件选 tone/expression/action 匹配的切片变体 |
| B-F21 | Web 控制台 | `broadcast_console.py` | 真实视频监视器 + 事件测试 + 人工接管 + 实时日志，端口 8766 |
| B-F22 | 预览视频流 | `GET /preview/{clip_id}` | 只暴露 manifest 登记路径；FileResponse 原生支持 Range，可拖动进度 |
| B-F23 | **基线循环（防死画面）** | `Scheduler.tick()` `_next_baseline()` | 无事件自动轮播兜底切片；事件高优先级抢占，播完自动回基线；`play_seq` 供前端识别同片重播 |
| B-F24 | 末帧兜底 | `broadcast_console` video `ended` 事件 | 下一条 play 未到时 video 自动从头重播；两层保险确保任何时刻都有画面 |

---

## 6.4 播放预览与事件测试（Web 控制台）

**回答"播出系统是否有播放预览和事件测试"：原 `trigger_workbench.py` 只有输入框 + 状态 JSON，没有；已补 `broadcast_console.py`，复用同一个 Scheduler，不重写内核。**

| 能力 | 实现 | 说明 |
|---|---|---|
| **真实视频监视器** | 双 `<video>` 元素 A/B 轮替 + `GET /preview/{clip_id}` | **不是状态卡片**：实际解码播放切片 mp4；新切片先载入空闲槽，`canplay` 后只切 opacity（0.12s 淡入），旧槽停在末帧 → 预览本身无黑帧 |
| 监视器控件 | 播放/暂停、静音、进度拖动、全屏 | 只影响本地预览，不影响 OBS 推流；默认静音以满足浏览器自动播放策略 |
| 合规叠加 | AI 标识水印常驻 + 真人接管遮罩 | 水印不可被调度器隐藏；接管时视频暂停并显示"真人接管中"，与直播画面一致 |
| A/B 缓冲槽 | 槽状态表 | 显示哪个槽在播、哪个已预载就绪，与双 video 实际状态同步 |
| 事件测试台 | 单条注入（chat/gift/enter/like） | 填内容/观众/礼物钻石数，直接 POST `/event`，回显命中切片 |
| 预设场景 | `/test/preset` | 价格咨询、大额礼物、刷屏压测（20 条验证防刷屏三闸）、冷场触发 |
| 人工接管 | `/takeover` `/hold` `/resume` | 一键切真人，清队列 + held，1 秒内生效；合规硬状态 |
| 实时日志 | WebSocket `/ws` | 每次播放推 `play` 事件，页面实时滚动 |

启动：`./.venv/bin/python broadcast_console.py --rules rules.json --manifest clips/index/manifest.json`，浏览器开 `http://127.0.0.1:8766`。`--live` 才真连 OBS，默认 DRY-RUN。

**实测**（2026-11-27）：页面 6 卡片渲染正常；弹幕"多少钱"命中 `price_001`；刷屏 20 条被去重闸全拦（入队 0）；人工接管一键生效。

**视频预览实测**（用 ffmpeg 生成 7 条 720×1280/25fps/H.264+AAC 测试切片）：
- `GET /preview/price_001` 正常返回 `video/mp4`；Range 请求返回 206（进度可拖动）；未知 clip_id 返回 404（防任意路径读取）。
- 浏览器实测：活动 video `readyState=4`、`currentTime` 3.04s → 4.83s 持续增长、`paused=false`，确认是真实播放而非静态卡片。
- 触发 `enter` 事件后切到 `welcome_001`：vA 激活并播到 1.17s，vB 停在 8s 末帧且 `paused=true`——双缓冲轮替生效，切换无黑帧。
- 画面填满 9:16 竖屏监视器（首轮测试素材误用 320×240 导致上下黑边，已修正为 720×1280）。

**基线循环实测**（2026-11-27）：
- 双基线（intro/faq，各 8s）：无事件 20 秒内 `play_seq` 2→3→4 自动轮播，`remaining` 倒数归零即切下一条，浏览器活动 video 持续 `paused=false`。
- 事件抢占：价格弹幕命中 `price_001`，seq 5(基线)→6(事件)→7(回基线)，抢占与回退均正确。
- 单基线（只有 intro_001）：seq 1→2→3 同片重播，预览用 `?seq=` 强制重载、currentTime 归零，无死画面。
- 末帧兜底：强制把 video 推到 `duration-0.12s` 触发 ended，800ms 后 `cur=0.58 / paused=false / ended=false`，自动重播生效。
- `POST /baseline/toggle` 可关闭基线（仅测试对比，生产必须开）；关闭后仍未帧自动重播兜底。

---

## 6.5 资源包自动识别与调度（Q2 补充）

播出系统**不人肉配规则**。内容工厂交付的资源包进入 `staging/` 后：

1. `verify()` 逐文件比对 `CHECKSUMS.sha256`，并检查 `manifest.ai_label_required=true`；校验失败整包拒收。
2. `build_dispatch_index()` 读每条合同的 `response_key`（形如 `price:多少钱|价格|几块`），自动生成三张索引：
   - `by_keyword`：关键词 → 切片 ID 列表（如"多少钱" → `[price_v0, price_v1]`）
   - `by_intent`：意图 → 切片 ID 列表
   - `by_kind`：内容类型 → 切片 ID 列表
3. 原子切换 `active_bundle.json` 指针，下一次心跳热加载，**播放中不重启**。
4. 调度器按 `by_keyword` 命中候选，再结合合同里新增的 `tone/expression/action` 做二次筛选——例如大礼物优先选 `expression=excited, action=clap` 的感谢变体；价格咨询优先 `expression=focused` 的报价变体。这就是系统 A 生产的多表达版本在播出侧的消费方式。

dry-run 实测：6 条切片 → 12 个关键词索引 + 4 个意图索引全部自动建立。

---

## 6.6 第三方库与现成轮子（Q3）

### 已集成（代码里真实调用/适配）
| 组件 | 类型 | 用途 | 许可/商用约束 |
|---|---|---|---|
| `trigger_workbench.py` / `context_policy.py` 等 | 自研 | 事件归一化、调度、策略 | 项目自有 |
| DyHub (`ymstar/dyhub`) | 开源项目 | 抖音弹幕/礼物采集，WS/SSE/Webhook 分发 | **MIT**，可商用；浏览器 CDP 依赖抖音页面结构 |
| OBS + obs-websocket v5 | 开源软件/协议 | 场景合成、程序化切换、推流 | GPL；v5 请求名已按官方 protocol.md 校准 |
| FastAPI + uvicorn | 开源库 | `/event`、`/status` HTTP 接口 | MIT / BSD |
| websocket-client | 开源库 | 订阅 DyHub WS | Apache-2.0 |
| LiveTap (`Vz7797/LiveTap`) | 开源项目 | DyHub 备选，93 小时长测 | **MIT**，可商用 |

### 参考借鉴（未直接集成）
| 来源 | 借鉴点 | 备注 |
|---|---|---|
| `DouYin-auto-live` (`azure213231`) | 弹幕→OBS 路径可行性 | Fiddler 抓包 + pyautogui，工程上不抄 |
| 美团智播 | 实时交互引擎、四字诀 | 方法论，非代码 |
| 赛博小雅 | 动作优先级"贵宾>手动>编排>弹幕" | AGPL-3.0，只参考思想 |
| OBS 官方 Chroma Key 文档 | Similarity 400 / Smoothness 80 / Spill 100 | 仅真人绿幕接管时用 |

### 候选未用
| 组件 | 用途 | 为何暂未集成 |
|---|---|---|
| `DouyinLiveWebFetcher` | 抖音弹幕 | 1.9k star 但作者明示"严禁商业谋利"，商用排除 |
| NVSmiBar / NVBeacon | Mac 侧监控远端 GPU | 仅压测阶段需要，生产播出不吃 AI 显卡 |

---

## 7. 产品 PRD

### 7.1 产品定位
**一句话**：播出导演是"数字人直播间的前台导播"——用一台 Mac 把切片库、弹幕事件和 OBS 编排成一场流畅、真实、随时可接管的直播。

### 7.2 目标用户与故事
- **用户画像**：单人/小团队主播，Mac 本机运行决策层，切片来自内容工厂。
- **故事 1（无感）**：作为主播，我担心切片切换生硬，系统用双缓冲 + 淡入淡出让切换 0 黑帧。
- **故事 2（真实）**：作为运营，我不想要机器人式秒回，系统按真人模式抽样回应并主动加延迟。
- **故事 3（合规）**：作为合规负责人，我有独立的人工接管按钮，任何时刻 1 秒内切真人。

### 7.3 优先级
- **P0**：B-F7 优先级调度、B-F10 无缝切换、B-F11 音频淡入、B-F12 OBS 控制、B-F14 真人接管、B-F18 AI 标识。
- **P1**：B-F1 事件接入、B-F4 选择性回应、B-F5 延迟抖动、B-F13 图层合成、B-F15 兼容检查。
- **P2**：B-F6 场景插件、B-F8 话题引擎、B-F16 HTTP 接口、B-F17 后端路由、B-F21 Web 控制台、B-F22 预览视频流。
- **P0（上线前提）**：B-F23 基线循环 + B-F24 末帧兜底——无交互事件时必须有持续画面，这两项不是优化项。
- **P3**：多平台（当前仅抖音）、实时 LLM 生成画面。

### 7.4 非功能需求
| 维度 | 指标 |
|---|---|
| 切换黑帧 | 0 帧（A/B 双缓冲） |
| 音频切换 | 120ms 淡入淡出，无爆音 |
| 首帧延迟 | 预加载后 <50ms |
| 人工接管 | 任意状态 1 秒内生效 |
| AI 标识 | 常驻，调度器无权隐藏 |
| AI 推理显存 | 直播时 = 0（Mac 端） |
| 防刷屏 | 每用户 8s 去重，每分钟 ≤12 次切换 |
| 稳定 | 7×24，DyHub 断线指数退避重连 |

### 7.5 验收清单
- [ ] `python3 obs_director.py` 输出合法 v5 请求序列，无 v4 遗留请求名
- [ ] 连续切换 50 次，录屏逐帧检查 0 黑帧
- [ ] 音频切换 Audacity 波形检查无爆音
- [ ] `python3 trigger_workbench.py` dry-run：模拟"这个多少钱"命中 price_001
- [ ] `python3 context_policy.py`：6 条弹幕只回应 4 条，延迟符合 DELAY_PROFILE
- [ ] `python3 topic_engine.py`：三组重复率对比正确
- [ ] `python3 scenario.py` 6/6 场景自测通过
- [ ] `python3 broadcast_console.py` 页面 6 卡片渲染正常，弹幕命中切片、刷屏被拦、人工接管生效
- [ ] 视频预览：活动 video readyState=4 且 currentTime 持续增长，画面填满 9:16 竖屏
- [ ] `/preview/{clip_id}` 返回 video/mp4，Range 请求 206，未知 id 返回 404
- [ ] 连续触发两条事件，A/B 槽轮替且旧槽停在末帧，切换无黑帧
- [ ] 无事件 20 秒：基线自动轮播，play_seq 持续增长，video 不出现 paused/ended 死画面
- [ ] 事件抢占后播完自动回基线；单基线池同片重播靠 seq 重载，currentTime 归零
- [ ] 强制触发 video ended，800ms 内自动从头重播（末帧兜底）
- [ ] 资源包导入：丢入 bundle 目录后自动生成关键词索引，不重启生效
- [ ] 表达变体消费：大礼物命中 excited+clap 感谢变体，价格命中 focused 报价变体
- [ ] 真人接管 1 秒内生效，AI 标识不可被隐藏
- [ ] 抖音虚拟人注册 + 真人实名 + AI 标识常驻三项齐备

### 7.6 风险与未决
1. DyHub 依赖浏览器 CDP，抖音改版可能导致失效——需监控 GitHub 更新，保留人工接管兜底。
2. 礼物事件需登录态 Cookie，游客态拿不到——需明确账号运营规范。
3. alpha VP9 切片 Mac 解码 4 路以上吃力——同时最多 2 路预加载。
4. 平台合规（真人实名/虚拟人注册/AI 标识）是上线前提，不是产品选项。

---

## 8. 落地顺序
- **D1**：Mac 跑 `obs_director.py` dry-run，验证双缓冲与音频时序。
- **D2**：真连 OBS，建 A/B 媒体源 + 7 层图层，手动切 50 次录屏检查黑帧。
- **D3**：接 DyHub + `trigger_workbench.py`，模拟弹幕触发全链路。
- **D4**：接 `context_policy.py` + `topic_engine.py`，调真实感参数。
- **D5**：接人工接管按钮 + AI 标识，跑小流量试播，验证 7×24 稳定性。

---

## 9. 与系统 A 的契约（唯一耦合点）

系统 B 只通过 `ContentContract` 认识切片，不关心是谁渲染的、跑在哪：

```json
{
  "media": {"path": "...", "codec": "h264", "width": 720, "height": 1280, "fps": 25},
  "semantic": {
    "clip_id": "price_v0", "kind": "product", "scene": "studio_a",
    "transcript": "这款只要39块9",
    "response_key": "price:多少钱|价格|几块",
    "tone": "neutral", "expression": "focused", "action": "point",
    "in_seam": 0.4, "out_seam": 0.4
  },
  "produced_by": "vidu_api", "license": "Vidu 商用授权", "ai_label_required": true
}
```

导入器读 `response_key` 自动建关键词索引；调度器再按 `expression/action` 挑最合适的表达变体。字段定义以 `content_contract.py` 为准。

**契约稳定性验证**：`api_renderer.py` 实测 Vidu / 可灵 / HeyGen / 本地 4060 四种后端产出的合同字段结构 **4/4 一致**。所以系统 A 换后端、系统 B 一行代码不动。
