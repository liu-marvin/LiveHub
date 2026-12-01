# 系统 A：内容工厂（Content Factory）—— 独立架构说明与产品 PRD

> 版本：v1.0　｜　日期：2026-11-27　｜　独立性：可与播出系统完全分离部署
> 一句话定位：**把"商品 + 话术 + 形象"批量变成合格切片和合同的离线生产系统。**
> 配套实现：`dh_lab/content_factory.py`、`content_contract.py`、`alpha_compositor.py`、`api_renderer.py`、`render_backend.py`、`clip_factory.py`、`topic_engine.py`
> 本文包含：架构设计图、交互图、数据流转图、状态图、详细功能说明、产品 PRD、四字诀技术实现（长得真 / 动作准）。

---

## 0. 系统边界（先划清"它是什么、不是什么"）

| 维度 | 内容工厂（系统 A） | 播出导演（系统 B） |
|---|---|---|
| 运行时机 | 离线、夜间批量 | 在线、直播时段 |
| 核心目标 | 吞吐（每晚 ≥200 条） | 稳定（7×24 无黑帧） |
| 算力 | GPU 独占（4060 / 云卡 / API） | 零 AI 推理（Mac CPU + 编码器） |
| 失败后果 | 重跑即可，不影响直播 | 直播事故，必须兜底 |
| 状态 | 八级 Job 状态机 | 播出状态机 |
| 唯一耦合点 | **ContentContract（JSON + mp4/webm）** | 同左 |

**系统 A 不负责**：事件监听、弹幕响应、OBS 控制、推流、真人接管。
**系统 A 必须保证**：交付的每条切片都符合 `UNIFIED_SPEC`，合同字段完整，QC 通过。

---

## 1. 四字诀技术实现（一）：长得真 + 动作准

这是美团智播的四字诀中**属于内容工厂**的两项。核心判断：**真实性在渲染阶段决定，播出阶段只能保住不能提升。**

### 1.1 长得真 —— 五个可执行动作，按性价比排序

| 优先级 | 动作 | 技术实现 | 参数/判据 | 成本 |
|---|---|---|---|---|
| P0 | **底模/形象锁定** | 同一形象固定 seed + 参考图，跨切片不换脸 | 合同 `semantic.avatar_id` 全局唯一；Identity embedding 余弦相似度 >0.85 | 零 |
| P0 | **背景做减法** | 纯深色/固定静态背景，或 alpha 透明切片 | 背景色温锁定 5600K；避免高饱和/复杂纹理 | 零 |
| P0 | **统一光照** | 同一批切片用同一套光照参数 | 合同 `scene.color_temp_k=5600`、`light_dir=front_left`；批次内不得混 | 零 |
| P1 | **接触阴影** | alpha 路线强制渲染地面接触阴影 | `has_contact_shadow=True`，否则 `compatibility_check` 报"人物像飘着" | 低 |
| P2 | **禁用超分/插帧** | 明确不做，不是"暂时不做" | 4060 Real-ESRGAN 单帧 4.8s；RIFE 会涂糊商品价格贴片文字 | 负成本（省时间） |

**关键反直觉点**：很多人想靠超分救画质，结果更假——因为超分放大了口型伪影和发丝锯齿，还把文字涂糊。正确顺序是"选好底模 + 固定场景 + 不折腾"。

**验证方法**：`alpha_compositor.compatibility_check()` 实测能报出四类穿帮——色温差 >800K、光向不一致、无接触阴影、发丝边缘差 + 亮背景。批次 QC 里这四项任一命中即拒绝入库。

### 1.2 动作准 —— 把动作"写死"在渲染阶段

| 动作 | 技术实现 | 参数/判据 |
|---|---|---|
| 共语手势预烘 | 话术关键词映射到动作库（欢迎→挥手、价格→指向商品、感谢→双手合十） | `semantic.action_id` 写入合同；动作库版本化 |
| 商品交互 | 用参考图让模型在渲染阶段"拿起商品"，而非直播时贴一张图 | Vidu 参考图控制（官方支持）；`semantic.sku` 绑定 |
| 中性姿势收尾 | 每条切片首尾 0.4s 回到中性待机姿势 | `validate_seam()`：`in_seam >= 0.35s`、`out_seam >= 0.35s` |
| 动作幅度限制 | 避免大幅转身/遮挡面部，尤其是 alpha 路线 | 边缘质量 `edge_quality=good`，否则亮背景下绿边明显 |
| 编码一致性 | 统一 GOP 让切换点落在关键帧 | `UNIFIED_SPEC`: 720×1280 / 25fps / H.264 main / GOP 50 / AAC 48kHz / 立体声 |

