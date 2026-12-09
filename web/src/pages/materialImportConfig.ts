/** 素材导入场景配置 —— 驱动前端向导的文件类型、元数据字段、校验规则 */
import React from 'react';
import type { SceneKey } from './ConsoleA';

/** 导入模式：常规场景导入 / 通用互动素材导入 */
export type ImportMode = 'scene' | 'general';

/** 通用互动素材导入的场景配置（网关页） */
export interface GeneralImportSceneConfig {
  key: 'general';
  label: '通用互动素材';
  description: '为各场景的 Bundle Group 导入通用互动视频（鞠躬、合十、微笑、比心、飞吻等）';
  icon: React.ReactNode;
}

/** 文件类型分组（用于上传区显示） */
export interface FileTypeGroup {
  /** 内部标识：video / audio / image / document */
  type: 'video' | 'audio' | 'image' | 'document';
  /** 显示标签 */
  label: string;
  /** accept 属性值 */
  accept: string;
  /** 单组最大文件数 */
  maxCount: number;
}

/** Clip 结构类型（Bundle 结构角色：开场/正片/退场/音乐） */
export type ClipStructType = 'opening' | 'main' | 'ending' | 'music';

/** Clip 阶段（用于调度匹配的切片环节） */
export type ClipPhase = 'opening' | 'demonstration' | 'interaction' | 'transition' | 'rhythm' | 'outro' | 'fallback';

/** Main 子类型：专用素材 / 通用互动素材 */
export type MainSubType = 'special' | 'general';

/** 元数据字段定义 */
export interface MetadataFieldDef {
  /** 字段 key（对应后端存储字段） */
  key: string;
  /** 显示标签 */
  label: string;
  /** 控件类型 */
  type: 'select' | 'text' | 'textarea' | 'checkbox' | 'number';
  /** 是否必填 */
  required: boolean;
  /** select 类型的选项 */
  options?: Array<{ value: string; label: string }>;
  /** 占位符 */
  placeholder?: string;
  /** 条件显示：返回 true 才渲染
   *  - 函数格式：(formData) => boolean
   *  - 对象格式：{ fieldKey: allowedValues[] } 如 { triggerType: ['user_enter', 'user_gift'] }
   */
  showWhen?: ((formData: Record<string, any>) => boolean) | Record<string, string[]>;
  /** 辅助提示 */
  hint?: string;
  /** 校验函数 */
  validate?: (value: any) => string | null;
}

/** Clip 结构类型的显示标签映射 */
export const CLIP_STRUCT_TYPE_LABELS: Record<ClipStructType, string> = {
  opening: '开场视频（静音，不参与调度）',
  main: '正片视频（静音，参与调度）',
  ending: '退场视频（静音，不参与调度）',
  music: '背景音乐（有声，一次性，不循环）',
};

/** Clip 阶段的显示标签映射 */
export const CLIP_PHASE_LABELS: Record<ClipPhase, string> = {
  opening: '开场',
  demonstration: '才艺展示',
  interaction: '互动/自然动作',
  transition: '转场/过渡',
  rhythm: '节奏控制',
  outro: '退场',
  fallback: '备用/异常',
};

/** Main 子类型的显示标签映射 */
export const MAIN_SUB_TYPE_LABELS: Record<MainSubType, string> = {
  special: '专用素材（舞蹈、乐器等，必填）',
  general: '通用互动（鞠躬、合十、比心等，可选）',
};

/** 才艺场景的 Bundle Group 预设（英文 code 用于版本号） */
export const TALENT_BUNDLE_GROUPS = [
  { name: '牵丝戏', code: 'qiansi_xi', description: '牵丝戏表演' },
  { name: '琵琶舞', code: 'pipa_wu', description: '琵琶舞表演' },
] as const;

/** Bundle Group 信息（用于通用素材导入选择目标分组） */
export interface BundleGroupInfo {
  name: string;
  bundle_version: string;
}

