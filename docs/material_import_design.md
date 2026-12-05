# 素材导入功能设计文档

## 1. 需求概述

在 web 控制台顶部导航新增「素材导入」独立 Tab，实现**按场景区分的素材导入**功能：
- 用户先选择场景，不同场景导入的素材类型、元数据字段不同
- 复用现有 6 个场景：电商带货、达人才艺、闲聊互动、知识讲解、本地生活、矩阵号

## 2. 场景导入配置表

基于现有 `ConsoleA.tsx` 的 `SCENE_STRATEGY` 和 `SCENE_FIELDS` 扩展：

| 场景 | 素材文件类型 | 必填元数据字段 | 可选元数据字段 |
|------|-------------|----------------|----------------|
| **达人才艺** | 视频、音乐 | 切片环节、策略动作、触发关键词 | 衔接姿势(入/出)、允许打断 |
| **电商带货** | 视频、图片 | 切片环节、策略动作、触发关键词、商品SKU | 衔接姿势、含可变信息、允许打断 |
| **闲聊互动** | 视频 | 切片环节、策略动作、触发关键词 | 允许打断 |
| **知识讲解** | 视频、文档 | 切片环节、策略动作、触发关键词 | - |
| **本地生活** | 视频、图片 | 切片环节、策略动作、触发关键词 | 含可变信息 |
| **矩阵号** | 视频 | 切片环节、策略动作、触发关键词 | - |

### 字段定义
- **切片环节**：复用现有 `clipCategory` 下拉选项（每个场景有各自的分类列表）
- **策略动作**：文本输入，placeholder 提示示例（如 `sing/dance/costume_change`）
- **触发关键词**：多行文本，换行或逗号分隔，最多 50 条
- **衔接姿势**：入姿势、出姿势（仅才艺、电商显示）
- **含可变信息**：复选框（仅电商、本地生活显示）
- **允许打断**：复选框（除知识、矩阵号外显示）

## 3. 前端架构

### 3.1 文件结构
```
web/src/
├── pages/
│   ├── MaterialImport.tsx    # 新增：素材导入主页面
│   └── index.ts              # 导出新页面
├── components/
│   ├── SceneSelector.tsx     # 新增：场景选择器（可复用 ConsoleB 的逻辑）
│   ├── MaterialUploader.tsx  # 新增：素材文件上传组件
│   └── MetadataForm.tsx      # 新增：元数据表单（动态字段）
├── types.ts                  # 新增类型定义
└── lib/api.ts                # 新增导入 API 调用
```

### 3.2 核心组件

#### MaterialImport.tsx (主页面)
```tsx
// 状态机：sceneSelection -> fileUpload -> metadata -> confirm
type ImportStep = 'scene' | 'files' | 'metadata' | 'confirm';

// 场景配置驱动 UI
interface SceneImportConfig {
  key: SceneKey;
  label: string;
  acceptedFileTypes: string[];      // ['video/mp4', 'audio/mpeg', 'image/*']
  fileTypeLabels: string[];         // ['视频文件', '音乐文件']
  maxFiles: number;
  metadataFields: MetadataFieldDef[];
}

interface MetadataFieldDef {
  key: string;
  label: string;
  type: 'select' | 'text' | 'textarea' | 'checkbox';
  required: boolean;
  options?: { value: string; label: string }[];  // select 用
  placeholder?: string;
  showWhen?: (formData: Record<string, any>) => boolean;  // 条件显示
}
```

#### 场景配置常量 (复用/扩展 ConsoleA 的 SCENE_STRATEGY)
```tsx
const SCENE_IMPORT_CONFIG: Record<SceneKey, SceneImportConfig> = {
  talent: {
    key: 'talent',
    label: '达人才艺',
    acceptedFileTypes: ['video/mp4', 'video/webm', 'audio/mpeg', 'audio/mp3', 'audio/wav'],
    fileTypeLabels: ['视频文件', '音乐文件'],
    maxFiles: 20,
    metadataFields: [
      { key: 'clipCategory', label: '切片环节', type: 'select', required: true, options: talentCategories },
      { key: 'action', label: '策略动作', type: 'text', required: true, placeholder: '例如 sing / dance / costume_change' },
      { key: 'triggerPhrases', label: '触发关键词', type: 'textarea', required: true, placeholder: '点一首歌\n跳段舞\n换装' },
      { key: 'inPose', label: '入姿势', type: 'text', required: false },
      { key: 'outPose', label: '出姿势', type: 'text', required: false },
      { key: 'interruptible', label: '允许高优先级弹幕打断', type: 'checkbox', required: false },
    ],
  },
  ecommerce: { ... },
  chitchat: { ... },
  knowledge: { ... },
  local: { ... },
  matrix: { ... },
};
```

### 3.3 交互流程