**为什么动作要写死**：直播时不跑 AI，就没法"实时生成合适手势"。唯一解法是在渲染时把动作和话术绑定好，播出时按语义取对应切片。这不是妥协——预先精修的动作比实时生成的质量更高。

### 1.3 卖得好（内容侧的一半）

商品信息结构化 + 变量话术是"卖得好"在内容侧的落点：
- 变量槽 `{product}/{price}/{feature}/{user}`，10 个 SKU 复用 1 套模板。
- `fill_variables()` 实测：20 条变量切片一次批产，无需逐条重录。
- 切片预算（`scenario.clip_budget`）：10 SKU 朴素做法 500 条，三层复用 112 条，**省 78%**。
- 合规性：`compliance_check()` 拦截"最/第一/绝对/100%/根治"等绝对化用语，实测 22 条输入拦下 2 条。

---

## 2. 架构设计图

```mermaid
graph TB
    subgraph 输入层
        A1[商品库<br/>SKU/价格/卖点/FAQ]
        A2[话题库<br/>变量模板/热点/LLM]
        A3[形象资产<br/>参考图/授权书]
        A4[动作库<br/>版本化动作 ID]
    end

    subgraph 编排层
        B1[Job 队列<br/>八级状态机]
        B2[批次调度器<br/>20 条/批]
        B3[断点续跑<br/>失败重试 2 次]
    end

    subgraph 生产层 GPU独占
        C1[脚本定稿<br/>变量填充+合规过滤]
        C2[批量 TTS<br/>模型只加载一次]
        C3[批量渲染<br/>本地4060/云卡/API]
        C4[统一编码<br/>ffmpeg 归一化]
        C5[场景合成<br/>bake 或 alpha]
        C6[自动质检<br/>黑帧/静音/姿势]
    end

    subgraph 输出层
        D1[(对象存储<br/>mp4/webm)]
        D2[(manifest.json<br/>索引+冷却)]
        D3[ContentContract<br/>唯一耦合点]
    end

    subgraph 观测层
        E1[批次指标<br/>吞吐/成功率]
        E2[质检报告<br/>8 类错误]
        E3[成本账<br/>本地/API]
    end

    A1 --> B1
    A2 --> B1
    A3 --> C3
    A4 --> C3
    B1 --> B2 --> B3
    B3 --> C1 --> C2 --> C3 --> C4 --> C5 --> C6
    C6 --> D1
    C6 --> D3
    D3 --> D2
    B3 --> E1
    C6 --> E2
    C3 --> E3
```

**分层职责**：输入层只提供素材；编排层管状态和重试；生产层是唯一吃 GPU 的地方，且批内串行（8G 显存无法并行）；输出层产出合同；观测层独立于生产链路。

---

## 3. 交互图（批量生产一次调用的全流程）

```mermaid
sequenceDiagram
    participant OP as 运营/定时触发
    participant F as ContentFactory
    participant CK as 合规检查器
    participant TS as TTS 后端
    participant RD as 渲染后端<br/>(4060/Vidu/可灵/HeyGen)
    participant FF as ffmpeg 归一化
    participant QC as 质检器
    participant ST as 合同库/对象存储

    OP->>F: 提交 20 条脚本 + 变量表
    F->>CK: 批量变量填充 + 广告法过滤
    CK-->>F: 18 条通过 / 2 条 FAILED（含原因）
    F->>TS: 加载模型一次，合成 18 条语音
    TS-->>F: 18 个 wav（批内复用模型）
    F->>RD: 逐条渲染（GPU 独占，串行）
    RD-->>F: 18 个原始视频
    F->>FF: 统一编码到 UNIFIED_SPEC
    FF-->>F: 18 个归一化 mp4
    F->>F: 场景合成（bake 或 alpha）
    F->>QC: 黑帧/静音/中性姿势/口型偏移检查
    QC-->>F: 17 条 PASS / 1 条 FAILED
    F->>ST: 写 ContentContract + manifest + mp4
    ST-->>F: 入库确认
    F-->>OP: 批次报告（17 发布/3 失败/耗时/成本）
    Note over OP,ST: 人工介入点：功效话术审核（SCRIPTED 前）<br/>5% 成片观感抽检（PUBLISHED 前）
```