/** 场景导入完整配置 */
export interface SceneImportConfig {
  /** 场景 key（与 scenes.json 一致） */
  key: SceneKey;
  /** 场景中文名 */
  label: string;
  /** 场景描述（向导首页显示） */
  description: string;
  /** 接受的文件类型分组 */
  fileTypes: FileTypeGroup[];
  /** 总文件数上限 */
  maxTotalFiles: number;
  /** 单文件大小上限（字节） */
  maxFileSize: number;
  /** 元数据字段定义（按渲染顺序） */
  metadataFields: MetadataFieldDef[];
  /** 是否支持「批量应用到所有文件」 */
  supportsBatchApply: boolean;
  /** Bundle Group 列表（用于通用素材导入选择目标分组） */
  bundle_groups?: BundleGroupInfo[];
  /** 仅对视频文件显示元数据配置（才艺场景：音频为伴奏，不需单独配置） */
  videoOnlyMetadata?: boolean;
  /** Bundle 级字段（用于配置 manifest 中的 bundle 级字段，如 keywords、冷场景阈值等） */
  bundleFields?: MetadataFieldDef[];
}

/** 复用 ConsoleA 的分类标签 */
const CATEGORY_LABELS: Record<string, string> = {
  opening: '开场',
  introduction: '讲解/商品讲解',
  demonstration: '展示/商品展示',
  qa: '问答/互动问答',
  interaction: '互动/自然动作',
  transition: '转场/过渡转场',
  marketing: '营销/商品营销',
  rhythm: '节奏/节奏控制',
  fallback: '备用/异常备用',
  outro: '退场',
};

/** 通用互动触发事件类型（调度策略） */
export const GENERAL_TRIGGER_TYPES = [
  { value: 'user_enter', label: '用户进场', params: ['cooldown'] },
  { value: 'user_like', label: '用户点赞', params: ['accumulated_likes'] },
  { value: 'user_gift', label: '用户刷礼物', params: ['cooldown', 'accumulated_gifts'] },
  { value: 'user_share', label: '用户分享直播间', params: ['cooldown'] },
  { value: 'user_follow', label: '用户关注', params: ['cooldown'] },
] as const;

export type GeneralTriggerType = typeof GENERAL_TRIGGER_TYPES[number]['value'];
export type GeneralTriggerParams = {
  cooldown?: number;              // 冷却时间（秒）
  accumulated_likes?: number;     // 累计点赞数
  accumulated_gifts?: number;     // 累计礼物数
};

/** 将分类数组转为 select 选项 */
function toCategoryOptions(values: string[]) {
  return values.map((v) => ({ value: v, label: CATEGORY_LABELS[v] ?? v }));
}

/** 各场景的分类列表（复用 ConsoleA 的 SCENE_STRATEGY） */
const SCENE_CATEGORIES: Record<SceneKey, string[]> = {
  ecommerce: ['opening', 'introduction', 'demonstration', 'qa', 'interaction', 'transition', 'marketing', 'rhythm', 'fallback'],
  talent: ['opening', 'demonstration', 'interaction', 'transition', 'rhythm', 'outro', 'fallback'],
  chitchat: ['opening', 'interaction', 'qa', 'rhythm', 'fallback'],
  knowledge: ['opening', 'introduction', 'demonstration', 'qa', 'transition'],
  local: ['opening', 'introduction', 'demonstration', 'qa', 'marketing'],
  matrix: ['opening', 'interaction', 'rhythm', 'fallback'],
  general: ['interaction'],
};

/** 触发关键词 placeholder（复用 ConsoleA 的 SCENE_STRATEGY） */
const TRIGGER_PLACEHOLDERS: Record<SceneKey, string> = {
  ecommerce: '背后再看一下呗\n显瘦吗\n可以转身看看后面吗',
  talent: '点一首歌\n跳段舞\n换装\n再来一段',
  chitchat: '陪我聊聊\n今天有点累\n讲个故事',
  knowledge: '怎么入门\n举个例子\n再讲一遍',
  local: '地址在哪\n有什么套餐\n怎么走',
  matrix: '你是谁\n今天聊什么\n打个招呼',
  general: '谢谢\n感谢\n再见\n拜拜\n爱心\n比心',
};

