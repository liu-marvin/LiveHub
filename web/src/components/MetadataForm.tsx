import { useMemo, useState } from 'react';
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
  /** 当前编辑文件的 triggerType 状态（用于动态显示字段） */
  const [editingTriggerTypes, setEditingTriggerTypes] = useState<Record<string, string>>({});
  /** 当前编辑文件的 clip_struct_type 状态（用于动态显示 main_sub_type 字段） */
  const [editingClipStructTypes, setEditingClipStructTypes] = useState<Record<string, string>>({});

  /** 过滤出当前应该显示的字段（根据 showWhen 条件） */
  const visibleFields = useMemo(() => {
    if (!config?.metadataFields?.length) return [];

    // 使用第一个文件的 metadata 作为条件判断的基础
    // 为列表模式提供默认的 triggerType 和 clip_struct_type 以便正确显示条件字段
    const firstFileMeta = files[0]?.metadata || {};
    const sampleMetadata = applyToAll
      ? { ...batchMetadata, clip_struct_type: batchMetadata?.clip_struct_type || 'main' }
      : { ...firstFileMeta, triggerType: firstFileMeta.triggerType || 'user_enter', clip_struct_type: firstFileMeta.clip_struct_type || 'main' };

    return config.metadataFields.filter((field: MetadataFieldDef) => {
      try {
        return shouldShowField(field, sampleMetadata);
      } catch (e) {
        console.warn('shouldShowField error:', e, field);
        return true; // 出错时默认显示
      }
    });
  }, [config.metadataFields, batchMetadata, files, applyToAll]);

  /** 处理单字段变更 */
  const handleChange = (fileId: string, field: MetadataFieldDef, value: any) => {
    const file = files.find(f => f.id === fileId);
    if (!file) return;
    const next = { ...file.metadata, [field.key]: value };

    // 如果是 triggerType 变更，更新本地状态以便立即显示/隐藏相关字段
    if (field.key === 'triggerType') {
      setEditingTriggerTypes(prev => ({ ...prev, [fileId]: value }));
    }
    // 如果是 clip_struct_type 变更，更新本地状态以便立即显示/隐藏 main_sub_type 字段
    if (field.key === 'clip_struct_type') {
      setEditingClipStructTypes(prev => ({ ...prev, [fileId]: value }));
    }

    onFileMetadataChange(fileId, next);
  };

  /** 获取某文件当前的 triggerType（优先使用本地状态，再用 metadata） */
  const getTriggerType = (fileId: string, metadata: Record<string, any>) => {
    return editingTriggerTypes[fileId] || metadata?.triggerType;
  };

  /** 获取某文件当前的 clip_struct_type（优先使用本地状态，再用 metadata） */
  const getClipStructType = (fileId: string, metadata: Record<string, any>) => {
    return editingClipStructTypes[fileId] || metadata?.clip_struct_type;
  };

  /** 判断某文件的某字段是否显示 */
  const isFieldVisibleForFile = (fileId: string, field: MetadataFieldDef, metadata: Record<string, any>) => {
    if (!field?.showWhen) return true;
    try {
      const triggerType = getTriggerType(fileId, metadata);
      const clipStructType = getClipStructType(fileId, metadata);
      const checkMetadata: Record<string, any> = { ...metadata, triggerType, clip_struct_type: clipStructType };
      if (typeof field.showWhen === 'function') {
        return field.showWhen(checkMetadata);
      }
      const showWhen = field.showWhen as Record<string, string[]>;
      for (const [key, allowedValues] of Object.entries(showWhen)) {
        const value = checkMetadata[key];
        if (value && Array.isArray(allowedValues) && allowedValues.includes(value)) {
          return true;
        }
      }
      return false;
    } catch (e) {
      console.warn('isFieldVisibleForFile error:', e, field);
      return true; // 出错时默认显示
    }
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

  // 列表模式：每个文件独立编辑（通用素材导入）
  // 才艺场景：仅对视频文件显示元数据配置（音频为伴奏，不需单独配置）
  const displayFiles = config.videoOnlyMetadata
    ? files.filter(f => f.type === 'video')
    : files;

  if (displayFiles.length === 0 && config.videoOnlyMetadata) {
    return (
      <div className="metadata-form metadata-list-mode">
        <div className="form-header">
          <h3>视频文件配置</h3>
          <p className="hint">请先上传视频文件，音频文件（伴奏）不需要单独配置元数据</p>
        </div>
        <div className="metadata-empty">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
            <rect x="3" y="3" width="18" height="18" rx="2" />
            <path d="M9 9h6M9 13h6M9 17h4" />
          </svg>
          <p>暂无视频文件，请在上一步上传</p>
        </div>
      </div>
    );
  }

  return (
    <div className="metadata-form metadata-list-mode">
      <div className="form-header">
        <h3>{config.videoOnlyMetadata ? '为每个视频配置切片元数据' : '为每个素材配置调度策略与触发关键词'}</h3>
        <p className="hint">{config.videoOnlyMetadata ? '音频文件（伴奏）将自动关联到同组视频，无需单独配置' : '调度策略为必填项，触发关键词可选填'}</p>
      </div>

      <div className="file-metadata-list">
        {displayFiles.map((file, index) => (
          <div key={file.id} className="file-metadata-card">
            <div className="file-metadata-header">
              <span className="file-index">{index + 1}</span>
              <div className="file-info">
                <span className="file-name">{file.name}</span>
                {file.typeLabel && <span className="chip chip-type">{file.typeLabel}</span>}
                <span className="file-size">{(file.size / 1024 / 1024).toFixed(1)} MB</span>
              </div>
            </div>

            <div className="file-fields">
              {config.metadataFields
                .filter(field => isFieldVisibleForFile(file.id, field, file.metadata))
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
          </div>
        ))}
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