**关键时序约束**：TTS 和渲染必须"加载一次模型跑完整批"。`content_factory.py` 的 `stage_tts_batch()` / `stage_render_batch()` 就是为此设计的——逐条启动模型会慢约 10 倍。

---

## 4. 数据流转图

```mermaid
graph LR
    P[商品库] --> V[变量槽引擎]
    T[话题库] --> V
    V --> S[脚本<br/>带 {product} 等占位符]
    S --> C[合规过滤器]
    C -->|通过| A[音频 wav]
    C -->|拦截| X[失败队列]
    A --> R[渲染输出<br/>原始 mp4]
    R --> N[归一化 mp4<br/>统一编码]
    N --> M{合成模式}
    M -->|bake| B[成品 mp4<br/>背景已烘焙]
    M -->|alpha| AL[透明 webm<br/>VP9 alpha]
    B --> CT[ContentContract]
    AL --> CT
    CT --> MF[manifest.json<br/>关键词/冷却/场景索引]
    MF --> OUT[(切片库)]
    X --> RT[重试队列<br/>最多2次]
    RT --> C
    OUT -.反馈.-> T
```

**三条数据流**：
1. **素材流**：商品库/话题库 → 变量引擎 → 脚本（占位符）。
2. **媒体流**：脚本 → 音频 → 原始视频 → 归一化 → 合成 → 成品。
3. **元数据流**：每一步的参数写入 ContentContract，最终汇总到 manifest 的关键词/冷却/场景索引。

**反馈闭环**：直播数据（哪条切片转化高、哪个话题冷场）每周回写话题库，驱动下一批生产——这是系统 A 唯一的"在线输入"。

---

## 5. 状态图（ContentJob 八级状态机）

```mermaid
stateDiagram-v2
    [*] --> DRAFT: add()
    DRAFT --> SCRIPTED: 变量填充+合规通过
    DRAFT --> FAILED: 广告法词/长度不合格
    SCRIPTED --> TTS_DONE: 语音合成成功
    SCRIPTED --> FAILED: TTS 失败
    TTS_DONE --> RENDERED: 渲染成功
    TTS_DONE --> FAILED: 渲染失败
    RENDERED --> NORMALIZED: ffmpeg 归一化
    NORMALIZED --> COMPOSED: 场景合成
    COMPOSED --> QC_PASSED: 质检通过
    COMPOSED --> FAILED: 黑帧/静音/姿势不合格
    QC_PASSED --> PUBLISHED: 入库
    FAILED --> DRAFT: 重试（≤2次）
    FAILED --> [*]: 超限放弃
    PUBLISHED --> [*]
```

**设计要点**：每一级都是可独立调用的纯函数，支持断点续跑。失败不回滚整个批次，只重试单条。`max_retries=2` 写在 `FactoryConfig` 里。

---

## 6. 详细功能说明