/** 策略动作 placeholder */
const ACTION_PLACEHOLDERS: Record<SceneKey, string> = {
  ecommerce: '例如 show_back / qa_size / idle',
  talent: '例如 sing / dance / costume_change / encore',
  chitchat: '例如 greet / comfort / follow_up',
  knowledge: '例如 explain / example / summarize',
  local: '例如 show_store / show_package / route',
  matrix: '例如 identity / ice_break / loop',
  general: '例如 bow / pray / smile / heart / kiss',
};

/** 才艺场景策略动作选项（下拉选择） */
const TALENT_ACTION_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'sing', label: '唱歌' },
  { value: 'dance', label: '跳舞' },
  { value: 'instrument', label: '乐器演奏' },
  { value: 'costume_change', label: '换装' },
  { value: 'encore', label: '返场/再来一遍' },
  { value: 'intro', label: '自我介绍/开场白' },
  { value: 'interaction', label: '互动/游戏' },
  { value: 'special_skill', label: '特殊才艺' },
];

/** 构建单场景配置 */
function buildConfig(key: SceneKey, label: string, description: string, overrides: Partial<SceneImportConfig> = {}): SceneImportConfig {
  const categories = SCENE_CATEGORIES[key];

  // 基础字段（所有场景通用）
  const commonFields: MetadataFieldDef[] = [
    {
      key: 'clipCategory',
      label: '切片环节',
      type: 'select',
      required: true,
      options: toCategoryOptions(categories),
      placeholder: '请选择切片环节',
    },
    {
      key: 'action',
      label: '策略动作',
      type: key === 'talent' ? 'select' : 'text',
      required: true,
      options: key === 'talent' ? TALENT_ACTION_OPTIONS : undefined,
      placeholder: key === 'talent' ? '请选择策略动作' : ACTION_PLACEHOLDERS[key],
      hint: key === 'talent' ? '选择该素材的表演动作类型' : '用于调度引擎匹配的动作标识，建议使用英文下划线命名',
    },
    {
      key: 'intent',
      label: '调度意图',
      type: 'select',
      required: true,
      options: [
        { value: 'greeting', label: '问候/开场' },
        { value: 'feature', label: '功能/展示' },
        { value: 'thanks', label: '感谢/收尾' },
        { value: 'repeat', label: '重复/再来' },
        { value: 'general', label: '通用/闲聊' },
      ],
      placeholder: '请选择调度意图',
      hint: '对应事件预设的 intent，决定该切片响应哪类事件',
    },
    {
      key: 'role',
      label: '角色池',
      type: 'select',
      required: true,
      options: [
        { value: 'ack', label: '应答' },
        { value: 'core', label: '核心' },
        { value: 'tail', label: '收尾' },
        { value: 'repeat', label: '重复段' },
        { value: 'single', label: '单片段' },
      ],
      placeholder: '请选择角色池',
      hint: '决定切片在调度序列中的位置：ack→core→tail→repeat→single',
    },
    {
      key: 'triggerPhrases',
      label: '触发关键词',
      type: 'textarea',
      required: true,
      placeholder: TRIGGER_PLACEHOLDERS[key],
      hint: '换行或逗号分隔，最多 50 条；前端会自动去重去空',
    },
  ];

  // 才艺场景特有：clip_phase (切片阶段) + clip_struct_type (素材结构类型) + cold_scene_trigger_ms (冷场景触发阈值)
  const talentFields: MetadataFieldDef[] = key === 'talent'
    ? [
        {
          key: 'clip_phase',
          label: '切片环节（必填）',
          type: 'select',
          required: true,
          options: [
            { value: 'opening', label: '开场' },
            { value: 'demonstration', label: '才艺展示' },
            { value: 'interaction', label: '互动/自然动作' },
            { value: 'transition', label: '转场/过渡' },
            { value: 'rhythm', label: '节奏控制' },
            { value: 'outro', label: '退场' },
            { value: 'fallback', label: '备用/异常' },
          ],
          placeholder: '请选择切片环节',
          hint: '用于调度引擎匹配的切片环节分类',
        },
        {
          key: 'clip_struct_type',
          label: '素材结构类型（必填）',
          type: 'select',
          required: true,
          options: [
            { value: 'opening', label: '开场视频（静音，不参与调度）' },
            { value: 'main', label: '正片视频（静音，参与调度）' },
            { value: 'ending', label: '退场视频（静音，不参与调度）' },
            { value: 'music', label: '背景音乐（有声，一次性，不循环）' },
          ],
          placeholder: '请选择素材结构类型',
          hint: '定义素材在 Bundle 中的结构角色：开场/正片/退场为视频静音；音乐为音频有声',
        },
        {
          key: 'cold_scene_trigger_ms',
          label: '冷场景触发阈值（毫秒）',
          type: 'number',
          required: true,
          placeholder: '5000',
          hint: '音乐剩余时长小于等于此值时触发冷场景切换，默认 5000ms (5秒)',
        },
      ]
    : [];

  // 电商显示衔接姿势
  const poseFields: MetadataFieldDef[] = key === 'ecommerce'
    ? [
        { key: 'inPose', label: '入姿势', type: 'text', required: false, placeholder: '例如：站立、坐姿、走入画面' },
        { key: 'outPose', label: '出姿势', type: 'text', required: false, placeholder: '例如：鞠躬、转身离场、淡出' },
      ]
    : [];

  // 电商、本地生活显示「含可变信息」
  const variableField: MetadataFieldDef[] = ['ecommerce', 'local'].includes(key)
    ? [
        {
          key: 'hasVariableInfo',
          label: '含可变信息（价格/库存/优惠/倒计时）',
          type: 'checkbox',
          required: false,
          hint: '勾选后该切片会被合规门禁拦截，请改用商品数据图层动态注入',
        },
      ]
    : [];

  // 除知识、矩阵号外显示「允许打断」
  const interruptibleField: MetadataFieldDef[] = !['knowledge', 'matrix'].includes(key)
    ? [
        {
          key: 'interruptible',
          label: '允许高优先级弹幕打断',
          type: 'checkbox',
          required: false,
          hint: '开启后，高优先级事件（如大额礼物）可打断当前切片播放',
        },
      ]
    : [];

  // 电商特有：商品 SKU 关联
  const skuField: MetadataFieldDef[] = key === 'ecommerce'
    ? [
        {
          key: 'productId',
          label: '关联商品 SKU',
          type: 'select',
          required: false,
          options: [], // 运行时从 /api/status 产品目录动态填充
          placeholder: '请选择商品（可选）',
          hint: '留空则为通用切片，不绑定特定商品',
        },
      ]
    : [];

  // 知识讲解特有：讲解深度
  const depthField: MetadataFieldDef[] = key === 'knowledge'
    ? [
        {
          key: 'depth',
          label: '讲解深度',
          type: 'select',
          required: false,
          options: [
            { value: 'beginner', label: '入门' },
            { value: 'intermediate', label: '进阶' },
            { value: 'advanced', label: '高阶' },
          ],
          placeholder: '请选择讲解深度',
        },
      ]
    : [];

  // 本地生活特有：门店/套餐
  const localFields: MetadataFieldDef[] = key === 'local'
    ? [
        { key: 'storeName', label: '门店名称', type: 'text', required: false, placeholder: '例如：王记烤鸭' },
        { key: 'package', label: '团购套餐', type: 'text', required: false, placeholder: '例如：双人套餐 99 元' },
      ]
    : [];

  const fields = [
    ...commonFields,
    ...talentFields,
    ...poseFields,
    ...skuField,
    ...localFields,
    ...depthField,
    ...variableField,
    ...interruptibleField,
  ];

  return {
    key,
    label,
    description,
    fileTypes: [
      { type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 20 },
    ],
    maxTotalFiles: 20,
    maxFileSize: 500 * 1024 * 1024, // 500MB
    metadataFields: fields,
    supportsBatchApply: true,
    ...overrides,
  };
}

