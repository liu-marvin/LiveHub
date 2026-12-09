import { useMemo } from 'react';
import type { MaterialFile, SceneImportConfig, MetadataFieldDef } from '../types';

interface MetadataFormProps {
  config: SceneImportConfig;
  files: MaterialFile[];
  batchMetadata: Record<string, any>;
  onBatchMetadataChange: (metadata: Record<string, any>) => void;
  onFileMetadataChange: (fileId: string, metadata: Record<string, any>) => void;
  applyToAll: boolean;
  onApplyToAllChange: (apply: boolean) => void;
}

/** 判断字段是否应该显示（支持函数和对象两种格式） */
function shouldShowField(field: MetadataFieldDef, metadata: Record<string, any>): boolean {
  if (!field.showWhen) return true;
  if (typeof field.showWhen === 'function') {
    return field.showWhen(metadata);
  }
  // 对象格式：{ fieldKey: allowedValues[] }
  const showWhen = field.showWhen as Record<string, string[]>;
  for (const [key, allowedValues] of Object.entries(showWhen)) {
    const value = metadata[key];
    if (value && allowedValues.includes(value)) {
      return true;
    }
  }
  return false;
}

export function MetadataForm({
  config,
  files,
  batchMetadata,
  onBatchMetadataChange,
  onFileMetadataChange,
  applyToAll,
  onApplyToAllChange,
}: MetadataFormProps) {
  /** 处理单字段变更 */
  const handleChange = (fileId: string, field: MetadataFieldDef, value: any) => {
    const file = files.find(f => f.id === fileId);
    if (!file) return;
    const next = { ...file.metadata, [field.key]: value };
    onFileMetadataChange(fileId, next);
  };

  /** 处理批量应用开关变更 */
  const handleApplyToAllChange = (checked: boolean) => {
    onApplyToAllChange(checked);
    if (checked) {
      onBatchMetadataChange({ ...files[0]?.metadata });
    }
  };

  if (files.length === 0) {
    return (
      <div className="metadata-empty">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
          <rect x="3" y="3" width="18" height="18" rx="2" />
          <path d="M9 9h6M9 13h6M9 17h4" />
        </svg>
        <p>请先在上一步上传素材文件</p>
      </div>
    );
  }

  // 批量应用模式：原有的单表单编辑
  if (applyToAll && config.supportsBatchApply) {
    const visibleFields = useMemo(() => {
      if (!config?.metadataFields?.length) return [];
      const sampleMetadata = { ...batchMetadata, clip_struct_type: batchMetadata?.clip_struct_type || 'main' };
      return config.metadataFields.filter((field: MetadataFieldDef) => {
        try {
          return shouldShowField(field, sampleMetadata);
        } catch (e) {
          console.warn('shouldShowField error:', e, field);
          return true;
        }
      });
    }, [config.metadataFields, batchMetadata]);

    return (
      <div className="metadata-form">
        <div className="form-header">
          <h3>填写元数据</h3>
          <label className="batch-apply-toggle">
            <input
              type="checkbox"
              checked={applyToAll}
              onChange={(e) => handleApplyToAllChange(e.target.checked)}
            />
            <span>批量应用到所有 {files.length} 个文件</span>
          </label>
        </div>

        <div className="field-grid">
          {visibleFields.map((field) => (
            <div key={field.key} className="field">
              <label htmlFor={`meta-${field.key}`}>
                {field.label} {field.required && <span className="required" aria-hidden="true">*</span>}
              </label>
              {renderField(field, batchMetadata, (value) => onBatchMetadataChange({ ...batchMetadata, [field.key]: value }))}
              {field.hint && <p className="hint">{field.hint}</p>}
              {field.required && !batchMetadata[field.key] && <p className="field-error">此字段为必填</p>}
            </div>
          ))}
        </div>
      </div>
    );
  }

  // 列表模式：每个文件独立编辑（保留音频文件展示，才艺场景音频自动识别为背景音乐）
  const isTalentSimplified = config.key === 'talent' && config.videoOnlyMetadata;

  return (
    <div className="metadata-form metadata-list-mode">
      <div className="form-header">
        <h3>{isTalentSimplified ? '为每个视频配置切片环节与素材结构类型' : '为每个素材配置调度策略与触发关键词'}</h3>
        <p className="hint">{isTalentSimplified ? '视频需选择切片环节与素材结构类型；音频文件已自动识别为背景音乐 (music)' : '调度策略为必填项，触发关键词可选填'}</p>
      </div>

      <div className="file-metadata-list">
        {files.map((file, index) => {
          const isAutoMusicAudio = Boolean(config.videoOnlyMetadata) && file.type === 'audio';
          return (
            <div key={file.id} className="file-metadata-card">
              <div className="file-metadata-header">
                <span className="file-index">{index + 1}</span>
                <div className="file-info">
                  <span className="file-name">{file.name}</span>
                  {file.typeLabel && <span className="chip chip-type">{file.typeLabel}</span>}
                  {isAutoMusicAudio && <span className="chip chip-ok">背景音乐 (music)</span>}
                  <span className="file-size">{(file.size / 1024 / 1024).toFixed(1)} MB</span>
                </div>
              </div>

              {isAutoMusicAudio ? (
                <div className="file-fields simplified">
                  <p className="hint" style={{ margin: 0 }}>
                    已自动配置为背景音乐（<code>clip_struct_type: music</code>，有声、一次性播放，无需手动填写视频环节）
                  </p>
                </div>
              ) : (
                <div className="file-fields simplified">
                  {config.metadataFields
                    .filter(field => shouldShowField(field, file.metadata))
                    .map((field) => (
                    <div key={field.key} className={`file-field ${field.required ? 'required' : ''}`}>
                      <label htmlFor={`meta-${file.id}-${field.key}`} className="field-label">
                        {field.label}
                        {field.required && <span className="required" aria-hidden="true">*</span>}
                        {field.hint && <span className="field-hint-tooltip" title={field.hint} />}
                      </label>
                      <div className="field-control">
                        {renderField(
                          field,
                          file.metadata,
                          (value) => handleChange(file.id, field, value),
                          `${file.id}-${field.key}`
                        )}
                        {field.hint && !field.required && <p className="hint">{field.hint}</p>}
                        {field.required && !file.metadata[field.key] && <p className="field-error">此字段为必填</p>}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** 渲染单个字段控件 */
function renderField(
  field: MetadataFieldDef,
  metadata: Record<string, any>,
  onChange: (value: any) => void,
  idSuffix?: string
) {
  const id = idSuffix ? `meta-${idSuffix}` : `meta-${field.key}`;
  const value = metadata[field.key] || '';

  switch (field.type) {
    case 'select':
      return (
        <select
          id={id}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          required={field.required}
          aria-required={field.required}
        >
          <option value="">请选择</option>
          {field.options?.map((opt: { value: string; label: string }) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      );
    case 'text':
      return (
        <input
          id={id}
          type="text"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={field.placeholder}
          required={field.required}
          aria-required={field.required}
        />
      );
    case 'textarea':
      return (
        <textarea
          id={id}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={field.placeholder}
          rows={3}
          required={field.required}
          aria-required={field.required}
        />
      );
    case 'checkbox':
      return (
        <label className="checkbox-label">
          <input
            type="checkbox"
            checked={Boolean(value)}
            onChange={(e) => onChange(e.target.checked)}
          />
          <span>{field.label}</span>
        </label>
      );
    case 'number':
      return (
        <input
          id={id}
          type="number"
          value={value}
          onChange={(e) => onChange(e.target.value ? Number(e.target.value) : '')}
          placeholder={field.placeholder}
          required={field.required}
          aria-required={field.required}
        />
      );
    default:
      return null;
  }
}