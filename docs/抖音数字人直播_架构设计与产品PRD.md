# 抖音数字人直播：架构设计与产品 PRD

> 版本：v1.0 · 2026-11-26
> 场景：抖音单平台 · 开发期自有 4060 8G · 生产期租赁云显卡
> 前置文档：`RTX4060-8G-数字人直播带货方案.md`、`Lonely_MH_数字人帖子研究_新思考.md`、`数字人切片库_压测_触发工作台_实施方案.md`

---

## 0. 五个问题的直接回答

| # | 问题 | 结论 |
| --- | --- | --- |
| 1 | openblive 还可用吗 | **不可用，它是 B站专用**。替代品是 DyHub（MIT、昨天还在更新、三通道分发）。 |
| 2 | 抖音弹幕抓取有现成方案吗 | 有，而且比 B站成熟。首选 **DyHub**，备选 **LiveTap**。两者都是 MIT，都自带协议归一化。 |
| 3 | 切片库怎么显得更真实 | 真实感来自**调度策略**，不是切片数量。核心是"选择性回应 + 延迟抖动 + 组合式切片 + 用户记忆"。已实现策略引擎。 |
| 4 | 本地开发/云显卡生产，架构要改吗 | **骨架不变，只换推理后端**。新增 `InferenceBackend` 抽象层。但成本模型从"显存够不够"变成"每分钟多少钱"。 |
| 5 | 要完整架构 + PRD | 见本文第 3–8 节，含 4 张图、功能清单、PRD。 |

**一条红线先放这里：** 抖音要求虚拟人注册 + 真人实名 + 真人实时驱动，不允许完全由 AI 互动。下面的"真实感"设计是为了**降低机械感、提升观看体验**，不是用来规避平台监管。上线前必须保留真人随时接管通道，且按 GB 45438-2025 持续显示 AI 标识。

---

## 1. 重评事件源：openblive 出局，DyHub 上位

### 1.1 为什么 openblive 不能用

`mozi1924/openblive` README 第一行就写死了："面向 B站 / 哔哩哔哩主播"。它的账号体系（扫码登录 B站）、弹幕协议（`blivechat` 兼容层）、开播 API（B站直播分区/推流码）全是 B站私有。**零复用价值，直接删掉这个依赖。**

### 1.2 抖音侧三个候选的实测对比