/** 所有场景的导入配置表 */
export const SCENE_IMPORT_CONFIGS: Record<SceneKey, SceneImportConfig> = {
  ecommerce: buildConfig('ecommerce', '电商带货', '商品讲解、展示、营销切片；需关联商品 SKU，支持价格/库存可变信息图层', {
    fileTypes: [
      { type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 20 },
      { type: 'image', label: '商品图片', accept: 'image/jpeg,image/png,image/webp', maxCount: 30 },
    ],
    maxTotalFiles: 30,
  }),
  talent: buildConfig('talent', '达人才艺', '歌舞、乐器、才艺展示切片；支持音乐文件单独上传并关联到视频', {
    fileTypes: [
      { type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 20 },
      { type: 'audio', label: '音乐/伴奏', accept: 'audio/mpeg,audio/mp3,audio/wav,audio/ogg,audio/aac', maxCount: 20 },
    ],
    maxTotalFiles: 20,
    // 才艺场景仅保留：clip_phase、clip_struct_type（作为 per-file 元数据）
    metadataFields: buildConfig('talent', '', '').metadataFields
      .filter((f) => ['clip_phase', 'clip_struct_type'].includes(f.key))
      .map((f) => {
        if (f.key === 'clip_phase') return { ...f, required: true };
        if (f.key === 'clip_struct_type') return { ...f, required: true };
        return f;
      }),
    // 标记：才艺场景仅对视频文件显示元数据配置
    videoOnlyMetadata: true,
    // 才艺场景不支持批量应用，每个视频单独配置
    supportsBatchApply: false,
    // Bundle 级字段（在 MetadataForm 之外单独渲染，与 keywords 同级）
    bundleFields: [
      {
        key: 'bundle_group_name',
        label: '节目/曲目名称（用于分组与切片命名）',
        type: 'text',
        required: true,
        placeholder: '例如: 怎么说我不爱你DJ版（默认自动取自上传的音频文件名）',
        hint: '用于生成独立 Bundle 分组与切片前缀，避免覆盖已有曲目',
      },
      {
        key: 'bundle_keywords',
        label: 'Bundle 关键词（逗号分隔，用于冷场景触发）',
        type: 'text',
        required: true,
        placeholder: '例如: 欢迎,开场,互动,才艺,退场',
        hint: '输入逗号分隔的关键词，用于生成 manifest 中的 keywords 字段',
      },
      {
        key: 'cold_scene_trigger_ms',
        label: '冷场景触发阈值（毫秒）',
        type: 'number',
        required: true,
        placeholder: '5000',
        hint: '音乐剩余时长小于等于此值时触发冷场景切换，默认 5000ms (5秒)',
      },
    ],
  }),
  chitchat: buildConfig('chitchat', '闲聊互动', '陪聊、情绪回应、开场白切片；轻量级、高频复用', {
    fileTypes: [{ type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 20 }],
  }),
  knowledge: buildConfig('knowledge', '知识讲解', '课程讲解、知识点拆解、示例演示切片；按深度分级，避免高频打断', {
    fileTypes: [
      { type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 20 },
      { type: 'document', label: '讲义/课件', accept: 'application/pdf,.ppt,.pptx,.doc,.docx', maxCount: 10 },
    ],
    maxTotalFiles: 20,
  }),
  local: buildConfig('local', '本地生活', '门店探店、套餐展示、路线引导切片；支持门店/套餐信息可变图层', {
    fileTypes: [
      { type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 20 },
      { type: 'image', label: '门店/环境图', accept: 'image/jpeg,image/png,image/webp', maxCount: 20 },
    ],
    maxTotalFiles: 25,
  }),
  matrix: buildConfig('matrix', '矩阵号', '统一身份、低延迟循环切片；强调一致性与批量复用', {
    fileTypes: [{ type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 50 }],
    maxTotalFiles: 50,
  }),
  general: buildConfig('general', '通用互动素材', '为各场景的 Bundle Group 导入通用互动视频/音频，按触发事件类型配置调度策略', {
    fileTypes: [
      { type: 'video', label: '视频文件', accept: 'video/mp4,video/webm,video/quicktime', maxCount: 20 },
      { type: 'audio', label: '音频文件', accept: 'audio/mpeg,audio/mp3,audio/wav,audio/ogg,audio/aac', maxCount: 20 },
    ],
    maxTotalFiles: 20,
    metadataFields: [
      {
        key: 'triggerType',
        label: '触发事件类型（必填）',
        type: 'select',
        required: true,
        options: GENERAL_TRIGGER_TYPES.map(t => ({ value: t.value, label: t.label })),
        placeholder: '请选择触发事件类型',
        hint: '选择该素材响应的互动事件类型',
      },
      // 冷却时间参数（用户进场、用户刷礼物、用户分享直播间、用户关注）
      {
        key: 'cooldown',
        label: '冷却时间（秒）',
        type: 'number',
        required: false,
        placeholder: '例如：30',
        hint: '同一素材两次播放之间的最小间隔，0 表示无冷却',
        showWhen: (formData) => ['user_enter', 'user_gift', 'user_share', 'user_follow'].includes(formData?.triggerType),
      },
      // 累计点赞数参数（用户点赞）
      {
        key: 'accumulated_likes',
        label: '累计点赞数',
        type: 'number',
        required: false,
        placeholder: '例如：10',
        hint: '达到该点赞数时触发播放，0 表示每次点赞都触发',
        showWhen: (formData) => formData?.triggerType === 'user_like',
      },
      // 累计礼物数参数（用户刷礼物）
      {
        key: 'accumulated_gifts',
        label: '累计礼物数',
        type: 'number',
        required: false,
        placeholder: '例如：5',
        hint: '达到该礼物数时触发播放，配合冷却时间使用',
        showWhen: (formData) => formData?.triggerType === 'user_gift',
      },
      // 触发关键词（选填，保留兼容性）
      {
        key: 'triggerPhrases',
        label: '触发关键词（选填）',
        type: 'textarea',
        required: false,
        placeholder: '谢谢\n感谢\n再见\n拜拜\n爱心\n比心',
        hint: '备用触发词，换行或逗号分隔，最多 50 条；可留空',
      },
    ],
    supportsBatchApply: false,
  }),
};

