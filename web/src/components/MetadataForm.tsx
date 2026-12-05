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

export function MetadataForm({
  config,
  files,
  batchMetadata,
  onBatchMetadataChange,
  onFileMetadataChange,
  applyToAll,
  onApplyToAllChange,
}: MetadataFormProps) {
  /** 当前编辑的元数据源：applyToAll 时用 batchMetadata，否则用第一个文件的 metadata */
  const editingMetadata = applyToAll ? batchMetadata : files[0]?.metadata || {};

  /** 过滤出当前应该显示的字段（根据 showWhen 条件） */
  const visibleFields = useMemo(() => {
    return config.metadataFields.filter((field: MetadataFieldDef) => {
      if (!field.showWhen) return true;
      return field.showWhen(editingMetadata);
    });
  }, [config.metadataFields, editingMetadata]);

  /** 处理单字段变更 —— triggerPhrases 保持字符串，提交时再解析为数组 */
  const handleChange = (field: MetadataFieldDef, value: any) => {
    const next = { ...editingMetadata, [field.key]: value };

    if (applyToAll) {
      onBatchMetadataChange(next);
    } else {
      files.forEach((file) => onFileMetadataChange(file.id, next));
    }
  };

  /** 处理批量应用开关变更 */
  const handleApplyToAllChange = (checked: boolean) => {
    onApplyToAllChange(checked);
    if (checked) {
      // 开启批量应用：将当前第一个文件的元数据同步到 batchMetadata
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

  return (
    <div className="metadata-form">
      <div className="form-header">
        <h3>填写元数据</h3>
        {files.length > 1 && config.supportsBatchApply && (
          <label className="batch-apply-toggle">
            <input
              type="checkbox"
              checked={applyToAll}
              onChange={(e) => handleApplyToAllChange(e.target.checked)}
            />
            <span>批量应用到所有 {files.length} 个文件</span>
          </label>
        )}
        {!applyToAll && files.length > 1 && (
          <p className="hint">当前编辑第 1 个文件；开启「批量应用」可一次性设置所有文件</p>
        )}
      </div>

      <div className="field-grid">
        {visibleFields.map((field) => (
          <div key={field.key} className="field">
            <label htmlFor={`meta-${field.key}`}>
              {field.label} {field.required && <span className="required" aria-hidden="true">*</span>}
            </label>

            {field.type === 'select' && (
              <select
                id={`meta-${field.key}`}
                value={editingMetadata[field.key] || ''}
                onChange={(e) => handleChange(field, e.target.value)}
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
            )}

            {field.type === 'text' && (
              <input
                id={`meta-${field.key}`}
                type="text"
                value={editingMetadata[field.key] || ''}
                onChange={(e) => handleChange(field, e.target.value)}
                placeholder={field.placeholder}
                required={field.required}
                aria-required={field.required}
              />
            )}

            {field.type === 'textarea' && (
              <textarea
                id={`meta-${field.key}`}
                value={editingMetadata[field.key] || ''}
                onChange={(e) => handleChange(field, e.target.value)}
                placeholder={field.placeholder}
                rows={3}
                required={field.required}
                aria-required={field.required}
              />
            )}

            {field.type === 'checkbox' && (
              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={Boolean(editingMetadata[field.key])}
                  onChange={(e) => handleChange(field, e.target.checked)}
                />
                <span>{field.label}</span>
              </label>
            )}

            {field.type === 'number' && (
              <input
                id={`meta-${field.key}`}
                type="number"
                value={editingMetadata[field.key] || ''}
                onChange={(e) => handleChange(field, e.target.value ? Number(e.target.value) : '')}
                placeholder={field.placeholder}
                required={field.required}
                aria-required={field.required}
              />
            )}

            {field.hint && <p className="hint">{field.hint}</p>}
            {field.required && !editingMetadata[field.key] && (
              <p className="field-error">此字段为必填</p>
            )}
          </div>
        ))}
      </div>

      <div className="form-summary">
        <h4>当前将应用的元数据：</h4>
        <pre className="metadata-json">{JSON.stringify(editingMetadata, null, 2)}</pre>
      </div>
    </div>
  );
}