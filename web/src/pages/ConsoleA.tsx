import { useEffect, useState } from 'react';
import { ApiError, get, post } from '../lib/api';
import type { GeneratePayload, SceneParamsPayload, StatusA, SSEEvent } from '../types';
import { Card, ErrorText, Stat } from '../components/ui';

export type SceneKey = 'ecommerce' | 'talent' | 'chitchat' | 'knowledge' | 'local' | 'matrix' | 'general';

interface SceneForm {
  theme: string;
  person: string;
  product: string;
  hostIntro: string;
  skuCsv: string;
  skuId: string;
  storeImage: string;
  count: number;
  productPrice: string;
  promoPrice: string;
  productIntro: string;
  music: string;
  chatTopic: string;
  chatTone: string;
  courseTopic: string;
  keyPoints: string;
  depth: string;
  storeName: string;
  address: string;
  package: string;
  roomCount: number;
  suffix: string;
  productId: string;
  clipCategory: string;
  action: string;
  triggerPhrases: string;
  hasVariableInfo: boolean;
  interruptible: boolean;
  inPose: string;
  outPose: string;
  background: string;
}

interface CategoryOption {
  value: string;
  label: string;
}

const CATEGORY_LABELS: Record<string, string> = {
  opening: '开场',
  introduction: '讲解',
  demonstration: '展示',
  qa: '问答',
  interaction: '互动',
  transition: '转场',
  marketing: '营销',
  rhythm: '节奏',
  fallback: '备用',
};

function categories(values: string[]): CategoryOption[] {
  return values.map((value) => ({ value, label: CATEGORY_LABELS[value] ?? value }));
}

interface StrategyConfig {
  showProduct: boolean;
  categories: CategoryOption[];
  actionPlaceholder: string;
  triggerPlaceholder: string;
  showPoses: boolean;
  showVariableInfo: boolean;
  showInterruptible: boolean;
  hint: string;
}

const SCENE_STRATEGY: Record<SceneKey, StrategyConfig> = {
  ecommerce: {
    showProduct: true,
    categories: [
      { value: 'opening', label: '开场' },
      { value: 'introduction', label: '商品讲解' },
      { value: 'demonstration', label: '商品展示' },
      { value: 'qa', label: '互动问答' },
      { value: 'interaction', label: '自然动作' },
      { value: 'transition', label: '过渡转场' },
      { value: 'marketing', label: '商品营销' },
      { value: 'rhythm', label: '节奏控制' },
      { value: 'fallback', label: '异常备用' },
    ],
    actionPlaceholder: '例如 show_back / qa_size / idle',
    triggerPlaceholder: '背后再看一下呗 / 显瘦吗 / 可以转身看看后面吗',
    showPoses: true,
    showVariableInfo: true,
    showInterruptible: true,
    hint: '带货切片按商品与话术环节标注；价格、库存、优惠等可变信息不得写入脚本。',
  },
  talent: {
    showProduct: false,
    categories: categories([
      'opening', 'demonstration', 'interaction', 'transition', 'rhythm', 'fallback',
    ]),
    actionPlaceholder: '例如 sing / dance / costume_change / encore',
    triggerPlaceholder: '点一首歌 / 跳段舞 / 换装 / 再来一段',
    showPoses: true,
    showVariableInfo: false,
    showInterruptible: true,
    hint: '才艺切片按节目环节与触发问法标注；音乐名填写在场景参数，不绑定商品。',
  },
  chitchat: {
    showProduct: false,
    categories: categories(['opening', 'interaction', 'qa', 'rhythm', 'fallback']),
    actionPlaceholder: '例如 greet / comfort / follow_up',
    triggerPlaceholder: '陪我聊聊 / 今天有点累 / 讲个故事',
    showPoses: false,
    showVariableInfo: false,
    showInterruptible: true,
    hint: '陪聊切片以情绪回应和追问为主，不绑定商品或可变信息。',
  },
  knowledge: {
    showProduct: false,
    categories: categories(['opening', 'introduction', 'demonstration', 'qa', 'transition']),
    actionPlaceholder: '例如 explain / example / summarize',
    triggerPlaceholder: '怎么入门 / 举个例子 / 再讲一遍',
    showPoses: false,
    showVariableInfo: false,
    showInterruptible: false,
    hint: '知识切片按讲解环节与知识点问答标注，避免高频打断。',
  },
  local: {
    showProduct: false,
    categories: categories(['opening', 'introduction', 'demonstration', 'qa', 'marketing']),
    actionPlaceholder: '例如 show_store / show_package / route',
    triggerPlaceholder: '地址在哪 / 有什么套餐 / 怎么走',
    showPoses: false,
    showVariableInfo: true,
    showInterruptible: false,
    hint: '本地生活切片可标注门店与套餐信息；套餐价格属于可变信息时不要写入脚本。',
  },
  matrix: {
    showProduct: false,
    categories: categories(['opening', 'interaction', 'rhythm', 'fallback']),
    actionPlaceholder: '例如 identity / ice_break / loop',
    triggerPlaceholder: '你是谁 / 今天聊什么 / 打个招呼',
    showPoses: false,
    showVariableInfo: false,
    showInterruptible: false,
    hint: '矩阵号切片强调统一身份与低延迟循环，不绑定单一商品。',
  },
  general: {
    showProduct: false,
    categories: categories(['interaction']),
    actionPlaceholder: '例如 bow / pray / smile / heart / kiss',
    triggerPlaceholder: '谢谢 / 感谢 / 再见 / 拜拜 / 爱心 / 比心',
    showPoses: false,
    showVariableInfo: false,
    showInterruptible: true,
    hint: '通用互动素材：鞠躬、合十、微笑、比心、飞吻等，导入后自动归入各场景的 Bundle Group。',
  },
};