| 项目 | star / 活跃 | 许可 | 采集方式 | 输出 | 判断 |
| --- | --- | --- | --- | --- | --- |
| **[ymstar/dyhub](https://github.com/ymstar/dyhub)** | 66 · 昨天更新 | MIT | ① 浏览器 CDP 旁观（默认，抗风控）<br>② 纯代码直连 wss（轻量） | **WS / SSE / Webhook** 三通道，统一 `DanmakuEvent` | **首选**。它是"事件中台"，正好补上我们缺的那一层。 |
| [Vz7797/LiveTap](https://github.com/Vz7797/LiveTap) | 4 · 2 天前更新 | MIT | 基于 `jwwsjlm/douyinLive` v2.3.2 + 补丁 | `/v1` 北向接口 + WS + Go SDK | 工程化更强（93 小时长测、断线补拉、背压），但更重。生产规模化时再迁。 |
| [saermart/DouyinLiveWebFetcher](https://github.com/saermart/DouyinLiveWebFetcher) | 1.9k · 2026-08 更新 | 无明确 license，作者声明"仅学习研究，严禁商业谋利" | Python + protobuf | 打印日志 | **排除**。许可明确禁止商用。 |

### 1.3 DyHub 为什么是最优解

1. **事件已归一化**：抖音 protobuf → `DanmakuEvent`，字段包含 `user.payLevel`（财富等级）、`fansClub`（粉丝团）、`badges`（勋章）。这些正好喂给真实感策略做 VIP 识别和老观众点名。
2. **礼物连击已处理**：README 明确写了连击按 `giftId + groupId` 合并、取 `repeatCount` 增量。我们自己写要踩的坑它填了。
3. **三通道分发**：Webhook（带 HMAC-SHA256）适合生产；WS 适合本地开发直连。
4. **Docker 一条命令**：`docker run -d -p 8757:8757 --shm-size=2g dyhub`。`--shm-size=2g` 是必须的，否则 Chromium 崩。
5. **自家 Roadmap 就有规则引擎和 AI 助理**——说明设计取向和我们一致。

**一个坑：** 礼物事件需要登录态 Cookie（`DYHUB_COOKIE`），游客态拿不到。所以真实感策略里的"大额礼物兴奋回应"必须配 Cookie 才生效。DYHUB_COOKIE 含 `sessionid_ss`，属于敏感凭据，不要进 git。

### 1.4 适配器已写好

`dh_lab/dyhub_adapter.py` 已完成：
- 订阅 DyHub WS，只取 `chat/gift/member/like`
- `DanmakuEvent` → 工作台 Event，礼物按钻石数分档设优先级
- 事件 ID 去重（防重连后重复触发）
- 点赞按累计阈值过滤，不每条都转发
- 断线指数退避重连

```bash
# 1. 启动 DyHub 并连接直播间
docker run -d -p 8757:8757 --shm-size=2g \
  -e DYHUB_COOKIE="你的cookie" dyhub
curl -X POST http://localhost:8757/api/rooms/connect \
  -H 'Content-Type: application/json' -d '{"roomId":"你的直播间号"}'

# 2. 启动适配器
python3 dyhub_adapter.py --dyhub-ws ws://127.0.0.1:8757/ws \
  --workbench http://127.0.0.1:8765 --room 你的直播间号
```

---

## 2. 真实感：从"点播机"到"像个人"

### 2.1 问题的本质

真实观众互动变化莫测，但**真人主播的应对方式是有规律的**：

| 真人特征 | 机器主播的破绽 | 对应机制 |
| --- | --- | --- |
| 大部分弹幕**不回** | 每条都精准回应 | 选择性回应（回应率 5%–85% 按类型） |
| 回答有**停顿** | 200ms 秒回 | 延迟抖动（价格 0.8s，售后 2.2s，走神 4s） |
| 同一问题**换说法** | 原话复读 | 同义池轮换 + 最近切片排除 |
| **记得**你刚问过什么 | 无记忆，答三遍 | 用户意图记忆 + 重复回答分支 |
| 说话是**组合**的 | 一整段固定播放 | 引子 + 主体 + 收尾运行时组合 |
| 有**话题惯性** | 价格跳售后跳欢迎 | 话题状态机约束主体切片 |
| 偶尔**没听清** | 全能，什么都答 | 不完美兜底："嗯？你说的是…" |
| **冷场会主动说话** | 沉默到天荒地老 | 45 秒无事件主动抛话题 |

**最关键的一条是选择性回应。** 一个每秒 3 条弹幕的直播间，真人一秒最多回一句。全回就是机器人。

### 2.2 组合式切片：24 个切片造出 480 种表达

把切片按角色拆开，运行时再拼：

```
引子 ack（5 条）  +  主体 core（8 条）  +  收尾 tail（6 条）
"这个问题问得好"    "今天直播间89"        "还有疑问打公屏"
"刚有宝宝问到"      "标价129现在89"      "点小黄车看看"
"我看看啊…"         ...
                   5 × 8 × 6 = 240 种组合
```

**代价**：拼接处会有口型/语气跳变。缓解手段——
- 引子结尾和主体开头都用中性表情、相近语速
- 拼接处做 200ms 交叉淡化（ffmpeg `acrossfade` + `xfade`）
- 每个角色录制时统一背景、统一灯光、统一站位
- 引子只按 65% 概率加、收尾只按 45% 概率加，避免形成固定节奏

### 2.3 策略引擎已实现

`dh_lab/context_policy.py`，实测输出：

```
[忽略] chat   多少钱     | 选择性忽略 (rate=0.22)
[播放] chat   多少钱     | 延迟 518ms → [price_ack_1, price_core_2]  组合式回应
[播放] gift   火箭×1     | 延迟 969ms → [thanks_core_1, thanks_tail_1]
[播放] chat   晚上好     | 延迟 4196ms → [idle_single_1]  无合适切片，不完美兜底
[忽略] chat   asdfgh     | 选择性忽略 (rate=0.06)
6 条事件只回应 4 条
```

### 2.4 manifest 需要扩字段

触发工作台和策略引擎靠这些字段协作：

```json
{
  "id": "price_core_2",
  "path": "clips/final/price_core_2.mp4",
  "intent": "price",
  "role": "core",
  "emotion": 1,
  "topic": "price",
  "repeat_of": "price_core_1",
  "category": "价格",
  "keywords": ["多少钱", "价格"],
  "priority": 8,
  "cooldown": 10,
  "duration": 4.2,
  "hash": "a1b2c3d4e5f6"
}
```

`clip_factory.py` 的 `finalize` 阶段已保留扩展位，`scripts.csv` 增加 `intent/role/emotion/topic` 四列即可。

### 2.5 画面层的真实感（便宜且有效）

1. **商品实拍穿插**：真人主播 30% 时间在展示商品实物/包装/细节。用手机摄像头或商品图平移录屏做 OBS 第二场景，定时切 15–30 秒。这比优化口型性价比高 10 倍。
2. **弹幕上屏**：把真实观众昵称和弹幕用 OBS 文本源显示出来，数字人切片回应它。观众看到自己的话上屏，会自然认为"它被听到了"。
3. **老观众点名**：DyHub 给 `payLevel` 和 `fansClub`。等级 ≥20 的用户进场，触发"哎 XX 又来了"切片（昵称用 OBS 动态文本叠加，不烧进视频）。
4. **固定深色背景**：上一份报告的结论，最省事的穿帮抑制。
5. **不要超分/插帧**：4060 上超分单帧 4.8 秒，RIFE 会把价格贴片文字涂糊。

---

## 3. 架构设计图

```mermaid
flowchart TB
    subgraph 事件源层["① 事件源层（Mac / CPU，零 GPU）"]
        DY[DyHub 容器<br/>CDP 旁观抖音 wss]
        AD[dyhub_adapter<br/>归一化 + 去重 + 分档]
        UI[人工控制台<br/>最高优先级]
        TM[定时器<br/>讲解/抛话题]
        DY --> AD
    end

    subgraph 决策层["② 决策层（Mac / CPU，零 GPU）"]
        GW[触发工作台 FastAPI]
        RP[RealismPolicy<br/>选择性回应 / 延迟 / 组合 / 记忆]
        RU[规则表 rules.json]
        SC[调度队列 heapq]
        GW --> RP --> RU --> SC
    end

    subgraph 渲染层["③ 渲染层（唯一吃 GPU 的地方）"]
        LB[InferenceBackend 抽象]
        LC[LocalCudaBackend<br/>4060 8G · 开发期]
        CC[CloudQueueBackend<br/>4090 24G · 生产期]
        LB --> LC
        LB --> CC
    end

    subgraph 素材层["④ 素材层"]
        MF[manifest.json<br/>切片索引]
        CL[clips/final/*.mp4]
        MF --- CL
    end

    subgraph 播出层["⑤ 播出层"]
        OB[OBS WebSocket<br/>媒体源切换 + 贴片 + AI 标识]
        RT[抖音直播推流]
        OB --> RT
    end

    AD --> GW
    UI --> GW
    TM --> GW
    SC -->|播放指令| OB
    RP -->|意图/变体| MF
    LC -.离线切片生产.-> CL
    CC -.批量切片生产.-> CL
    CL --> OB
    MF --> SC

    style 事件源层 fill:#f0f7ff,stroke:#3370ff
    style 决策层 fill:#f5f0ff,stroke:#7b47d6
    style 渲染层 fill:#fff5e8,stroke:#e8871e
    style 素材层 fill:#eaf8f2,stroke:#1a9c6b
    style 播出层 fill:#ffeef0,stroke:#d6395b
```

**分层原则（这是整个架构最重要的一条）：只有③层需要 GPU。** ①②④⑤ 全部跑在 Mac 或便宜的 CPU 机器上。这决定了开发期和生产期的切换成本极低——换的不是整套系统，只是一个后端实现。

---

## 4. 交互图（时序）

以"观众问价格 → 数字人回答"为例：

```mermaid
sequenceDiagram
    autonumber
    participant A as 观众
    participant D as DyHub
    participant X as dyhub_adapter
    participant W as 工作台 + 策略引擎
    participant M as manifest.json
    participant O as OBS
    participant P as 抖音平台

    A->>D: 弹幕「多少钱」
    D->>D: protobuf 解码 → DanmakuEvent<br/>user.payLevel=12
    D->>X: WS 推送
    X->>X: ID 去重 / 类型过滤 / 礼物分档
    X->>W: POST /event {kind:chat, text, priority:8}
    W->>W: _infer_intent → price
    W->>W: 选择性回应判定（通过）
    W->>W: 延迟采样 gauss(0.8, 0.3) → 730ms
    W->>M: 查 intent=price 的 ack/core/tail 池
    M-->>W: 候选切片 + 最近使用记录
    W->>W: 排除 recent_clips，随机组合<br/>→ [price_ack_2, price_core_1]
    W->>W: 入优先级队列
    Note over W: 等待 730ms（模拟思考）
    W->>O: SetInputSettings(媒体源 → price_ack_2.mp4)
    O->>P: 画面帧 1
    W->>O: 400ms 后切 price_core_1.mp4
    O->>P: 画面帧 2
    O->>O: OBS 文本源持续显示「AI 生成」标识
    P-->>A: 看到回答

    Note over A,P: 全程无实时 GPU 推理，用的是预算好的切片
```

**关键观察**：从弹幕到画面，GPU 一次都没参与。延迟 730ms 是**主动加的**，不是算不过来。这正是真实感策略的精髓——"想一下"比"秒回"更像人。

---

## 5. 数据流转图

```mermaid
flowchart LR
    subgraph 生产流["离线生产流（可异步、可夜间跑）"]
        S[scripts.csv<br/>话术表] --> T[批量 TTS<br/>Ming Q8 / edge-tts]
        T --> A[audio/*.wav]
        A --> R[批量对口型<br/>FlashHead Lite]
        I[形象底图] --> R
        R --> V[raw/*.mp4]
        V --> F[ffmpeg 后处理<br/>720x1280/30fps/loudnorm]
        F --> X[final/*.mp4]
        X --> Q[质检<br/>时长/黑帧/抽审口型]
        Q --> MN[manifest.json<br/>原子写入]
    end

    subgraph 运行流["在线运行流（毫秒级）"]
        E[DyHub 事件] --> N[归一化]
        N --> P[策略决策]
        MN --> P
        P --> C[切片组合]
        X --> C
        C --> O[OBS 播放]
    end

    subgraph 反馈流["反馈闭环（人工运营）"]
        O --> L[直播录像/弹幕日志]
        L --> AN[复盘：哪些切片命中/答非所问]
        AN --> S
    end

    style 生产流 fill:#eaf8f2,stroke:#1a9c6b
    style 运行流 fill:#f0f7ff,stroke:#3370ff
    style 反馈流 fill:#fff5e8,stroke:#e8871e
```

**两条流的解耦是设计核心**：生产流可以慢（后端跑一晚上），运行流必须快（只读 manifest 和 mp4）。云显卡只影响生产流和"实时兜底"这一小块。

---

## 6. 状态图

### 6.1 数字人播出状态机

```mermaid
stateDiagram-v2
    [*] --> 待开播
    待开播 --> 暖场: 开播指令
    暖场 --> 讲解中: 定时器/首条弹幕
    讲解中 --> 回应中: 事件命中 + 策略通过
    回应中 --> 讲解中: 组合切片播完
    讲解中 --> 冷场抛话: 45s 无事件
    冷场抛话 --> 讲解中: 抛话切片播完
    讲解中 --> 人工接管: 运营点「切真人」
    回应中 --> 人工接管: 敏感问题/紧急停止
    人工接管 --> 讲解中: 运营点「恢复 AI」
    讲解中 --> 收尾: 下播倒计时
    收尾 --> 待开播: 关播
    人工接管 --> 待开播: 强制关播
```

### 6.2 单条事件的生命周期

```mermaid
stateDiagram-v2
    [*] --> 已接收
    已接收 --> 已忽略: 选择性回应未通过
    已接收 --> 已归一化: 类型白名单通过
    已归一化 --> 已去重: ID 已存在
    已归一化 --> 待决策: 新事件
    待决策 --> 已丢弃: 速率超限/无切片
    待决策 --> 延迟中: 策略通过，采样延迟
    延迟中 --> 排队中: 延迟到期
    排队中 --> 播放中: 调度器取出，最高优先级
    播放中 --> 已完成: 全部组合切片播完
    已完成 --> [*]
    已忽略 --> [*]
    已去重 --> [*]
    已丢弃 --> [*]
```

**人工接管是硬状态**：任何状态下都能进入，不需要等待当前切片播完。这是合规要求，不是可选项。

---

## 7. 详细功能说明

### F1 事件采集与归一化
- 输入：DyHub WS `DanmakuEvent`
- 事件类型：chat / gift / member / like / follow / roomStatus
- 归一化字段：`{kind, user, text, value, source, priority, raw}`
- 礼物按钻石数分 4 档：`≥1000→P9`、`≥100→P8`、`≥10→P6`、其他 P5
- 用户等级 `payLevel≥20` 优先级 ×1.8
- 去重：滑动窗口 5000 条事件 ID
- 异常：DyHub 断连指数退避重连（2/4/8/16/30s）

### F2 真实感策略引擎
- 选择性回应：chat 22%、gift 85%、enter 12%、like 5%、timer 100%、manual 100%
- 无意义弹幕（unknown 意图）回应率再 ×0.25
- 延迟分布：price(0.8±0.3)s、buy(1.0±0.4)、faq(2.2±0.9)、unknown(2.8±1.2)
- 组合式切片：ack/core/tail 三层，概率 65%/100%/45%
- 最近 6 条切片排除，避免短期重复
- 用户意图记忆：120 秒窗口，重复提问走 `repeat` 分支
- 速率上限：12 次/分钟
- 冷场检测：45 秒无事件 → 主动抛话题

### F3 规则引擎
- 规则外置 `rules.json`，支持 contains / exact / regex 三种匹配
- 规则按 priority 降序，首个命中即返回
- 兜底：category=`兜底` 的切片按 weight 加权
- 规则热重载：修改 JSON 后无需重启（待实现）

### F4 调度器
- 最大堆优先级队列，长度上限 20，超限丢低优先级
- 人工事件清空队列并抢占
- 切片级 cooldown（默认 30s）
- 用户级去重（8s）
- 200ms tick 驱动

### F5 切片生产流水线
- 三阶段：tts / render / finalize
- TTS：Ming Q8（本地）或 edge-tts（云兜底）
- 渲染：FlashHead Lite 单图+音频；**批量脚本必须一次加载模型跑完全部**
- 后处理：720×1280、30fps、H.264、AAC、`loudnorm I=-16`
- 质检：音画时长差 <1.5s、黑帧检测、10% 抽审口型
- 索引：manifest 原子写（tmp → replace）

### F6 推理后端抽象（开发/生产切换）
```python
class InferenceBackend(Protocol):
    def render_batch(self, tasks: List[RenderTask]) -> List[Path]: ...
    def render_realtime(self, audio: Path) -> Optional[Path]: ...
    def health(self) -> BackendHealth: ...
```
- `LocalCudaBackend`：进程内直调，4060 8G，开发期
- `CloudQueueBackend`：HTTP 提交任务到云 4090，轮询/回调取结果，生产期
- 切换只改配置 `INFERENCE_BACKEND=local|cloud`，其余代码不动

### F7 OBS 播出
- WebSocket v5，端口 4455，密码鉴权
- 媒体源 `数字人切片`：`SetInputSettings` 换文件 + `PlayMediaSource`
- 独立文本源：AI 标识（持续显示）、商品贴片、观众昵称
- 第二场景：商品实拍，定时切 15–30s
- 第三场景：真人摄像头，一键接管

### F8 控制台
- 实时状态：当前切片、队列、事件流、命中率
- 按钮：暂停 / 恢复 / 跳过 / 手动触发 / 切真人
- 统计：回应率、平均延迟、切片使用分布、冷场次数

---

## 8. 产品 PRD

### 8.1 产品定位

**一句话**：一套跑在自己电脑上的"抖音数字人助播控制台"，用离线切片库 + 类人调度策略实现低成本、可接管、合规的直播带货。

**不是**：全 AI 无人直播（违规）、高保真实时数字人（硬件不够）、通用多平台中台（先只做抖音）。

### 8.2 用户画像

| 角色 | 诉求 | 使用路径 |
| --- | --- | --- |
| 主播/运营（主要） | 降低重复讲解工作量，能随时接管 | 看控制台 → 点按钮 → 管切片 |
| 技术/开发者 | 快速验证、可改、可迁云 | 改 scripts.csv → 跑流水线 → 配 rules.json |
| 观众（间接） | 得到及时、自然、不机械的回应 | 发弹幕 → 看到回答 |

### 8.3 核心用户故事

1. **作为运营**，我希望观众问"多少钱"时数字人能在 1 秒内回答，且每次措辞略有不同，这样不像机器人。
2. **作为运营**，我希望能一键切到真人画面，因为平台要求真人可随时接管，且遇到敏感问题必须人工处理。
3. **作为开发者**，我希望本地 4060 上验证通过的切片库，能原样搬到云 4090 上跑，不改业务代码。
4. **作为运营**，我希望冷场时数字人能主动说话，而不是冷场 10 分钟。
5. **作为运营**，我希望看到哪些切片被频繁命中、哪些答非所问，以便优化话术。

### 8.4 功能优先级

**P0（MVP，必须）**
- DyHub 事件接入 + 去重
- 基础规则匹配（contains / regex）
- 切片库生产三阶段（19 条起步）
- 工作台播放 + OBS 媒体源切换
- AI 标识持续显示
- **真人一键接管**
- 控制台：暂停/恢复/跳过

**P1（真实感，第 2 周）**
- 选择性回应 + 延迟抖动
- 组合式切片（ack/core/tail）
- 用户记忆 + 重复提问分支
- 冷场主动抛话
- VIP/粉丝团识别点名

**P2（规模化，第 3–4 周）**
- 推理后端抽象 + 云端部署
- 批量渲染服务化
- 直播复盘看板（命中率、答非所问标记）
- 规则热重载

**P3（暂不做）**
- 多平台（快手/淘宝/视频号）
- 实时端到端数字人生成
- 超分/插帧

### 8.5 非功能需求

| 项 | 指标 |
| --- | --- |
| 事件到画面延迟 | P95 < 3s（含主动思考延迟） |
| 工作台可用性 | 本地开发 99%；生产需双机热备（待 P2） |
| GPU 显存 | 开发期 ≤ 7.5GB（4060 8G）；生产期 4090 24G |
| 切片冷启动 | 单条切换 < 500ms（OBS 本地文件） |
| 切片库规模 | MVP 19 条 → 稳态 2000 条 |
| 日志保留 | 弹幕日志 30 天，切片 hash 永久 |

### 8.6 约束与风险

| 风险 | 等级 | 缓解 |
| --- | --- | --- |
| 抖音判虚拟人代播违规 | **高** | 真人实名 + 实时可接管 + 虚拟人注册 + AI 标识；不做全无人 |
| DyHub 被抖音风控/协议变更 | 中 | 双采集内核可切；备 LiveTap；保留人工事件源 |
| 切片答非所问 | 中 | 意图识别保守化 + 不完美兜底 + 复盘闭环 |
| 云显卡成本失控 | 中 | 按时启停；切片库离线批量渲染；实时兜底才常驻 |
| 声音/肖像授权 | **高** | 真人形象与音色必须单独书面授权，已有判例赔 25 万 |
| 切片重复感 | 中 | 组合式切片 + 轮换 + 选择性回应 |

### 8.7 验收标准

- [ ] 观众弹幕"多少钱"，1.5 秒内出现价格回答，连续 5 次措辞不完全相同
- [ ] 连续 30 分钟运行无 OOM，显存峰值 < 7.5GB
- [ ] 人工接管按钮在任何状态下 < 200ms 切到真人画面
- [ ] AI 标识在直播画面持续可见
- [ ] 6 条测试弹幕中，系统主动忽略 ≥ 1 条（证明不是全回应机器人）
- [ ] 本地 4060 生产的 manifest，原样拷贝到云 4090 可用
- [ ] 冷场 45 秒后主动抛话题

---

## 9. 开发期 vs 生产期：到底改什么

### 9.1 不变的部分

DyHub、适配器、工作台、策略引擎、规则表、manifest、OBS 场景配置——**一行都不用改**。它们全部跑在 CPU 上。

### 9.2 变的部分

| 维度 | 开发期（4060 8G） | 生产期（云 4090 24G） |
| --- | --- | --- |
| 推理后端 | `LocalCudaBackend` 进程内直调 | `CloudQueueBackend` HTTP 提交 + 轮询 |
| 显存约束 | 硬约束 7.5GB，必须分时错峰 | 宽松，Lite 可 3 路并发 |
| 实时兜底 | 基本放弃（15–17 FPS） | 可行（Lite 96 FPS / 3 路 25+ FPS） |
| 切片生产 | 本地跑，一次几十条 | 云端跑，夜间批量几千条 |
| 数据位置 | 本地磁盘 | 对象存储 + 本地缓存 |
| 成本 | 电费 | 按卡时计费 |
| 网络 | 无 | 需考虑上传素材/下载成片的带宽与延迟 |

### 9.3 云显卡价格参考（2026-11 行情）

来自 Mysteel 算力价格日报（含税，元/卡/小时）：

| 卡型 | 区域 | 按需 | 包月 |
| --- | --- | --- | --- |
| RTX 4090 24G | 长三角 2026-11-12 | **2.13** | 1.86 |
| RTX 4090 24G | 粤港澳 2026-09-08 | 2.50 | 2.11 |
| A10 24G | 长三角 2026-11-12 | 9.80 | 6.55 |

**结论：选 4090，别选 A10。** A10 报价反常地贵（可能是供需或口径差异），同样 24G 显存，4090 便宜 4 倍以上。注意有第三方文章给出 4090 约 6 元/时的报价，说明**平台间差异很大，必须按实际服务商报价算**；部分平台的"时价"不含数据盘、带宽，实际账单可能高 20%–40%。

**成本估算（按 2.13 元/时）：**
- 切片批量生产：夜间跑 6 小时 ≈ 13 元/晚，一个月 ≈ 390 元，可产数千条切片
- 实时兜底常驻 24 小时 ≈ 51 元/天，一个月 ≈ 1530 元
- 只在直播 4 小时开机 ≈ 8.5 元/天，一个月 ≈ 255 元

**推荐策略：切片库在云上批量离线生产（便宜），实时兜底只在直播时段开机，其他时间释放实例。** 这比"7×24 常驻实时渲染"便宜一个数量级，且画质更好。

### 9.4 迁移步骤

1. 把 `clip_factory.py render` 的 `render-cmd` 换成调用 `CloudQueueBackend.submit()`
2. 切片产物上传到对象存储，manifest 里的 `path` 换成 URL 或本地缓存路径
3. OBS 所在机器启动时预拉取当日可能用到的切片（LRU 缓存）
4. 工作台增加 `INFERENCE_BACKEND=cloud` 配置项
5. 保留 `LocalCudaBackend` 作为降级路径——云挂了还能本地跑 19 条 MVP 切片

---

## 10. 文件清单与来源

### 本次新增文件
| 文件 | 用途 |
| --- | --- |
| `抖音数字人直播_架构设计与产品PRD.md` | 本文 |
| `dh_lab/dyhub_adapter.py` | DyHub → 工作台事件适配器 |
| `dh_lab/context_policy.py` | 真实感策略引擎（可独立 `python3 context_policy.py` 看演示） |

### 上一轮文件（继续有效）
`dh_lab/trigger_workbench.py`、`clip_factory.py`、`bench_gpu.py`、`mac_bench_ctl.py`、`bench_payload_*.py`、`rules.example.json`

### 来源
- DyHub：https://github.com/ymstar/dyhub （MIT，README，2026-11）
- LiveTap：https://github.com/Vz7797/LiveTap （MIT，README）
- DouyinLiveWebFetcher：https://github.com/saermart/DouyinLiveWebFetcher （作者声明禁止商用）
- openblive：https://github.com/mozi1924/openblive （B站专用，已排除）
- 云显卡价格：https://suanli.m.mysteel.com/m/26110915/11F18D3DA0052ACC_abc.html 、https://suanli.m.mysteel.com/a/26111217/B1AFF400895546FC_abc.html
- SoulX-FlashHead：https://github.com/Soul-AILab/SoulX-FlashHead （官方 README）
- 合规依据：上一份报告中的抖音规则、标识办法、GB 45438-2025
