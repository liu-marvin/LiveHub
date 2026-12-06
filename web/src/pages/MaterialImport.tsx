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
    setApplyToAll(true);
    setStep('files');
    setError('');
    setResult(null);
  }, []);

  /** 处理文件上传完成 */
  const handleFilesChange = useCallback((newFiles: MaterialFile[]) => {
    setFiles(newFiles);
    // 初始化 batchMetadata 为第一个文件的默认值
    if (newFiles.length > 0 && Object.keys(batchMetadata).length === 0) {
      setBatchMetadata(newFiles[0].metadata);
    }
  }, [batchMetadata]);

  /** 处理单文件元数据变更 */
  const handleFileMetadataChange = useCallback((fileId: string, metadata: MaterialMetadata) => {
    setFiles((prev) =>
      prev.map((f) => (f.id === fileId ? { ...f, metadata: { ...f.metadata, ...metadata } } : f))
    );
  }, []);

  /** 计算当前应显示/编辑的文件列表（才艺场景仅视频） */
  const displayFiles = useMemo(() => {
    if (!selectedScene) return files;
    if (selectedScene.videoOnlyMetadata) {
      return files.filter(f => f.type === 'video');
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
        // 列表模式（supportsBatchApply=false）：校验 displayFiles 中每个文件的必填字段
        // displayFiles 已按场景规则过滤（才艺仅视频、通用素材仅视频等）
        if (!selectedScene.supportsBatchApply) {
          return displayFiles.every((file) => {
            const requiredFields = selectedScene.metadataFields.filter((f) => f.required);
            // 基础必填字段校验
            const baseValid = requiredFields.every((field) => {
              const value = file.metadata[field.key];
              if (field.type === 'checkbox') return value === true;
              if (field.type === 'select' || field.type === 'text' || field.type === 'textarea')
                return value && (Array.isArray(value) ? value.length > 0 : String(value).trim().length > 0);
              return false;
            });
            if (!baseValid) return false;
            // 条件必填：clip_struct_type 为 main 时，main_sub_type 必填
            const clipStructType = file.metadata.clip_struct_type;
            if (clipStructType === 'main') {
              const mainSubType = file.metadata.main_sub_type;
              if (!mainSubType || String(mainSubType).trim().length === 0) return false;
            }
            return true;
          });
        }
        // 批量模式：校验 batchMetadata 或第一个文件的 metadata
        const metadata = applyToAll ? batchMetadata : files[0]?.metadata;
        const requiredFields = selectedScene.metadataFields.filter((f) => f.required);
        const baseValid = requiredFields.every((field) => {
          const value = metadata[field.key];
          if (field.type === 'checkbox') return value === true;
          if (field.type === 'select' || field.type === 'text' || field.type === 'textarea')
            return value && (Array.isArray(value) ? value.length > 0 : String(value).trim().length > 0);
          return false;
        });
        if (!baseValid) return false;
        // 条件必填：clip_struct_type 为 main 时，main_sub_type 必填
        const clipStructType = metadata.clip_struct_type;
        if (clipStructType === 'main') {
          const mainSubType = metadata.main_sub_type;
          if (!mainSubType || String(mainSubType).trim().length === 0) return false;
        }
        return true;
      }
      case 'confirm':
        return true;
      default:
        return false;
    }
  }, [selectedScene, step, displayFiles, batchMetadata, applyToAll]);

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

      // 自动分组：才艺场景使用预设分组 "牵丝戏" (code: qiansi_xi)
      // 其他场景不分组，全部归为 default
      const getAutoGroupInfo = (_file: MaterialFile) => {
        if (isGeneralImport) {
          return { bundleGroup: importBundleGroup, bundleGroupCode: 'general', bundleGroupName: 'general' };
        }
        if (selectedScene.key === 'talent') {
          // 使用预设的第一个分组：牵丝戏
          const preset = TALENT_BUNDLE_GROUPS[0]; // { name: '牵丝戏', code: 'qiansi_xi' }
          return { bundleGroup: preset.code, bundleGroupCode: preset.code, bundleGroupName: preset.name };
        }
        return { bundleGroup: 'default', bundleGroupCode: 'default', bundleGroupName: 'default' };
      };

      // 将文件转为 base64 并构建请求
      // 所有文件同属一个分组，保持原顺序
      const orderedFiles: MaterialFile[] = files;

      const materials = await Promise.all(
        orderedFiles.map(async (file) => {
          const base64 = await fileToBase64(file.file);
          // 去掉 data:...;base64, 前缀
          const fileData = base64.split(',')[1] || base64;
          // 通用素材（supportsBatchApply=false）始终使用每个文件自己的 metadata
          const metadata = selectedScene.supportsBatchApply && applyToAll ? batchMetadata : file.metadata;
          // 解析 triggerPhrases 字符串为数组（提交时才转换）
          const triggerPhrases = typeof metadata.triggerPhrases === 'string'
            ? parseTriggerPhrases(metadata.triggerPhrases)
            : (metadata.triggerPhrases || []);

          // 自动获取分组信息（后端按 bundleGroupCode 分组）
          const { bundleGroup, bundleGroupCode, bundleGroupName } = getAutoGroupInfo(file);
          const parsedMetadata = {
            ...metadata,
            triggerPhrases,
          };
          return {
            fileName: file.name,
            fileType: file.type,
            fileSize: file.size,
            fileData,
            metadata: parsedMetadata,
            bundleGroup,
            bundleGroupCode,
            bundleGroupName,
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
  }, [selectedScene, files, batchMetadata, applyToAll]);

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
          <MetadataForm
            config={selectedScene}
            files={displayFiles}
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
              {applyToAll && selectedScene?.supportsBatchApply ? (
                // 批量模式：显示统一的 batchMetadata
                <pre className="metadata-json">
                  {JSON.stringify(batchMetadata, null, 2)}
                </pre>
              ) : (
                // 列表模式（通用素材、才艺视频）：显示每个文件的元数据
                <div className="metadata-list-summary">
                  {displayFiles.map((file, index) => (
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
                {displayFiles.map((file) => (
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