function allowedCategory(scene: SceneKey, value: string): string {
  return SCENE_STRATEGY[scene].categories.some((item) => item.value === value) ? value : '';
}

function parseTriggerPhrases(raw: string): string[] {
  return raw.split(/[\n,，]/).map((item) => item.trim()).filter((item) => item.length > 0).slice(0, 50);
}

type FieldKind = 'text' | 'textarea' | 'number' | 'image' | 'csv';

interface FieldDef {
  key: keyof SceneForm;
  label: string;
  kind: FieldKind;
  placeholder?: string;
}

const SCENES: { key: SceneKey; label: string }[] = [
  { key: 'ecommerce', label: '电商带货' },
  { key: 'talent', label: '达人才艺' },
  { key: 'chitchat', label: '闲聊互动' },
  { key: 'knowledge', label: '知识讲解' },
  { key: 'local', label: '本地生活' },
  { key: 'matrix', label: '矩阵号' },
  { key: 'general', label: '通用互动素材' },
];

const SCENE_FIELDS: Record<SceneKey, FieldDef[]> = {
  ecommerce: [
    { key: 'person', label: '主播人物形象', kind: 'image' },
    { key: 'hostIntro', label: '主播介绍', kind: 'textarea', placeholder: '输入主播身份、风格与专业背景等介绍信息' },
    { key: 'product', label: '商品图', kind: 'image' },
    { key: 'skuCsv', label: '商品SKU文件（CSV）', kind: 'csv' },
    { key: 'productPrice', label: '商品价格', kind: 'text', placeholder: '例如：199 元' },
    { key: 'promoPrice', label: '促销价', kind: 'text', placeholder: '例如：129 元' },
    { key: 'productIntro', label: '商品介绍', kind: 'textarea', placeholder: '输入商品卖点与介绍' },
  ],
  talent: [
    { key: 'person', label: '主播形象', kind: 'image' },
    { key: 'background', label: '背景', kind: 'image' },
    { key: 'music', label: '音乐（名称或 URL）', kind: 'text', placeholder: '例如：舞蹈曲名或 https://...' },
  ],
  chitchat: [
    { key: 'person', label: '人物形象', kind: 'image' },
    { key: 'chatTopic', label: '聊天主题', kind: 'text', placeholder: '例如：下班放松' },
    { key: 'chatTone', label: '语气风格', kind: 'text', placeholder: '例如：温柔、幽默' },
  ],
  knowledge: [
    { key: 'person', label: '人物形象', kind: 'image' },
    { key: 'courseTopic', label: '课程主题', kind: 'text', placeholder: '例如：Python 入门' },
    { key: 'keyPoints', label: '知识点要点', kind: 'textarea', placeholder: '每行或每句一个要点' },
    { key: 'depth', label: '讲解深度', kind: 'text', placeholder: '例如：入门、进阶' },
  ],
  local: [
    { key: 'person', label: '人物形象', kind: 'image' },
    { key: 'storeImage', label: '门店图片', kind: 'image' },
    { key: 'storeName', label: '门店名称', kind: 'text' },
    { key: 'address', label: '地址', kind: 'text' },
    { key: 'package', label: '团购套餐', kind: 'text', placeholder: '例如：双人套餐 99 元' },
  ],
  matrix: [
    { key: 'person', label: '人物形象', kind: 'image' },
    { key: 'theme', label: '统一主题', kind: 'text' },
    { key: 'roomCount', label: '房间/账号数量', kind: 'number' },
    { key: 'suffix', label: '差异化后缀', kind: 'text', placeholder: '例如：-直播间A' },
  ],
  general: [
    { key: 'person', label: '人物形象', kind: 'image' },
    { key: 'clipCategory', label: '切片环节', kind: 'text', placeholder: '固定为 interaction' },
    { key: 'action', label: '互动动作', kind: 'text', placeholder: '例如：bow / pray / smile / heart / kiss' },
  ],
};

