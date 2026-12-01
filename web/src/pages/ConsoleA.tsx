import { useEffect, useState } from 'react';
import { ApiError, get, post } from '../lib/api';
import type { GeneratePayload, SceneParamsPayload, StatusA } from '../types';
import { Card, ErrorText, Stat } from '../components/ui';

type SceneKey = 'ecommerce' | 'talent' | 'chitchat' | 'knowledge' | 'local' | 'matrix';

interface SceneForm {
  theme: string;
  person: string;
  product: string;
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
}

type FieldKind = 'text' | 'textarea' | 'number' | 'image';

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
];

const SCENE_FIELDS: Record<SceneKey, FieldDef[]> = {
  ecommerce: [
    { key: 'person', label: '主播人物形象', kind: 'image' },
    { key: 'product', label: '商品图', kind: 'image' },
    { key: 'productPrice', label: '商品价格', kind: 'text', placeholder: '例如：199 元' },
    { key: 'promoPrice', label: '促销价', kind: 'text', placeholder: '例如：129 元' },
    { key: 'productIntro', label: '商品介绍', kind: 'textarea', placeholder: '输入商品卖点与介绍' },
  ],
  talent: [
    { key: 'person', label: '主播形象', kind: 'image' },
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
};

function emptyForm(): SceneForm {
  return {
    theme: '', person: '', product: '', storeImage: '', count: 2,
    productPrice: '', promoPrice: '', productIntro: '', music: '',
    chatTopic: '', chatTone: '', courseTopic: '', keyPoints: '', depth: '',
    storeName: '', address: '', package: '', roomCount: 1, suffix: '',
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

export function ConsoleA() {
  const [status, setStatus] = useState<StatusA | null>(null);
  const [forms, setForms] = useState<Record<SceneKey, SceneForm>>(() => ({
    ecommerce: emptyForm(), talent: emptyForm(), chitchat: emptyForm(),
    knowledge: emptyForm(), local: emptyForm(), matrix: emptyForm(),
  }));
  const [activeScene, setActiveScene] = useState<SceneKey>('ecommerce');
  const [batchCount, setBatchCount] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState('');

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

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    setResult('');
    try {
      const data = await action();
      setResult(JSON.stringify(data, null, 2));
      await refresh();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const updateField = (key: keyof SceneForm, value: string | number) => {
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
    };
    const theme = form.theme || form.productIntro || form.chatTopic
      || form.courseTopic || form.storeName || '';
    const payload: GeneratePayload = {
      theme,
      count: form.count,
      scenes: [activeScene],
      scene_params: sceneParams,
      request_id: `web-gen-${Date.now()}`,
    };
    await run(() => post<unknown>('/api/generate', payload));
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>内容工厂</h1>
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