| 编号 | 功能 | 实现 | 关键参数/判据 |
|---|---|---|---|
| A-F1 | 变量槽填充 | `fill_variables()` | `{product}/{price}/{feature}/{user}` |
| A-F2 | 广告法合规拦截 | `compliance_check()` | "最/第一/绝对/100%/根治/国家级" |
| A-F3 | 长度裁剪 | `stage_scripted()` | 8~120 字，3~8 秒切片 |
| A-F4 | 批量 TTS | `stage_tts_batch()` | 一次加载模型，批内 20 条 |
| A-F5 | 批量渲染 | `stage_render_batch()` | 本地/API 可换，批内串行 |
| A-F6 | 统一编码 | `stage_normalize()` | GOP 50 / AAC 48kHz / 25fps |
| A-F7 | 双路线合成 | `stage_compose()` + `alpha_compositor.py` | bake / alpha，`choose_route()` 自动选 |
| A-F8 | 自动质检 | `stage_qc()` | 黑帧/静音/中性姿势/口型/AI标识 |
| A-F9 | 合同生成 | `content_contract.py` | 8 类错误校验 |
| A-F10 | 后端路由 | `render_backend.py` | 本地 4060 / RPC / 流式 |
| A-F11 | 厂商 API 适配 | `api_renderer.py` | Vidu/可灵/HeyGen 统一合同结构（实测 4/4 一致） |
| A-F12 | 话题扩容 | `topic_engine.expand_topics()` | 裸库 12 条 → 变量扩容后重复率 73.9%→2.2% |
| A-F13 | 断点续跑 | ContentJob.stage | 失败重试 2 次，单条不拖垮批次 |
| A-F14 | 成本账 | 批次报告 | 本地约 0.5 元/晚；4090 云卡 2.13 元/时（A10 9.80，别选） |
| A-F15 | 表达变体生成 | `expression_variants.py` | 语气×表情×动作预设矩阵，按 intent 绑定，6 类意图 11 个变体 |
| A-F16 | 资源包打包 | `resource_bundle.py BundleBuilder` | manifest + clips + contracts + assets + CHECKSUMS |
| A-F17 | Web 控制台 | `content_console.py` | Job 看板 + 批量投料 + 合规拦截 + 一键打包，端口 8767 |

---

## 6.4 Web 控制台（内容系统操作面）

**两套系统都该有 Web 界面。内容工厂原为纯命令行，已补 `content_console.py`，把八级流水线做成可操作看板。**

| 能力 | 实现 | 说明 |
|---|---|---|
| 流水线进度 | `/status` | 八级状态分布条 + 已发布/失败/总计 |
| Job 看板 | 同上 | 每条 job 的阶段/类型/错误，30 条内实时刷新 |
| 批量投料 | `POST /batch` | 填话术模板（含 `{product}/{price}` 变量槽）+ 变量 + 条数，一次跑完八级 |
| 合规拦截 | `/status` blocked | 展示被广告法/长度规则拦下的 job 与原因 |
| 一键打包 | `POST /bundle` | 把 PUBLISHED 切片打成资源包（接 BundleBuilder） |

启动：`./.venv/bin/python content_console.py --out /tmp/dh_content`，浏览器开 `http://127.0.0.1:8767`。仅流水线可视化，真渲染仍由内容工厂的 TTS/render 函数决定。

**实测**（2026-11-27）：批量投料 5 条全部到 published，一键打包输出 5 条切片资源包；页面 6 卡片渲染正常。

---

## 6.5 表达三维度：语气 / 表情 / 动作（Q1 补充）

**结论：必须在内容工厂阶段确定，播出侧无法补做。** 原因很硬：
- **语气**由 TTS 决定（语速/音高/能量），音频一旦合成就固定；
- **表情/动作**由渲染模型决定（参考图/动作驱动参数），播出侧拿到的只有整段成品视频，无法单独改表情；
- 播出侧唯一能做的是"选哪一条"。所以同一句脚本必须提前备好多种表达版本。

三维度不是笛卡尔积乱配，是按 intent 绑定的预设（`EXPRESSIONS` 表），乱配会出现"哭着笑"的穿帮。已落地的预设：

| intent | 变体 | 语气 | 表情 | 动作 | TTS 参数（speed/pitch/energy） |
|---|---|---|---|---|---|
| welcome | 3 | warm / energetic / gentle | smile / excited / smile | wave / wave / nod | 1.02/1/1 · 1.15/2/1.25 · 0.96/-1/0.9 |
| price | 2 | neutral / urgent | focused | point / hold_product | 0.98/0/1 · 1.08/1/1.1 |
| thanks | 2 | warm / energetic | smile / excited | nod / clap | 1.0/0.5/1 · 1.18/3/1.3 |
| answer | 2 | neutral / teasing | focused / smile | idle / shrug | 1.0/0/1 · 1.05/1/1.05 |
| topic | 1 | warm | smile | idle | 0.98/0/0.95 |
| dance | 1 | energetic | excited | dance_short | 1.1/2/1.2 |