function emptyForm(): SceneForm {
  return {
    theme: '', person: '', product: '', hostIntro: '', skuCsv: '', skuId: '',
    storeImage: '', count: 2,
    productPrice: '', promoPrice: '', productIntro: '', music: '',
    chatTopic: '', chatTone: '', courseTopic: '', keyPoints: '', depth: '',
    storeName: '', address: '', package: '', roomCount: 1, suffix: '',
    productId: '', clipCategory: '', action: '', triggerPhrases: '',
    hasVariableInfo: false, interruptible: false, inPose: '', outPose: '',
    background: '',
  };
}

function fileToDataUri(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error(`读取图片失败: ${file.name}`));
    reader.readAsDataURL(file);
  });
}

function fileToText(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ''));
    reader.onerror = () => reject(new Error(`读取 CSV 失败: ${file.name}`));
    reader.readAsText(file, 'UTF-8');
  });
}

interface SkuOption {
  id: string;
  name: string;
}

function normalizeHeader(value: string): string {
  return value.trim().replace(/^\uFEFF/, '').toLowerCase().replace(/[\s_-]/g, '');
}

const SKU_CODE_HEADERS = ['sku编码', 'sku码', '商品编码', '货号', 'skuid', 'sku', 'skucode'];
const SKU_NAME_HEADERS = ['商品名称', '商品名', '商品', '名称', 'name', 'title'];

