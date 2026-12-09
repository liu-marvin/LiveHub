import { useCallback, useEffect, useMemo, useState } from 'react';
import { getMaterialScenes, importMaterial, fileToBase64, generateRequestId } from '../lib/api';
import type {
  MaterialFile,
  MaterialImportRequest,
  MaterialMetadata,
  SceneImportConfig,
} from '../types';
import { SceneSelector } from '../components/SceneSelector';
import { MaterialUploader } from '../components/MaterialUploader';
import { MetadataForm } from '../components/MetadataForm';
import { Card, ErrorText } from '../components/ui';
import { parseTriggerPhrases, TALENT_BUNDLE_GROUPS } from './materialImportConfig';

// 冷场景触发默认阈值（毫秒）
const DEFAULT_COLD_SCENE_TRIGGER_MS = 5000;

/** 向导步骤 */
type WizardStep =
  | 'scene'
  | 'files'
  | 'metadata'
  | 'confirm';

/** 导入结果 */
interface ImportResult {
  success: boolean;
  message: string;
  clips?: Array<{ clipId: string; clipCategory?: string; action?: string; fileName: string }>;
}

/** 从文件名提取去扩展名后的默认曲目/分组名 */
function extractDefaultGroupName(fileName: string): string {
  return fileName.replace(/\.[^/.]+$/, '').trim();
}