**后端能力降级（`BACKEND_CAPS`）是关键工程点**：Vidu / 可灵 / HeyGen 三维全支持；本地 4060（Wav2Lip / FlashHead Lite）只能控语气（换音频），表情和动作必须降级为 `neutral/idle`——因为这类模型只对口型，表情动作来自底图。dry-run 实测同一批 welcome 在 Vidu 出 3 种表情，在 4060 全部降为 neutral。

沟通合同的字段已扩展：`semantic.tone / expression / action / response_key`。其中 `response_key` 形如 `price:多少钱|价格|几块`，是下面资源包自动建调度索引的依据。

---

## 6.6 资源包：内容系统的最终交付物（Q2 补充）

**交付物不是一个 mp4，而是一个自检过的目录包**：

```
bundle_20261127_001/
  manifest.json        包级清单：版本/时间/编码基线/切片数/总时长/AI标识约定/场景列表
  clips/               成品视频（统一编码基线）
  contracts/           每条切片一个 ContentContract JSON（含语气/表情/动作/response_key）
  assets/              参考图、LOGO、背景素材
  CHECKSUMS.sha256     逐文件校验，防传输损坏或篡改
```

**导入是原子的，播出系统零人工配置**：
1. `verify()` 校验 CHECKSUMS + manifest 的 `ai_label_required=true`（合规硬要求）；
2. `build_dispatch_index()` 扫描每条合同的 `response_key`，自动生成关键词→切片、intent→切片、kind→切片三张索引；
3. 拷入 `staging/`，用 `os.replace` 原子切换 `dispatch_index.json` 和 `active_bundle.json` 指针；
4. 播出系统下次心跳读到新指针即热加载，**不用重启**。

dry-run 实测：6 条切片导入后自动生成 12 个关键词索引（"多少钱"/"价格"→2 个报价变体；"礼物"→dance_mid），4 个意图索引，热切换指针落地。新增切片 = 丢进目录 = 自动生效——这是"播出系统自动识别调度"的落点。

---

## 6.7 第三方库与现成轮子（Q3）

**原则：能拿来用就不自研。** 逐项区分"已集成 / 参考借鉴 / 候选未用"，全部标注来源与商用约束。

### 已集成（代码里真实调用/适配）
| 组件 | 类型 | 用途 | 许可/商用约束 |
|---|---|---|---|
| `content_contract.py` 等 16 个模块 | 自研 | 八级流水线、合同、资源包 | 项目自有 |
| Vidu S2 | 厂商 API | 离线数字人，参考图控背景/服装/商品 | 按秒计费，商用需官方授权 |
| 可灵 V3 Omni | 厂商 API | 动作控制 + 商品互动演示 | 按秒计费 |
| HeyGen | 厂商 API | avatar video，emotion 参数 | 按输出秒数计费 |
| ffmpeg / libx264 / libvpx-vp9 | 开源工具 | 统一编码、alpha 切片、过场片 | LGPL/GPL，动态调用注意发行方式 |
| CosyVoice2 / Ming-3.0-TTS | 开源模型 | 中文 TTS、情感/声音设计 | Ming 为 MIT；CosyVoice2 查模型卡 |
| RMBG-2.0 / BiRefNet | 开源模型 | 逐帧抠像产 alpha 切片 | 查各自模型卡商用条款 |

### 参考借鉴（架构/策略来源，未直接集成代码）
| 来源 | 借鉴点 | 备注 |
|---|---|---|
| 美团智播（美团技术博客） | 双引擎、形象-动作-场景三维解耦、四字诀 | 架构方法论，非代码 |
| 赛博小雅 `cyber-xiaoya-live-fj` | 动作优先级内核、礼物分档 | **AGPL-3.0**，只参考思想不复制代码 |
| 创客兔 | AI 变量话术防重复、讲到哪弹到哪 | 行业实践，非代码 |

