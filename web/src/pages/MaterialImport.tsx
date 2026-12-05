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
import { BundleGroupManager } from '../components/BundleGroupManager';
import { Card, ErrorText } from '../components/ui';
import { parseTriggerPhrases } from './materialImportConfig';

/** 向导步骤 */
type WizardStep = 'scene' | 'files' | 'bundleGroup' | 'metadata' | 'confirm';

/** 导入结果 */
interface ImportResult {
  success: boolean;
  message: string;
  clips?: Array<{ clipId: string; clipCategory?: string; action?: string; fileName: string }>;
}

/** Bundle 分组（才艺场景专用） */
interface BundleGroup {
  id: string;
  name: string;
  description: string;
  fileIds: string[];  // 属于该分组的文件 ID
  color: string;      // UI 区分颜色
}

const BUNDLE_GROUP_COLORS = [
  '#5eeaD4', '#60a5fa', '#f472b6', '#a78bfa', '#4ade80', '#fb923c',
];

export function MaterialImport() {
  const [scenes, setScenes] = useState<SceneImportConfig[]>([]);
  const [selectedScene, setSelectedScene] = useState<SceneImportConfig | null>(null);
  const [files, setFiles] = useState<MaterialFile[]>([]);
  const [batchMetadata, setBatchMetadata] = useState<MaterialMetadata>({});
  const [step, setStep] = useState<WizardStep>('scene');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ImportResult | null>(null);
  const [applyToAll, setApplyToAll] = useState(true);
  const [bundleGroups, setBundleGroups] = useState<BundleGroup[]>([]);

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
    setBundleGroups([]);
    // 所有场景先进入文件上传步骤；才艺场景在上传完成后再进入 bundle 分组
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
    // 才艺场景：自动根据文件类型创建初始分组（音乐/视频）
    if (selectedScene?.key === 'talent' && newFiles.length > 0) {
      setBundleGroups((prev) => {
        if (prev.length > 0) return prev; // 已有分组不覆盖
        const musicFiles = newFiles.filter(f => f.type === 'audio');
        const videoFiles = newFiles.filter(f => f.type === 'video');
        const groups: BundleGroup[] = [];
        if (musicFiles.length > 0) {
          groups.push({
            id: `music-${Date.now()}`,
            name: '音乐/伴奏',
            description: '背景音乐、伴奏文件',
            fileIds: musicFiles.map(f => f.id),
            color: BUNDLE_GROUP_COLORS[0],
          });
        }
        if (videoFiles.length > 0) {
          groups.push({
            id: `dance-${Date.now()}`,
            name: '舞蹈/表演',
            description: '舞蹈视频、才艺表演',
            fileIds: videoFiles.map(f => f.id),
            color: BUNDLE_GROUP_COLORS[1],
          });
        }
        return groups;
      });
    }
  }, [batchMetadata, selectedScene]);

  /** 处理单文件元数据变更 */
  const handleFileMetadataChange = useCallback((fileId: string, metadata: MaterialMetadata) => {
    setFiles((prev) =>
      prev.map((f) => (f.id === fileId ? { ...f, metadata: { ...f.metadata, ...metadata } } : f))
    );
  }, []);

  /** 校验当前步骤是否可继续 */
  const canProceed = useCallback(() => {
    if (!selectedScene) return false;
    switch (step) {
      case 'files':
        return files.length > 0 && files.every((f) => !f.error);
      case 'bundleGroup':
        // 才艺场景：每个分组至少要有 1 个文件，且所有文件必须被分配
        return bundleGroups.length > 0 &&
          bundleGroups.every(g => g.fileIds.length > 0) &&
          files.every(f => bundleGroups.some(g => g.fileIds.includes(f.id)));
      case 'metadata': {
        // 校验必填字段
        const metadata = applyToAll ? batchMetadata : files[0]?.metadata;
        const requiredFields = selectedScene.metadataFields.filter((f) => f.required);
        return requiredFields.every((field) => {
          const value = metadata[field.key];
          if (field.type === 'checkbox') return value === true;
          if (field.type === 'select' || field.type === 'text' || field.type === 'textarea')
            return value && (Array.isArray(value) ? value.length > 0 : String(value).trim().length > 0);
          return false;
        });
      }
      case 'confirm':
        return true;
      default:
        return false;
    }
  }, [selectedScene, step, files, batchMetadata, applyToAll, bundleGroups]);

  /** 下一步 */
  const goNext = useCallback(() => {
    if (canProceed()) {
      const nextStep: Record<WizardStep, WizardStep> = {
        scene: 'files',
        files: selectedScene?.key === 'talent' ? 'bundleGroup' : 'metadata',
        bundleGroup: 'metadata',
        metadata: 'confirm',
        confirm: 'confirm',
      };
      setStep(nextStep[step]);
    }
  }, [canProceed, step, selectedScene]);

  /** 上一步 */
  const goBack = useCallback(() => {
    const prevStep: Record<WizardStep, WizardStep> = {
      scene: 'scene',
      files: 'scene',
      bundleGroup: 'files',
      metadata: selectedScene?.key === 'talent' ? 'bundleGroup' : 'files',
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
      // 建立文件 ID 到分组的映射
      const fileIdToGroup: Record<string, string> = {};
      bundleGroups.forEach((group) => {
        group.fileIds.forEach((fileId) => {
          fileIdToGroup[fileId] = group.id;
        });
      });

      // 将文件转为 base64 并构建请求
      // 关键：必须按 bundleGroups 中的 fileIds 顺序发送，以保持拖拽排序
      // 先建立 fileId -> file 的映射
      const fileMap = new Map(files.map(f => [f.id, f]));
      // 按分组顺序、分组内 fileIds 顺序收集文件
      const orderedFiles: MaterialFile[] = [];
      bundleGroups.forEach(group => {
        group.fileIds.forEach(fileId => {
          const file = fileMap.get(fileId);
          if (file) orderedFiles.push(file);
        });
      });
      // 兜底：未分配的文件（理论上不应有，但以防万一）
      files.forEach(file => {
        if (!orderedFiles.some(f => f.id === file.id)) {
          orderedFiles.push(file);
        }
      });

      const materials = await Promise.all(
        orderedFiles.map(async (file) => {
          const base64 = await fileToBase64(file.file);
          // 去掉 data:...;base64, 前缀
          const fileData = base64.split(',')[1] || base64;
          const metadata = applyToAll ? batchMetadata : file.metadata;
          // 解析 triggerPhrases 字符串为数组（提交时才转换）
          const triggerPhrases = typeof metadata.triggerPhrases === 'string'
            ? parseTriggerPhrases(metadata.triggerPhrases)
            : (metadata.triggerPhrases || []);

          // 将分组信息作为顶层字段 bundleGroup 传递（后端按此字段分组）
          const bundleGroup = fileIdToGroup[file.id];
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
            ...(bundleGroup ? { bundleGroup } : {}),  // 顶层字段，camelCase
          };
        })
      );

      const request: MaterialImportRequest = {
        scene: selectedScene.key,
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

  /** 步骤指示器（动态：才艺场景有 bundleGroup 步骤） */
  const steps = useMemo(() => {
    const base: Array<{ key: WizardStep; label: string }> = [
      { key: 'scene', label: '1. 选择场景' },
      { key: 'files', label: '2. 上传文件' },
    ];
    if (selectedScene?.key === 'talent') {
      base.push({ key: 'bundleGroup', label: '3. 配置分组' });
      base.push({ key: 'metadata', label: '4. 填写元数据' });
      base.push({ key: 'confirm', label: '5. 确认导入' });
    } else {
      base.push({ key: 'metadata', label: '3. 填写元数据' });
      base.push({ key: 'confirm', label: '4. 确认导入' });
    }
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
        {steps.map((s, i) => (
          <div key={s.key} className={`step ${step === s.key ? 'active' : ''} ${i < steps.indexOf(steps.find((x) => x.key === step)!) ? 'completed' : ''}`}>
            <div className="step-circle">{i + 1}</div>
            <div className="step-label">{s.label}</div>
            {i < steps.length - 1 && <div className="step-line" />}
          </div>
        ))}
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
          <MaterialUploader config={selectedScene} onFilesChange={handleFilesChange} initialFiles={files} />
        </Card>
      )}

      {/* Step 3: Bundle 分组配置（才艺场景专用） */}
      {step === 'bundleGroup' && selectedScene && (
        <Card title={`步骤 3：配置 Bundle 分组 — ${selectedScene.label}`}>
          <BundleGroupManager
            config={selectedScene}
            files={files}
            groups={bundleGroups}
            onGroupsChange={setBundleGroups}
            disabled={busy}
          />
        </Card>
      )}

      {/* Step 3/4: 元数据填写 */}
      {step === 'metadata' && selectedScene && (
        <Card title={`步骤 3：填写元数据 — ${selectedScene.label}`}>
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
                <dd>{selectedScene.label}</dd>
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
              <h4>元数据（将应用到{applyToAll ? '所有' : '第 1 个'}文件）</h4>
              <pre className="metadata-json">
                {JSON.stringify(applyToAll ? batchMetadata : files[0]?.metadata || {}, null, 2)}
              </pre>
            </div>

            {bundleGroups.length > 0 && (
              <div className="summary-section">
                <h4>Bundle 分组</h4>
                <div className="bundle-group-summary">
                  {bundleGroups.map((group) => (
                    <div key={group.id} className="bundle-group-item">
                      <div className="group-name-row">
                        <span className="group-color-dot" style={{ backgroundColor: group.color }} />
                        <strong>{group.name}</strong>
                        {group.description && <span className="group-desc">{group.description}</span>}
                      </div>
                      <div className="group-files-list">
                        {files.filter((f) => group.fileIds.includes(f.id)).map((file) => (
                          <span key={file.id} className="file-tag">
                            {file.name} <span className="chip">{file.typeLabel}</span>
                          </span>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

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