```
┌─────────────────────────────────────────────────────────────┐
│ 素材导入                                                    │
├─────────────────────────────────────────────────────────────┤
│ Step 1: 选择场景                                            │
│  ┌─────┐ ┌─────┐ ┌─────┐ ┌─────┐ ┌─────┐ ┌─────┐           │
│  │电商带货│ │达人才艺│ │闲聊互动│ │知识讲解│ │本地生活│ │矩阵号│  ← 卡片式选择
│  └─────┘ └─────┘ └─────┘ └─────┘ └─────┘ └─────┘           │
│                    [下一步]                                   │
├─────────────────────────────────────────────────────────────┤
│ Step 2: 上传素材文件 (根据场景显示接受的文件类型)           │
│  ┌─────────────────────────────────────────────────────┐   │
│  │ 拖拽或点击上传：视频文件、音乐文件                    │   │
│  │ 已选择: 3 个文件 (共 45.2 MB)                        │   │
│  │ [文件列表：缩略图、名称、大小、移除按钮]              │   │
│  └─────────────────────────────────────────────────────┘   │
│  [上一步] [下一步]                                           │
├─────────────────────────────────────────────────────────────┤
│ Step 3: 填写元数据 (动态表单，每个文件可单独设置或批量应用) │
│  ┌─────────────────────────────────────────────────────┐   │
│  │ ☑ 批量应用到所有文件                                 │   │
│  │ 切片环节 ▼  策略动作 [______]  触发关键词 [________] │   │
│  │ 入姿势 [____] 出姿势 [____]  ☐ 允许打断              │   │
│  └─────────────────────────────────────────────────────┘   │
│  [上一步] [下一步]                                           │
├─────────────────────────────────────────────────────────────┤
│ Step 4: 确认导入                                            │
│  显示汇总：场景、文件列表、元数据 → [确认导入]              │
└─────────────────────────────────────────────────────────────┘
```

## 4. 后端 API 设计

### 4.1 新增路由 (src/console/routes.py)
```python
_RULES: tuple[_Rule, ...] = (
    ...
    _Rule("/api/material/import", "B"),        # 素材导入
    _Rule("/api/material/scenes", "B", allow_retry=True),  # 获取场景导入配置
    ...
)
```

### 4.2 API 端点 (src/broadcast_director/api.py)

#### GET /api/material/scenes
返回前端需要的场景导入配置（文件类型、元数据字段定义等）

#### POST /api/material/import
```json
{
  "scene": "talent",
  "materials": [
    {
      "file_name": "dance_01.mp4",
      "file_type": "video",
      "file_size": 1024000,
      "file_data": "base64...",  // 或使用 multipart/form-data
      "metadata": {
        "clipCategory": "demonstration",
        "action": "dance",
        "triggerPhrases": ["跳段舞", "来个舞蹈"],
        "inPose": "站立",
        "outPose": "鞠躬",
        "interruptible": true
      }
    }
  ],
  "request_id": "web-import-123456"
}
```

响应：
```json
{
  "accepted": true,
  "imported_count": 3,
  "bundle_version": "v-talent-xxx",
  "clips": [
    { "clip_id": "xxx", "clip_category": "demonstration", "action": "dance" }
  ]
}
```

### 4.3 处理逻辑
1. 验证场景是否存在且已配置 bundle
2. 验证文件类型、大小
3. 将文件保存到临时目录
4. 生成切片契约，写入 bundle 目录结构
5. 调用现有 `bundle_importer.import_bundle` 或类似逻辑注册到 B 侧
6. 返回导入结果

## 5. 复用现有代码

### 复用点
- **场景定义**：`config/scenes.json` + `config/scene_events/*.json`
- **分类选项**：`ConsoleA.tsx` 的 `SCENE_STRATEGY[scene].categories`
- **字段验证**：`ConsoleA.tsx` 的 `allowedCategory`、`parseTriggerPhrases`
- **文件转 DataURI**：`ConsoleA.tsx` 的 `fileToDataUri`、`fileToText`
- **API 调用**：`web/src/lib/api.ts` 的 `post`、`get`
- **UI 组件**：`Card`、`Field`、`Stat`、`ErrorText`、`btn` 样式

### 新增点
- 场景导入配置常量 `SCENE_IMPORT_CONFIG`
- 分步向导式页面组件
- 文件上传预览组件
- 动态元数据表单组件
- 后端导入处理逻辑

## 6. 实现步骤

1. **类型定义** - `web/src/types.ts` 新增 `MaterialImportConfig` 等类型
2. **场景配置常量** - `web/src/pages/materialImportConfig.ts` 定义各场景导入配置
3. **API 客户端** - `web/src/lib/api.ts` 新增 `importMaterial`、`getMaterialScenes`
4. **组件开发** - `SceneSelector`、`MaterialUploader`、`MetadataForm`
5. **主页面** - `MaterialImport.tsx` 组装向导流程
6. **路由注册** - `App.tsx` 新增 `material` view，`types.ts` 新增 View 类型
7. **导航栏** - `Shell.tsx` NAV 数组新增 `material` 项
8. **后端路由** - `routes.py` 新增 `/api/material/*` 路由
9. **后端处理** - `api.py` 新增 GET/POST 端点，复用 `bundle_importer` 逻辑
10. **样式调整** - 按需补充 `global.css`

## 7. 验收标准

- [ ] 顶部导航显示「素材导入」Tab，点击进入独立页面
- [ ] 场景选择页显示 6 个场景卡片，点击选中高亮
- [ ] 选中场景后，文件上传区显示该场景接受的文件类型
- [ ] 拖拽/点击上传文件，显示文件列表（缩略图、名称、大小、移除）
- [ ] 进入元数据步骤，表单字段随场景动态渲染（才艺场景含：切片环节、策略动作、触发关键词、衔接姿势、允许打断）
- [ ] 支持「批量应用到所有文件」勾选
- [ ] 确认页汇总显示正确，点击导入调用后端 API
- [ ] 导入成功后提示并可查看导入的切片信息
- [ ] 后端正确持久化素材并关联到对应场景的 bundle