/** 获取场景配置（供前端向导使用） */
export function getSceneImportConfig(sceneKey: SceneKey): SceneImportConfig {
  return SCENE_IMPORT_CONFIGS[sceneKey];
}

/** 获取所有场景配置列表（供场景选择页使用） */
export function getAllSceneImportConfigs(): SceneImportConfig[] {
  return Object.values(SCENE_IMPORT_CONFIGS);
}

/** 解析触发关键词文本为数组（复用 ConsoleA 逻辑） */
export function parseTriggerPhrases(raw: string): string[] {
  return raw
    .split(/[\n,，]/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0)
    .slice(0, 50);
}

/** 校验文件类型是否匹配场景配置 */
export function validateFileType(file: File, config: SceneImportConfig): string | null {
  const matched = config.fileTypes.find((ft) => {
    const accepts = ft.accept.split(',').map((a) => a.trim());
    return accepts.some((accept) => {
      if (accept.startsWith('.')) return file.name.toLowerCase().endsWith(accept.toLowerCase());
      if (accept.endsWith('/*')) return file.type.startsWith(accept.slice(0, -1));
      return file.type === accept;
    });
  });
  return matched ? null : `文件类型不受支持：${file.name} (${file.type || '未知类型'})`;
}

/** 校验文件大小 */
export function validateFileSize(file: File, maxSize: number): string | null {
  return file.size <= maxSize ? null : `文件过大：${file.name} (${(file.size / 1024 / 1024).toFixed(1)}MB > ${maxSize / 1024 / 1024}MB)`;
}