export function MaterialImport({ onAssetsChanged }: { onAssetsChanged?: () => void }) {
  const [scenes, setScenes] = useState<SceneImportConfig[]>([]);
  const [selectedScene, setSelectedScene] = useState<SceneImportConfig | null>(null);
  const [files, setFiles] = useState<MaterialFile[]>([]);
  const [batchMetadata, setBatchMetadata] = useState<MaterialMetadata>({});
  const [step, setStep] = useState<WizardStep>('scene');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ImportResult | null>(null);
  const [applyToAll, setApplyToAll] = useState(true);
  const [bundleGroupName, setBundleGroupName] = useState('');
  const [bundleKeywords, setBundleKeywords] = useState('');
  const [coldSceneTriggerMs, setColdSceneTriggerMs] = useState<number | ''>('');

  /** 加载场景配置 */
  useEffect(() => {
    const loadScenes = async () => {
      try {
        const data = await getMaterialScenes();
        setScenes(data.scenes);
        setError('');
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : String(caught));
      }
    };
    loadScenes();
  }, []);

  /** 处理场景选择 */
  const handleSceneSelect = useCallback((scene: SceneImportConfig) => {
    setSelectedScene(scene);
    setFiles([]);
    setBatchMetadata({});
    setBundleGroupName('');
    setBundleKeywords('');
    setColdSceneTriggerMs('');
    setApplyToAll(true);
    setStep('files');
    setError('');
    setResult(null);
  }, []);

  /** 处理文件上传完成 */
  const handleFilesChange = useCallback((newFiles: MaterialFile[]) => {
    const normalizedFiles = newFiles.map((f) => {
      if (selectedScene?.key === 'talent' && f.type === 'audio') {
        return {
          ...f,
          metadata: {
            clip_struct_type: 'music',
            clip_phase: 'music',
            clipCategory: 'music',
            ...f.metadata,
          },
        };
      }
      return f;
    });
    setFiles(normalizedFiles);
    // 才艺场景：若尚未填写节目/曲目名称，自动从首个音频文件名提取
    if (selectedScene?.key === 'talent' && !bundleGroupName.trim()) {
      const firstAudio = normalizedFiles.find((f) => f.type === 'audio');
      if (firstAudio) {
        setBundleGroupName(extractDefaultGroupName(firstAudio.name));
      }
    }
    // 初始化 batchMetadata 为第一个文件的默认值
    if (normalizedFiles.length > 0 && Object.keys(batchMetadata).length === 0) {
      setBatchMetadata(normalizedFiles[0].metadata);
    }
  }, [batchMetadata, bundleGroupName, selectedScene]);

  /** 处理单文件元数据变更 */
  const handleFileMetadataChange = useCallback((fileId: string, metadata: MaterialMetadata) => {
    setFiles((prev) =>
      prev.map((f) => (f.id === fileId ? { ...f, metadata: { ...f.metadata, ...metadata } } : f))
    );
  }, []);

  /** 需要手动填写元数据的文件列表（才艺场景音频自动识别为 music，不强制手填视频字段） */
  const editableFiles = useMemo(() => {
    if (!selectedScene) return files;
    if (selectedScene.videoOnlyMetadata) {
      return files.filter(f => f.type !== 'audio');
    }
    return files;
  }, [selectedScene, files]);

  /** 校验当前步骤是否可继续 */
  const canProceed = useCallback(() => {
    if (!selectedScene) return false;
    switch (step) {
      case 'files':
        return files.length > 0 && files.every((f) => !f.error);
      case 'metadata': {
        // 才艺场景：校验 Bundle 级曲目名、关键词与冷场景阈值
        if (selectedScene.key === 'talent') {
          if (!bundleGroupName.trim()) return false;
          const keywords = bundleKeywords.split(/[,，]/).map(k => k.trim()).filter(k => k.length > 0);
          if (keywords.length === 0) return false;
          if (coldSceneTriggerMs !== '' && coldSceneTriggerMs < 1000) return false;
        }
        // 列表模式（supportsBatchApply=false）：校验 editableFiles 中每个文件的必填字段
        if (!selectedScene.supportsBatchApply) {
          return editableFiles.every((file) => {
            const requiredFields = selectedScene.metadataFields.filter((f) => f.required);
            return requiredFields.every((field) => {
              const value = file.metadata[field.key];
              if (field.type === 'checkbox') return value === true;
              if (field.type === 'select' || field.type === 'text' || field.type === 'textarea')
                return Boolean(value) && (Array.isArray(value) ? value.length > 0 : String(value).trim().length > 0);
              return false;
            });
          });
        }
        // 批量模式：校验 batchMetadata 或第一个文件的 metadata
        const metadata = applyToAll ? batchMetadata : files[0]?.metadata;
        const requiredFields = selectedScene.metadataFields.filter((f) => f.required);
        return requiredFields.every((field) => {
          const value = metadata?.[field.key];
          if (field.type === 'checkbox') return value === true;
          if (field.type === 'select' || field.type === 'text' || field.type === 'textarea')
            return Boolean(value) && (Array.isArray(value) ? value.length > 0 : String(value).trim().length > 0);
          return false;
        });
      }
      case 'confirm':
        return true;
      default:
        return false;
    }
  }, [selectedScene, step, files, editableFiles, batchMetadata, applyToAll, bundleGroupName, bundleKeywords, coldSceneTriggerMs]);

  /** 下一步 */
  const goNext = useCallback(() => {
    if (canProceed()) {
      const nextStep: Record<WizardStep, WizardStep> = {
        scene: 'files',
        files: 'metadata',
        metadata: 'confirm',
        confirm: 'confirm',
      };
      setStep(nextStep[step]);
    }
  }, [canProceed, step]);

  /** 上一步 */
  const goBack = useCallback(() => {
    const prevStep: Record<WizardStep, WizardStep> = {
      scene: 'scene',
      files: 'scene',
      metadata: 'files',
      confirm: 'metadata',
    };
    setStep(prevStep[step]);
  }, [step, selectedScene]);

  /** 提交导入 */
  const handleImport = useCallback(async () => {
    if (!selectedScene || files.length === 0) return;

    setBusy(true);
    setError('');
    setResult(null);

    try {
      // 确定导入的目标场景和 bundleGroup
      const isGeneralImport = selectedScene.key === 'general';
      // 通用素材：使用 API 返回的默认目标场景和固定 bundle group "general"
      const importScene = isGeneralImport
        ? (selectedScene as any).defaultTargetScene || selectedScene.key
        : selectedScene.key;
      const importBundleGroup = isGeneralImport
        ? (selectedScene as any).defaultTargetBundleGroup || 'general'
        : undefined;

      // 分组信息：才艺场景按用户填写/音频提取的节目名称动态生成，不再硬编码牵丝戏
      const getAutoGroupInfo = () => {
        if (isGeneralImport) {
          return { bundleGroup: importBundleGroup, bundleGroupCode: 'general', bundleGroupName: 'general' };
        }
        if (selectedScene.key === 'talent') {
          const audioFallback = files.find((f) => f.type === 'audio');
          const resolvedName = (
            bundleGroupName.trim()
            || (audioFallback ? extractDefaultGroupName(audioFallback.name) : '')
            || 'default'
          );
          const matchedPreset = TALENT_BUNDLE_GROUPS.find(
            (g) => g.name === resolvedName || g.code === resolvedName
          );
          if (matchedPreset) {
            return {
              bundleGroup: matchedPreset.name,
              bundleGroupCode: matchedPreset.code,
              bundleGroupName: matchedPreset.name,
            };
          }
          return {
            bundleGroup: resolvedName,
            bundleGroupCode: '',
            bundleGroupName: resolvedName,
          };
        }
        return { bundleGroup: 'default', bundleGroupCode: 'default', bundleGroupName: 'default' };
      };

      // 将文件转为 base64 并构建请求
      // 所有文件同属一个分组，保持原顺序
      const orderedFiles: MaterialFile[] = files;

      // 解析 bundle 级关键词（支持中英文逗号分隔）
      const parsedBundleKeywords = bundleKeywords
        .split(/[,，]/)
        .map(k => k.trim())
        .filter(k => k.length > 0);

      const { bundleGroup, bundleGroupCode, bundleGroupName: resolvedGroupName } = getAutoGroupInfo();

      const materials = await Promise.all(
        orderedFiles.map(async (file) => {
          const base64 = await fileToBase64(file.file);
          // 去掉 data:...;base64, 前缀
          const fileData = base64.split(',')[1] || base64;
          // 通用素材/才艺（supportsBatchApply=false）始终使用每个文件自己的 metadata
          const baseMeta = selectedScene.supportsBatchApply && applyToAll ? batchMetadata : file.metadata;
          const metadata = (selectedScene.key === 'talent' && file.type === 'audio')
            ? { clip_struct_type: 'music', clip_phase: 'music', clipCategory: 'music', ...baseMeta }
            : baseMeta;
          // 解析 triggerPhrases 字符串为数组（提交时才转换）
          const triggerPhrases = typeof metadata.triggerPhrases === 'string'
            ? parseTriggerPhrases(metadata.triggerPhrases)
            : (metadata.triggerPhrases || []);

          const parsedMetadata = {
            ...metadata,
            triggerPhrases,
            // Bundle 级关键词（所有文件共享）
            bundle_keywords: parsedBundleKeywords,
            // 冷场景触发阈值（毫秒），从 bundle 级状态读取，默认 5000ms
            cold_scene_trigger_ms: (coldSceneTriggerMs !== '' ? coldSceneTriggerMs : DEFAULT_COLD_SCENE_TRIGGER_MS),
          };
          return {
            fileName: file.name,
            fileType: file.type,
            fileSize: file.size,
            fileData,
            metadata: parsedMetadata,
            bundleGroup,
            bundleGroupCode: bundleGroupCode || undefined,
            bundleGroupName: resolvedGroupName,
          };
        })
      );

      const request: MaterialImportRequest = {
        scene: importScene,
        materials,
        requestId: generateRequestId('import'),
      };

      const response = await importMaterial(request);

      if (response.accepted) {
        // 后端返回 importedBundleCount 和 bundles 数组，需展平 clips
        const allClips = response.bundles?.flatMap((b: any) => b.clips) || [];
        const totalClips = allClips.length;
        setResult({
          success: true,
          message: `成功导入 ${totalClips} 个素材，生成 ${response.importedBundleCount} 个 Bundle`,
          clips: allClips,
        });
        // 通知父组件资源已变更，触发 ConsoleB 刷新场景目录
        onAssetsChanged?.();
        // 重置表单
        setFiles([]);
        setBatchMetadata({});
        setBundleGroupName('');
        setBundleKeywords('');
        setColdSceneTriggerMs('');
        setApplyToAll(true);
        setSelectedScene(null);
        setStep('scene');
      } else {
        setResult({
          success: false,
          message: response.errors?.map((e) => `${e.fileName}: ${e.error}`).join('; ') || '导入失败',
        });
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
      setResult({ success: false, message: caught instanceof Error ? caught.message : String(caught) });
    } finally {
      setBusy(false);
    }
  }, [selectedScene, files, batchMetadata, applyToAll, bundleGroupName, bundleKeywords, coldSceneTriggerMs, onAssetsChanged]);

  /** 步骤指示器（统一流程：选择场景 -> 上传文件 -> 填写元数据 -> 确认导入） */
  const steps = useMemo(() => {
    const base: Array<{ key: WizardStep; label: string }> = [
      { key: 'scene', label: '1. 选择场景' },
      { key: 'files', label: '2. 上传文件' },
      { key: 'metadata', label: '3. 填写元数据' },
      { key: 'confirm', label: '4. 确认导入' },
    ];
    return base;
  }, [selectedScene]);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>素材导入</h1>
          <p>按场景导入素材文件并配置元数据，导入后将生成对应场景的切片库</p>
        </div>
      </div>

      {/* 步骤指示器 */}
      <div className="wizard-steps">
        {steps.map((s, i) => {
          const currentStepIndex = steps.findIndex((x) => x.key === step);
          const isCompleted = i < currentStepIndex;
          return (
            <div key={s.key} className={`step ${step === s.key ? 'active' : ''} ${isCompleted ? 'completed' : ''}`}>
              <div className="step-circle">{isCompleted ? '✔️' : i + 1}</div>
              <div className="step-label">{s.label}</div>
              {i < steps.length - 1 && <div className="step-line" />}
            </div>
          );
        })}
      </div>

      <ErrorText message={error} />

      {result && (
        <Card title="导入结果" className={`result-card ${result.success ? 'success' : 'error'}`}>
          <div className={`result-banner ${result.success ? 'success' : 'error'}`}>
            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
              {result.success ? (
                <polyline points="20 6 9 17 4 12" />
              ) : (
                <>
                  <circle cx="12" cy="12" r="10" />
                  <line x1="15" y1="9" x2="9" y2="15" />
                  <line x1="9" y1="9" x2="15" y2="15" />
                </>
              )}
            </svg>
            <span>{result.message}</span>
          </div>
          {result.clips && result.clips.length > 0 && (
            <div className="result-clips">
              <h4>生成的切片：</h4>
              <ul>
                {result.clips.map((clip) => (
                  <li key={clip.clipId}>
                    <code>{clip.clipId}</code> — {clip.fileName}
                    {clip.clipCategory && <span className="chip">{clip.clipCategory}</span>}
                    {clip.action && <span className="chip">{clip.action}</span>}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </Card>
      )}

      {/* Step 1: 场景选择 */}
      {step === 'scene' && (
        <Card title="步骤 1：选择导入场景">
          <SceneSelector scenes={scenes} onSelect={handleSceneSelect} selectedScene={selectedScene || undefined} />
        </Card>
      )}


      {/* Step 2: 文件上传 */}
      {step === 'files' && selectedScene && (
        <Card title={`步骤 2：上传素材文件 — ${selectedScene.label}`}>
          {selectedScene.key === 'general' && (
            <div className="general-import-notice">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
                <circle cx="12" cy="12" r="10" />
                <path d="M12 8v4M12 16h.01M8 12h8" />
              </svg>
              <div>
                <strong>通用互动素材将导入到全局通用分组</strong>
                <p className="hint">任何场景（带货、才艺、闲聊、知识等）均可直接调度这些素材，无需绑定特定场景</p>
              </div>
            </div>
          )}
          <MaterialUploader config={selectedScene} onFilesChange={handleFilesChange} initialFiles={files} />
        </Card>
      )}

      {/* Step 3: 元数据填写 */}
      {step === 'metadata' && selectedScene && (
        <Card title={`步骤 3：填写元数据 — ${selectedScene.label}`}>
          {/* Bundle 级字段（关键词、冷场景触发阈值等） */}
          {(selectedScene as any).bundleFields && (selectedScene as any).bundleFields.length > 0 && (
            <div className="bundle-fields-section" style={{ marginBottom: 16, padding: '12px 16px', background: 'var(--bg-secondary)', borderRadius: 8, border: '1px solid var(--border-color)' }}>
              {(selectedScene as any).bundleFields.map((field: any, idx: number) => (
                <div key={field.key} style={{ marginBottom: idx > 0 ? 16 : 0 }}>
                  <label style={{ display: 'block', marginBottom: 8, fontWeight: 500, fontSize: 14 }}>
                    {field.label}
                    {field.required && <span className="required" aria-hidden="true" style={{ color: 'var(--danger)', marginLeft: 4 }}>必填</span>}
                  </label>
                  {field.type === 'text' && (
                    <input
                      type="text"
                      value={
                        field.key === 'bundle_group_name'
                          ? bundleGroupName
                          : field.key === 'bundle_keywords'
                            ? bundleKeywords
                            : ''
                      }
                      onChange={(e) => {
                        if (field.key === 'bundle_group_name') setBundleGroupName(e.target.value);
                        if (field.key === 'bundle_keywords') setBundleKeywords(e.target.value);
                      }}
                      placeholder={field.placeholder}
                      style={{ width: '100%', padding: '8px 12px', fontSize: 14, border: '1px solid var(--border-color)', borderRadius: 6, background: 'var(--bg-primary)', color: 'var(--text-primary)' }}
                    />
                  )}
                  {field.type === 'number' && (
                    <input
                      type="number"
                      value={field.key === 'cold_scene_trigger_ms' ? (coldSceneTriggerMs === '' ? '' : coldSceneTriggerMs) : ''}
                      onChange={(e) => field.key === 'cold_scene_trigger_ms' && setColdSceneTriggerMs(e.target.value === '' ? '' : Number(e.target.value))}
                      placeholder={field.placeholder}
                      min="1000"
                      max="300000"
                      style={{ width: '100%', padding: '8px 12px', fontSize: 14, border: '1px solid var(--border-color)', borderRadius: 6, background: 'var(--bg-primary)', color: 'var(--text-primary)' }}
                    />
                  )}
                  {field.hint && <p className="hint" style={{ marginTop: 6, fontSize: 12 }}>{field.hint}</p>}
                </div>
              ))}
            </div>
          )}
          <MetadataForm
            config={selectedScene}
            files={files}
            batchMetadata={batchMetadata}
            onBatchMetadataChange={setBatchMetadata}
            onFileMetadataChange={handleFileMetadataChange}
            applyToAll={applyToAll}
            onApplyToAllChange={setApplyToAll}
          />
        </Card>
      )}

      {/* Step 4: 确认导入 */}
      {step === 'confirm' && selectedScene && (
        <Card title={`步骤 4：确认导入 — ${selectedScene.label}`}>
          <div className="confirm-summary">
            <div className="summary-section">
              <h4>场景信息</h4>
              <dl className="summary-list">
                <dt>场景</dt>
                <dd>
                  {selectedScene.key === 'general'
                    ? (
                      <>
                        <span className="chip chip-ok">全局通用</span> 通用互动素材（任何场景均可调度）
                      </>
                    )
                    : selectedScene.label}
                </dd>
                <dt>文件数量</dt>
                <dd>{files.length} 个</dd>
                <dt>总大小</dt>
                <dd>
                  {files.reduce((sum, f) => sum + f.size, 0) / 1024 / 1024 > 1024
                    ? (files.reduce((sum, f) => sum + f.size, 0) / 1024 / 1024 / 1024).toFixed(2) + ' GB'
                    : (files.reduce((sum, f) => sum + f.size, 0) / 1024 / 1024).toFixed(1) + ' MB'}
                </dd>
              </dl>
            </div>

            <div className="summary-section">
              <h4>元数据</h4>
              {selectedScene.key === 'talent' && (
                <div style={{ marginBottom: 12 }}>
                  <div>
                    <strong>节目/曲目名称：</strong>
                    <span style={{ marginLeft: 8, fontFamily: 'monospace', fontSize: 13 }}>
                      {bundleGroupName.trim() || '（未填写）'}
                    </span>
                  </div>
                  <div style={{ marginTop: 4 }}>
                    <strong>Bundle 关键词：</strong>
                    <span style={{ marginLeft: 8, fontFamily: 'monospace', fontSize: 13 }}>
                      {bundleKeywords || '（无）'}
                    </span>
                  </div>
                  <div style={{ marginTop: 4, fontSize: 12, color: 'var(--text-secondary)' }}>
                    冷场景触发阈值：{(coldSceneTriggerMs !== '' ? coldSceneTriggerMs : DEFAULT_COLD_SCENE_TRIGGER_MS)}ms
                  </div>
                </div>
              )}
              {applyToAll && selectedScene?.supportsBatchApply ? (
                // 批量模式：显示统一的 batchMetadata
                <pre className="metadata-json">
                  {JSON.stringify(batchMetadata, null, 2)}
                </pre>
              ) : (
                // 列表模式（通用素材、才艺全部素材含音频）：显示每个文件的元数据
                <div className="metadata-list-summary">
                  {files.map((file, index) => (
                    <div key={file.id} className="file-metadata-summary">
                      <div className="file-metadata-header">
                        <span className="file-index">{index + 1}</span>
                        <span className="file-name">{file.name}</span>
                        {file.typeLabel && <span className="chip chip-type">{file.typeLabel}</span>}
                      </div>
                      <pre className="metadata-json">
                        {JSON.stringify(file.metadata, null, 2)}
                      </pre>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="summary-section">
              <h4>文件列表</h4>
              <ul className="file-summary-list">
                {files.map((file) => (
                  <li key={file.id}>
                    <span className="file-name">{file.name}</span>
                    <span className="file-meta">
                      <span className="chip">{file.typeLabel}</span>
                      <span>{(file.size / 1024 / 1024).toFixed(1)} MB</span>
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          </div>

          <div className="actions" style={{ marginTop: 16, justifyContent: 'flex-end' }}>
            <button className="btn" type="button" onClick={goBack}>上一步</button>
            <button
              className="btn primary"
              type="button"
              disabled={busy}
              onClick={handleImport}
            >
              {busy ? '导入中…' : '确认导入'}
            </button>
          </div>
        </Card>
      )}

      {/* 导航按钮（非 confirm 步骤） */}
      {step !== 'confirm' && step !== 'scene' && (
        <div className="actions wizard-nav">
          <button className="btn" type="button" onClick={goBack}>上一步</button>
          <button className="btn primary" type="button" disabled={!canProceed()} onClick={goNext}>
            下一步
          </button>
        </div>
      )}
    </>
  );
}