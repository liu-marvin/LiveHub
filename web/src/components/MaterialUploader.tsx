import { useCallback, useRef, useState } from 'react';
import type { MaterialFile, SceneImportConfig } from '../types';
import { validateFileType, validateFileSize } from '../pages/materialImportConfig';

interface MaterialUploaderProps {
  config: SceneImportConfig;
  onFilesChange: (files: MaterialFile[]) => void;
  initialFiles?: MaterialFile[];
}

const DEFAULT_METADATA: MaterialFile['metadata'] = {
  clipCategory: '',
  action: '',
  triggerPhrases: [],
  inPose: '',
  outPose: '',
  hasVariableInfo: false,
  interruptible: false,
};

export function MaterialUploader({ config, onFilesChange, initialFiles = [] }: MaterialUploaderProps) {
  const [files, setFiles] = useState<MaterialFile[]>(initialFiles);
  const [dragActive, setDragActive] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const fileInputRef = useRef<HTMLInputElement>(null);

  /** 校验并添加文件 */
  const addFiles = useCallback(
    (newFiles: FileList | File[]) => {
      const arr = Array.from(newFiles);
      const newErrors: Record<string, string> = {};
      const validFiles: MaterialFile[] = [];

      for (const file of arr) {
        const typeError = validateFileType(file, config);
        const sizeError = validateFileSize(file, config.maxFileSize);

        if (typeError || sizeError) {
          newErrors[file.name] = typeError || sizeError || '';
          continue;
        }

        // 判断文件类型分组
        const matchedType = config.fileTypes.find((ft: { accept: string }) => {
          const accepts = ft.accept.split(',').map((a: string) => a.trim());
          return accepts.some((accept: string) => {
            if (accept.startsWith('.')) return file.name.toLowerCase().endsWith(accept.toLowerCase());
            if (accept.endsWith('/*')) return file.type.startsWith(accept.slice(0, -1));
            return file.type === accept;
          });
        });

        const typeLabel = matchedType?.label || (file.type.startsWith('video/') ? '视频' : file.type.startsWith('audio/') ? '音乐' : '文件');
        const fileType = matchedType?.type || (file.type.startsWith('video/') ? 'video' : file.type.startsWith('audio/') ? 'audio' : 'document');

        const previewUrl = (fileType === 'video' || fileType === 'image' || fileType === 'audio')
          ? URL.createObjectURL(file)
          : undefined;

        validFiles.push({
          id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
          file,
          previewUrl,
          type: fileType,
          typeLabel,
          size: file.size,
          name: file.name,
          metadata: { ...DEFAULT_METADATA },
        });
      }

      if (Object.keys(newErrors).length > 0) {
        setErrors((prev) => ({ ...prev, ...newErrors }));
      }

      setFiles((prev) => {
        const combined = [...prev, ...validFiles].slice(0, config.maxTotalFiles);
        onFilesChange(combined);
        return combined;
      });
    },
    [config, onFilesChange]
  );

  /** 移除文件 */
  const removeFile = useCallback(
    (id: string) => {
      setFiles((prev) => {
        const file = prev.find((f) => f.id === id);
        if (file?.previewUrl) URL.revokeObjectURL(file.previewUrl);
        const next = prev.filter((f) => f.id !== id);
        onFilesChange(next);
        return next;
      });
      setErrors((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
    },
    [onFilesChange]
  );

  /** 清空所有文件 */
  const clearFiles = useCallback(() => {
    files.forEach((f) => f.previewUrl && URL.revokeObjectURL(f.previewUrl));
    setFiles([]);
    onFilesChange([]);
    setErrors({});
  }, [files, onFilesChange]);

  /** 触发文件选择 */
  const triggerFileSelect = useCallback(() => {
    fileInputRef.current?.click();
  }, []);

  /** 处理拖拽 */
  const handleDrag = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.type === 'dragenter' || e.type === 'dragover') setDragActive(true);
      if (e.type === 'dragleave' || e.type === 'drop') setDragActive(false);
      if (e.type === 'drop') {
        addFiles(e.dataTransfer.files);
      }
    },
    [addFiles]
  );

  /** 处理 input change */
  const handleInputChange = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      if (e.target.files) addFiles(e.target.files);
      e.target.value = '';
    },
    [addFiles]
  );

  /** 格式化文件大小 */
  const formatSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  };

  const totalSize = files.reduce((sum, f) => sum + f.size, 0);
  const canAddMore = files.length < config.maxTotalFiles;

  return (
    <div className="material-uploader">
      <div
        className={`upload-zone ${dragActive ? 'drag-active' : ''} ${!canAddMore ? 'full' : ''}`}
        onDragEnter={handleDrag}
        onDragOver={handleDrag}
        onDragLeave={handleDrag}
        onDrop={handleDrag}
        onClick={canAddMore ? triggerFileSelect : undefined}
        role="button"
        tabIndex={canAddMore ? 0 : undefined}
        onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && canAddMore && triggerFileSelect()}
        aria-label={canAddMore ? '点击或拖拽上传文件' : '已达文件数上限'}
      >
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept={config.fileTypes.map((ft: { accept: string }) => ft.accept).join(',')}
          onChange={handleInputChange}
          style={{ display: 'none' }}
          aria-hidden="true"
        />

        {files.length === 0 ? (
          <div className="upload-empty">
            <svg className="upload-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="17 8 12 3 7 8" />
              <line x1="12" y1="3" x2="12" y2="15" />
            </svg>
            <p className="upload-title">拖拽文件到此处，或点击选择</p>
            <p className="upload-hint">
              支持：{config.fileTypes.map((ft: { label: string }) => ft.label).join('、')} · 单文件 ≤{config.maxFileSize / 1024 / 1024}MB · 共 {config.maxTotalFiles} 个
            </p>
          </div>
        ) : (
          <div className="upload-preview">
            <p className="upload-title">
              已选择 {files.length} / {config.maxTotalFiles} 个文件 · 总计 {formatSize(totalSize)}
              {files.length >= config.maxTotalFiles && <span className="chip warn">已达上限</span>}
            </p>
          </div>
        )}
      </div>

      {files.length > 0 && (
        <div className="file-list" role="list" aria-label="已选择文件">
          {files.map((file) => (
            <div key={file.id} className="file-item" role="listitem">
              <div className="file-preview">
                {file.previewUrl && file.type === 'video' && (
                  <video src={file.previewUrl} muted preload="metadata" playsInline />
                )}
                {file.previewUrl && file.type === 'image' && <img src={file.previewUrl} alt="" />}
                {file.previewUrl && file.type === 'audio' && (
                  <audio src={file.previewUrl} controls preload="metadata" />
                )}
                {!file.previewUrl && (
                  <div className="file-type-icon" aria-hidden="true">
                    {file.type === 'video' && (
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                        <polygon points="23 7 16 12 23 17 23 7" />
                        <rect x="1" y="5" width="15" height="14" rx="2" ry="2" />
                      </svg>
                    )}
                    {file.type === 'audio' && (
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                        <path d="M9 18V5l12-2v13" />
                        <circle cx="6" cy="18" r="3" />
                        <circle cx="18" cy="16" r="3" />
                      </svg>
                    )}
                    {file.type === 'image' && (
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                        <rect x="3" y="3" width="18" height="18" rx="2" ry="2" />
                        <circle cx="8.5" cy="8.5" r="1.5" />
                        <polyline points="21 15 16 10 5 21" />
                      </svg>
                    )}
                    {file.type === 'document' && (
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                        <polyline points="14 2 14 8 20 8" />
                        <line x1="16" y1="13" x2="8" y2="13" />
                        <line x1="16" y1="17" x2="8" y2="17" />
                        <polyline points="10 9 9 9 8 9" />
                      </svg>
                    )}
                  </div>
                )}
              </div>
              <div className="file-info">
                <p className="file-name" title={file.name}>{file.name}</p>
                <p className="file-meta">
                  <span className="chip">{file.typeLabel}</span>
                  <span>{formatSize(file.size)}</span>
                </p>
                {file.error && <p className="file-error">{file.error}</p>}
                {errors[file.name] && <p className="file-error">{errors[file.name]}</p>}
              </div>
              <button
                type="button"
                className="file-remove"
                onClick={(e) => { e.stopPropagation(); removeFile(file.id); }}
                aria-label={`移除 ${file.name}`}
              >
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <line x1="18" y1="6" x2="6" y2="18" />
                  <line x1="6" y1="6" x2="18" y2="18" />
                </svg>
              </button>
            </div>
          ))}
        </div>
      )}

      {Object.keys(errors).length > 0 && (
        <div className="upload-errors" role="alert">
          {Object.entries(errors).map(([name, error]) => (
            <p key={name} className="error">⚠ {name}：{error}</p>
          ))}
        </div>
      )}

      {files.length > 0 && (
        <div className="upload-actions">
          <button type="button" className="btn ghost" onClick={clearFiles}>清空全部</button>
        </div>
      )}
    </div>
  );
}