function parseCsvTable(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  const source = text.replace(/^\uFEFF/, '');
  for (let i = 0; i < source.length; i += 1) {
    const ch = source[i];
    if (quoted) {
      if (ch === '"' && source[i + 1] === '"') {
        cell += '"';
        i += 1;
      } else if (ch === '"') {
        quoted = false;
      } else {
        cell += ch;
      }
    } else if (ch === '"' && cell === '') {
      quoted = true;
    } else if (ch === ',') {
      row.push(cell);
      cell = '';
    } else if (ch === '\n') {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = '';
    } else if (ch !== '\r') {
      cell += ch;
    }
  }
  if (cell !== '' || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}

function parseSkuOptions(text: string): SkuOption[] {
  const [headers = [], ...rows] = parseCsvTable(text);
  const normalized = headers.map(normalizeHeader);
  const codeIndex = SKU_CODE_HEADERS.map((h) => normalized.indexOf(h)).find((i) => i >= 0) ?? -1;
  const nameIndex = SKU_NAME_HEADERS.map((h) => normalized.indexOf(h)).find((i) => i >= 0) ?? -1;
  if (codeIndex < 0 && nameIndex < 0) return [];
  return rows.filter((row) => row.some((cell) => cell.trim() !== '')).map((row, index) => {
    const code = codeIndex >= 0 ? (row[codeIndex] ?? '').trim() : '';
    const name = nameIndex >= 0 ? (row[nameIndex] ?? '').trim() : '';
    const id = code || name || `row-${index + 1}`;
    return { id, name: name || id };
  });
}

export function ConsoleA({ onAssetsChanged: _onAssetsChanged }: { onAssetsChanged: () => void }) {
  const [status, setStatus] = useState<StatusA | null>(null);
  const [forms, setForms] = useState<Record<SceneKey, SceneForm>>(() => ({
    ecommerce: emptyForm(), talent: emptyForm(), chitchat: emptyForm(),
    knowledge: emptyForm(), local: emptyForm(), matrix: emptyForm(), general: emptyForm(),
  }));
  const [activeScene, setActiveScene] = useState<SceneKey>('ecommerce');
  const [batchCount, setBatchCount] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState('');
  const strategy = SCENE_STRATEGY[activeScene];
  const sceneLabel = SCENES.find((scene) => scene.key === activeScene)?.label ?? activeScene;

  const refresh = async () => {
    try {
      setStatus(await get<StatusA>('/api/status?profile=A'));
      setError('');
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    }
  };

  useEffect(() => {
    void refresh();
  }, []);

  const run = async (action: () => Promise<unknown>, onSuccess?: () => void) => {
    setBusy(true);
    setError('');
    setResult('');
    try {
      const data = await action();
      setResult(JSON.stringify(data, null, 2));
      onSuccess?.();
      await refresh();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const updateField = (key: keyof SceneForm, value: string | number | boolean) => {
    setForms((current) => ({
      ...current,
      [activeScene]: { ...current[activeScene], [key]: value },
    }));
  };

  const generate = async () => {
    const form = forms[activeScene];
    const sceneParams: SceneParamsPayload = {
      person_image: form.person || undefined,
      product_image: form.product || undefined,
      host_intro: form.hostIntro || undefined,
      sku_csv: form.skuCsv || undefined,
      sku_id: form.skuId || undefined,
      product_price: form.productPrice || undefined,
      promo_price: form.promoPrice || undefined,
      product_intro: form.productIntro || undefined,
      music: form.music || undefined,
      chat_topic: form.chatTopic || undefined,
      chat_tone: form.chatTone || undefined,
      course_topic: form.courseTopic || undefined,
      key_points: form.keyPoints || undefined,
      depth: form.depth || undefined,
      store_image: form.storeImage || undefined,
      store_name: form.storeName || undefined,
      address: form.address || undefined,
      package: form.package || undefined,
      room_count: form.roomCount || undefined,
      suffix: form.suffix || undefined,
      product_id: form.productId || undefined,
      clip_category: allowedCategory(activeScene, form.clipCategory) || undefined,
      action: form.action || undefined,
      trigger_phrases: parseTriggerPhrases(form.triggerPhrases),
      has_variable_info: form.hasVariableInfo,
      interruptible: form.interruptible,
      in_pose: form.inPose || undefined,
      out_pose: form.outPose || undefined,
    };
    const theme = form.theme || form.productIntro || form.chatTopic
      || form.courseTopic || form.storeName || '';
    const payload: GeneratePayload = {
      theme,
      count: form.count,
      scenes: [activeScene],
      scene_params: sceneParams,
      request_id: `web-gen-${Date.now()}`,
      render_provider: activeScene === 'talent' ? "dance" : "local",
    };

    setBusy(true);
    setError("");
    setResult("生成中...");

    try {
      // 使用 SSE 流式请求
      const response = await fetch("/api/generate", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Accept": "text/event-stream",  // 请求 SSE
        },
        body: JSON.stringify(payload),
      });

      if (!response.ok) {
        const err = await response.json();
        throw new Error(err.message || "生成失败");
      }

      const reader = response.body?.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      if (reader) {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() || "";

          for (const line of lines) {
            if (line.startsWith("data: ")) {
              try {
                const event: SSEEvent = JSON.parse(line.slice(6));
                handleSSEEvent(event);
              } catch {
                // 忽略解析错误
              }
            }
          }
        }
      }

      // 最终结果已在 handleSSEEvent 中处理
      await refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  // SSE 事件处理器
  const handleSSEEvent = (event: SSEEvent) => {
    switch (event.type) {
      case "progress":
        const sceneLabel = SCENES.find((s) => s.key === event.scene)?.label ?? event.scene;
        setResult(`正在生成第 ${event.current}/${event.total} 个片段（${sceneLabel}）：${event.message || ""}`);
        break;
      case "script_done":
        setResult((prev: string) => prev + `\n✓ 片段 ${event.index + 1} 完成: ${event.clip_id}`);
        break;
      case "done":
        setResult(`生成完成！batch_id: ${event.batch_id}, job_ids: ${event.job_ids.join(", ")}`);
        break;
      case "error":
        setError(event.message);
        break;
    }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>切片工厂</h1>
          <p>批量生成切片、打包发布、调度与库存周转</p>
        </div>
        <button className="ghost" type="button" onClick={() => void refresh()}>刷新状态</button>
      </div>

      <section className="grid cols-3" style={{ marginBottom: 18 }}>
        <Card title="当前批次">
          <Stat label="content_batch 总数" value={status?.batches ?? '—'} />
        </Card>
        <Card title="活跃资源包">
          <Stat label="bundle_version" value={status?.active_bundle ?? '未投产'} />
        </Card>
        <Card title="生成后端">
          <Stat label="generation_mode" value={status?.generation_mode ?? '—'} />
        </Card>
      </section>

      <section className="card" style={{ marginBottom: 18 }}>
        <h2>场景策略配置</h2>
        <p className="hint">当前场景：{sceneLabel}。{strategy.hint}</p>
        <div className="grid cols-2">
          {strategy.showProduct ? (
            <div className="field">
              <label htmlFor="sku-product">商品</label>
              <select id="sku-product" value={forms[activeScene].productId}
                onChange={(e) => updateField('productId', e.target.value)}>
                <option value="">请选择商品</option>
                {(status?.product_catalog ?? []).map((item) => (
                  <option key={item.id} value={item.id}>{item.name}（{item.id}）</option>
                ))}
              </select>
            </div>
          ) : null}
          <div className="field">
            <label htmlFor="sku-category">切片环节</label>
            <select id="sku-category" value={forms[activeScene].clipCategory}
              onChange={(e) => updateField('clipCategory', e.target.value)}>
              <option value="">未分类</option>
              {strategy.categories.map((item) => (
                <option key={item.value} value={item.value}>{item.label}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="sku-action">策略动作</label>
            <input id="sku-action" value={forms[activeScene].action}
              placeholder={strategy.actionPlaceholder}
              onChange={(e) => updateField('action', e.target.value)} />
          </div>
          {strategy.showPoses ? (
            <div className="field">
              <label htmlFor="sku-poses">衔接姿势</label>
              <input id="sku-poses" value={forms[activeScene].inPose}
                placeholder="入姿势"
                onChange={(e) => updateField('inPose', e.target.value)} />
              <input value={forms[activeScene].outPose} aria-label="出姿势"
                placeholder="出姿势" style={{ marginTop: 6 }}
                onChange={(e) => updateField('outPose', e.target.value)} />
            </div>
          ) : null}
        </div>
        <div className="field">
          <label htmlFor="sku-triggers">触发问题（换行或逗号分隔）</label>
          <textarea id="sku-triggers" rows={3} value={forms[activeScene].triggerPhrases}
            placeholder={strategy.triggerPlaceholder}
            onChange={(e) => updateField('triggerPhrases', e.target.value)} />
        </div>
        <div className="actions">
          {strategy.showVariableInfo ? (
            <label>
              <input type="checkbox" checked={forms[activeScene].hasVariableInfo}
                onChange={(e) => updateField('hasVariableInfo', e.target.checked)} />
              含可变信息（价格/库存/优惠/倒计时）
            </label>
          ) : null}
          {strategy.showInterruptible ? (
            <label>
              <input type="checkbox" checked={forms[activeScene].interruptible}
                onChange={(e) => updateField('interruptible', e.target.checked)} />
              允许高优先级弹幕打断
            </label>
          ) : null}
        </div>
        {strategy.showVariableInfo && forms[activeScene].hasVariableInfo ? (
          <p className="error">含可变信息的切片会被合规门禁拒绝；请改用商品数据图层。</p>
        ) : null}
      </section>

      <div className="grid cols-2">
        <Card title="场景参数生成">
          <div className="tabs" role="tablist" aria-label="创作场景">
            {SCENES.map((scene) => (
              <button
                key={scene.key}
                type="button"
                role="tab"
                aria-selected={activeScene === scene.key}
                className={activeScene === scene.key ? 'tab active' : 'tab'}
                onClick={() => setActiveScene(scene.key)}
              >
                {scene.label}
              </button>
            ))}
          </div>
          <div className="scene-fields" role="tabpanel">
            {SCENE_FIELDS[activeScene].map((def) => {
              const value = forms[activeScene][def.key];
              const id = `field-${def.key}`;
              if (def.kind === 'image') {
                return (
                  <div className="field" key={def.key}>
                    <label htmlFor={id}>{def.label}</label>
                    <input id={id} type="file" accept="image/*" onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file) void fileToDataUri(file)
                        .then((uri) => updateField(def.key, uri))
                        .catch((caught: unknown) => setError(String(caught)));
                    }} />
                  </div>
                );
              }
              if (def.kind === 'csv') {
                const options = parseSkuOptions(forms[activeScene].skuCsv);
                return (
                  <div className="field" key={def.key}>
                    <label htmlFor={id}>{def.label}</label>
                    <input id={id} type="file" accept=".csv,text/csv" onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (!file) return;
                      void fileToText(file).then((text) => {
                        updateField('skuCsv', text);
                        const parsed = parseSkuOptions(text);
                        updateField('skuId', parsed.length === 1 ? parsed[0].id : '');
                      }).catch((caught: unknown) => setError(String(caught)));
                    }} />
                    <p className="hint">需含：SKU编码、商品名称、商品介绍、商品卖点、功能说明、售后服务（UTF-8）。</p>
                    {options.length > 0 ? (
                      <select id="field-skuId" value={forms[activeScene].skuId}
                        onChange={(e) => updateField('skuId', e.target.value)}>
                        <option value="">选择要应用的 SKU</option>
                        {options.map((option) => (
                          <option key={option.id} value={option.id}>{option.name}（{option.id}）</option>
                        ))}
                      </select>
                    ) : null}
                  </div>
                );
              }
              if (def.kind === 'textarea') {
                return (
                  <div className="field" key={def.key}>
                    <label htmlFor={id}>{def.label}</label>
                    <textarea id={id} rows={3} value={String(value)}
                      placeholder={def.placeholder}
                      onChange={(e) => updateField(def.key, e.target.value)} />
                  </div>
                );
              }
              return (
                <div className="field" key={def.key}>
                  <label htmlFor={id}>{def.label}</label>
                  <input id={id} type={def.kind === 'number' ? 'number' : 'text'}
                    min={def.kind === 'number' ? 1 : undefined}
                    max={def.kind === 'number' ? 50 : undefined}
                    value={String(value)} placeholder={def.placeholder}
                    onChange={(e) => updateField(def.key,
                      def.kind === 'number' ? Number(e.target.value) : e.target.value)} />
                </div>
              );
            })}
            <div className="field">
              <label htmlFor="count">本场景条数</label>
              <input id="count" type="number" min={1} max={50}
                value={forms[activeScene].count}
                onChange={(e) => updateField('count', Number(e.target.value))} />
            </div>
          </div>
          <div className="actions">
            <button className="btn primary" type="button" disabled={busy} onClick={() => void generate()}>
              {busy ? '生成中…' : '开始生成'}
            </button>
          </div>
          <ErrorText message={error} />
          {result ? <pre className="log">{result}</pre> : null}
        </Card>

        <Card title="批量投料与发布">
          <div className="field">
            <label htmlFor="batch-count">投料条数</label>
            <input id="batch-count" type="number" min={1} max={200} value={batchCount} onChange={(e) => setBatchCount(Number(e.target.value))} />
          </div>
          <div className="actions">
            <button className="btn" type="button" disabled={busy} onClick={() => void run(() => post('/api/batch', { trigger_source: 'manual', count: batchCount }))}>批量投料</button>
            <button className="btn" type="button" disabled={busy} onClick={() => void run(() => post('/api/bundle', { profile: 'bake' }))}>打包发布</button>
          </div>
          <h3>自动投产</h3>
          <p className="hint">调度由后端 `production_scheduler` 管理；状态可在上方批次总数与资源包版本观察。</p>
          <h3>库存与授权</h3>
          <p className="hint">执行真实退役：写入归档时间戳与 clip_policy 退役标记，不再只返回候选。</p>
          <div className="actions">
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => void run(() => post('/api/inventory/retire', { all_candidates: true }))}
            >
              退役全部老化/失败切片
            </button>
          </div>
        </Card>
      </div>
    </>
  );
}