### 候选未用（已调研，按条件启用）
| 组件 | 用途 | 为何暂未集成 |
|---|---|---|
| SoulX-FlashHead Lite | 本地实时数字人 | 缺 4060 实测；代码 Apache 但 Lite 的 LTX VAE 是 Open-RAIL-M |
| Wav2Lip | 本地对口型 | 权重官方禁止商用，仅技术验证 |
| GPT-SoVITS / Fish-Speech | 声音克隆 | 声音授权风险，需线下法律闭环 |
| faster-whisper / sherpa-onnx | ASR | 弹幕场景优先用文本，ASR 非必需 |

---

## 7. 产品 PRD

### 7.1 产品定位
**一句话**：内容工厂是"数字人直播间的后方制片厂"——夜里自动把商品和话术变成一批合格切片，白天播出系统只管取用。

### 7.2 目标用户与故事
- **用户画像**：单人/小团队带货主播，有一台 Mac + 可选 4060 8G 或云显卡账号。
- **故事 1（批量）**：作为主播，我晚上导入 10 个 SKU，早上就有 112 条切片可用，不用逐条录。
- **故事 2（换价）**：作为运营，我改一个价格变量，所有相关切片自动重新生成。
- **故事 3（合规）**：作为合规负责人，我能在入库前看到广告法拦截记录和 5% 抽检队列。

### 7.3 优先级
- **P0**：A-F2 合规拦截、A-F6 统一编码、A-F8 质检、A-F9 合同、A-F13 断点续跑。
- **P1**：A-F1 变量槽、A-F7 双路线合成、A-F10 后端路由、A-F12 话题扩容。
- **P2**：A-F11 厂商 API 适配、A-F14 成本优化、A-F15 表达变体、A-F17 Web 控制台。
- **P3**：多形象批量管理、自动选题热点抓取。

### 7.4 非功能需求
| 维度 | 指标 |
|---|---|
| 吞吐 | 单晚 ≥200 条切片（20 条/批 × 10 批） |
| 合规 | 绝对化用语拦截率 100%（测试集 20 条） |
| 一致性 | 合同字段完整率 100%；8 类错误校验全通过 |
| 编码 | 100% 符合 UNIFIED_SPEC |
| 可恢复 | 任意阶段失败可断点续跑，单条失败不影响批次 |
| 成本 | 本地 GPU 优先，夜间跑；云卡按需开机不做 7×24 常驻 |

### 7.5 验收清单
- [ ] `python3 content_factory.py` 输出 20 发布 / 2 拦截
- [ ] `python3 content_contract.py` 8 类错误全部能报出
- [ ] `python3 alpha_compositor.py` 报出 4 类融合穿帮
- [ ] `python3 api_renderer.py` 4 后端合同结构一致
- [ ] `python3 topic_engine.py` 三组重复率对比正确（73.9% → 2.2%）
- [ ] `python3 scenario.py` 6/6 场景自测通过
- [ ] `python3 expression_variants.py` 三维降级正确（Vidu 3 表情 / 4060 全 neutral）
- [ ] `python3 resource_bundle.py` 6 条切片 → 12 关键词索引，CHECKSUM 校验通过
- [ ] `python3 content_console.py` 页面渲染正常，批量投料 5 条全部 published，一键打包成功
- [ ] 人工抽检队列可导出，5% 抽检有记录
- [ ] 授权书（形象/声音）为上线前置条件，系统内可登记状态

### 7.6 风险与未决
1. 厂商 API 改版会破坏适配层——需监控并保留本地 4060 退路。
2. alpha 切片体积大 3~8 倍，对象存储和 CDN 成本需单独核算。
3. LLM 生成话术仍需人工审核，不能全自动上线。
4. 授权/声音克隆的法律文件不在系统内闭环，必须线下完成。

---

## 8. 落地顺序
- **D1**：跑通 `content_factory.py` dry-run，确认八级状态机与拦截逻辑。
- **D2**：接真 TTS 和渲染后端，产 20 条真切片。
- **D3**：加 ffmpeg 归一化 + QC，验证 UNIFIED_SPEC 100% 达标。
- **D4**：接 alpha 合成，做 bake/alpha 各 5 条对比观感。
- **D5**：接入 Image 授权登记与人工抽检流程，形成批量生产闭环。
