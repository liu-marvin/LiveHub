import { useState, useCallback, useMemo } from 'react';
import type { MaterialFile, SceneImportConfig } from '../types';
import { TALENT_BUNDLE_GROUPS } from '../pages/materialImportConfig';

/** Bundle 分组配置 */
export interface BundleGroup {
  id: string;
  name: string;
  code: string;       // 英文 code，用于版本号命名
  description: string;
  fileIds: string[];  // 属于该分组的文件 ID
  color: string;      // UI 区分颜色
}

const BUNDLE_GROUP_COLORS = [
  '#5eead4', '#60a5fa', '#f472b6', '#a78bfa', '#4ade80', '#fb923c',
  '#eab308', '#14b8a6', '#ef4444', '#8b5cf6',
];

/** 生成唯一 ID */
function generateId(prefix: string = 'group') {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

/** 根据名称生成 code（小写，下划线分隔，仅字母数字下划线） */
function generateCodeFromName(name: string, existingCodes: string[] = []): string {
  // 1. 优先匹配预设的才艺分组代码
  const preset = TALENT_BUNDLE_GROUPS.find(g => g.name === name);
  if (preset) return preset.code;

  // 2. 尝试转换为英文 code（去除中文、特殊字符）
  let code = name
    .toLowerCase()
    .replace(/[\s\/]+/g, '_')
    .replace(/[^a-z0-9_]/g, '')
    .substring(0, 32);

  // 3. 如果生成的 code 为空或仅包含下划线，生成唯一回退代码
  if (!code || /^_+$/.test(code)) {
    let fallback = 'custom';
    let counter = 1;
    while (existingCodes.includes(`${fallback}_${counter}`)) {
      counter++;
    }
    code = `${fallback}_${counter}`;
  }

  // 4. 确保不与现有 code 冲突
  let finalCode = code;
  let suffix = 1;
  while (existingCodes.includes(finalCode)) {
    finalCode = `${code}_${suffix}`;
    suffix++;
  }

  return finalCode;
}

/** 默认分组名称生成器 */
function generateDefaultName(existingNames: string[], index: number): string {
  const baseNames = ['音乐组', '舞蹈组', '混合组', '组'];
  const base = baseNames[index % baseNames.length];
  let name = base;
  let counter = 1;
  while (existingNames.includes(name)) {
    name = `${base}${counter}`;
    counter++;
  }
  return name;
}

interface BundleGroupManagerProps {
  /** 场景配置 */
  config: SceneImportConfig;
  /** 已上传的文件列表 */
  files: MaterialFile[];
  /** 当前的分组状态 */
  groups: BundleGroup[];
  /** 分组变更回调 */
  onGroupsChange: (groups: BundleGroup[]) => void;
  /** 是否只读（导入中等） */
  disabled?: boolean;
}

export function BundleGroupManager({
  config,
  files,
  groups,
  onGroupsChange,
  disabled = false,
}: BundleGroupManagerProps) {
  /** 拖拽状态：正在拖拽的文件 ID */
  const [draggedFileId, setDraggedFileId] = useState<string | null>(null);
  /** 拖拽悬停的目标分组 ID（用于组间拖拽） */
  const [dragOverGroupId, setDragOverGroupId] = useState<string | null>(null);
  /** 正在编辑名称的分组 ID */
  const [editingGroupId, setEditingGroupId] = useState<string | null>(null);
  /** 编辑时的临时名称 */
  const [editName, setEditName] = useState('');
  /** 组内拖拽悬停：groupId -> { fileId, position: 'top' | 'bottom' } */
  const [dragOverInGroup, setDragOverInGroup] = useState<Record<string, { fileId: string; position: 'top' | 'bottom' }>>({});

  /** 获取未分配的文件 */
  const unassignedFiles = useMemo(() => {
    const assignedIds = new Set(groups.flatMap((g) => g.fileIds));
    return files.filter((f) => !assignedIds.has(f.id));
  }, [files, groups]);

  /** 获取分组的文件列表 - 按 fileIds 顺序显示 */
  const getGroupFiles = useCallback((group: BundleGroup): MaterialFile[] => {
    return group.fileIds
      .map((id) => files.find((f) => f.id === id))
      .filter((f): f is MaterialFile => f !== undefined);
  }, [files]);

  /** 添加新分组 */
  const handleAddGroup = useCallback(() => {
    if (disabled) return;
    const existingNames = groups.map((g) => g.name);
    const existingCodes = groups.map((g) => g.code);
    const name = generateDefaultName(existingNames, groups.length);
    const newGroup: BundleGroup = {
      id: generateId('group'),
      name,
      code: generateCodeFromName(name, existingCodes),
      description: '',
      fileIds: [],
      color: BUNDLE_GROUP_COLORS[groups.length % BUNDLE_GROUP_COLORS.length],
    };
    onGroupsChange([...groups, newGroup]);
    // 新建后自动进入编辑模式
    setEditingGroupId(newGroup.id);
    setEditName(newGroup.name);
  }, [groups, onGroupsChange, disabled]);

  /** 删除分组 */
  const handleRemoveGroup = useCallback((groupId: string) => {
    if (disabled) return;
    onGroupsChange(groups.filter((g) => g.id !== groupId));
  }, [groups, onGroupsChange, disabled]);

  /** 更新分组名称（同时更新 code） */
  const handleNameChange = useCallback((groupId: string, name: string) => {
    const trimmedName = name.trim();
    // 计算其他分组的 code，排除当前正在编辑的分组
    const otherCodes = groups.filter(g => g.id !== groupId).map(g => g.code);
    onGroupsChange(
      groups.map((g) =>
        g.id === groupId ? { ...g, name: trimmedName || g.name, code: generateCodeFromName(trimmedName, otherCodes) || g.code } : g
      )
    );
    setEditingGroupId(null);
  }, [groups, onGroupsChange]);

  /** 更新分组描述 */
  const handleDescriptionChange = useCallback((groupId: string, description: string) => {
    onGroupsChange(
      groups.map((g) => (g.id === groupId ? { ...g, description: description.trim() } : g))
    );
  }, [groups, onGroupsChange]);

  /** 开始编辑名称 */
  const handleStartEditName = useCallback((group: BundleGroup) => {
    if (disabled) return;
    setEditingGroupId(group.id);
    setEditName(group.name);
  }, [disabled]);

  /** 取消编辑名称 */
  const handleCancelEditName = useCallback(() => {
    setEditingGroupId(null);
    setEditName('');
  }, []);

  /** 处理文件拖拽开始 */
  const handleDragStart = useCallback((e: React.DragEvent, fileId: string) => {
    if (disabled) return;
    setDraggedFileId(fileId);
    e.dataTransfer.effectAllowed = 'move';
  }, [disabled]);

  /** 处理文件拖拽结束 */
  const handleDragEnd = useCallback(() => {
    setDraggedFileId(null);
    setDragOverGroupId(null);
    setDragOverInGroup({});
  }, []);

  /** 处理分组拖拽进入（组间拖拽） */
  const handleDragOver = useCallback((e: React.DragEvent, groupId: string) => {
    if (disabled || !draggedFileId) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    setDragOverGroupId(groupId);
  }, [disabled, draggedFileId]);

  /** 处理分组拖拽离开 */
  const handleDragLeave = useCallback(() => {
    setDragOverGroupId(null);
  }, []);

  /** 处理文件放入分组（组间） */
  const handleDrop = useCallback(
    (e: React.DragEvent, targetGroupId: string) => {
      if (disabled || !draggedFileId) return;
      e.preventDefault();
      setDragOverGroupId(null);
      setDragOverInGroup(prev => {
        const next = { ...prev };
        delete next[targetGroupId];
        return next;
      });

      // 从原分组移除
      const newGroups = groups.map((g) => ({
        ...g,
        fileIds: g.fileIds.filter((id) => id !== draggedFileId),
      }));

      // 添加到目标分组（追加到末尾）
      const finalGroups = newGroups.map((g) =>
        g.id === targetGroupId ? { ...g, fileIds: [...g.fileIds, draggedFileId!] } : g
      );

      onGroupsChange(finalGroups);
      setDraggedFileId(null);
    },
    [disabled, draggedFileId, groups, onGroupsChange]
  );

  /** 处理组内拖拽进入（用于排序） */
  const handleInGroupDragOver = useCallback((e: React.DragEvent, groupId: string, targetFileId: string, position: 'top' | 'bottom') => {
    if (disabled || !draggedFileId || draggedFileId === targetFileId) return;
    e.preventDefault();
    e.stopPropagation(); // 阻止冒泡到组级 drop handler
    e.dataTransfer.dropEffect = 'move';
    setDragOverInGroup(prev => ({ ...prev, [groupId]: { fileId: targetFileId, position } }));
  }, [disabled, draggedFileId]);

  /** 处理组内拖拽离开 */
  const handleInGroupDragLeave = useCallback((groupId: string) => {
    setDragOverInGroup(prev => {
      const next = { ...prev };
      delete next[groupId];
      return next;
    });
  }, []);

  /** 处理组内放置（排序） */
  const handleInGroupDrop = useCallback(
    (e: React.DragEvent, groupId: string, targetFileId: string, position: 'top' | 'bottom') => {
      if (disabled || !draggedFileId || draggedFileId === targetFileId) return;
      e.preventDefault();
      e.stopPropagation(); // 阻止冒泡到组级 drop handler
      setDragOverInGroup(prev => {
        const next = { ...prev };
        delete next[groupId];
        return next;
      });

      const group = groups.find(g => g.id === groupId);
      if (!group) return;

      // 在当前分组内重新排序
      const currentFileIds = group.fileIds;
      const fromIndex = currentFileIds.indexOf(draggedFileId);
      const toIndex = currentFileIds.indexOf(targetFileId);

      if (fromIndex === -1) return; // 不在同一组内

      const newFileIds = [...currentFileIds];
      newFileIds.splice(fromIndex, 1);

      const insertIndex = position === 'top' ? toIndex : toIndex + 1;
      newFileIds.splice(insertIndex, 0, draggedFileId);

      const finalGroups = groups.map((g) =>
        g.id === groupId ? { ...g, fileIds: newFileIds } : g
      );

      onGroupsChange(finalGroups);
      setDraggedFileId(null);
    },
    [disabled, draggedFileId, groups, onGroupsChange]
  );

  /** 处理未分配区域拖拽进入 */
  const handleUnassignedDragOver = useCallback((e: React.DragEvent) => {
    if (disabled || !draggedFileId) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    setDragOverGroupId('unassigned');
  }, [disabled, draggedFileId]);

  /** 处理未分配区域拖拽离开 */
  const handleUnassignedDragLeave = useCallback(() => {
    setDragOverGroupId(null);
  }, []);

  /** 处理未分配区域放入（移出分组） */
  const handleUnassignedDrop = useCallback(
    (e: React.DragEvent) => {
      if (disabled || !draggedFileId) return;
      e.preventDefault();
      setDragOverGroupId(null);
      setDragOverInGroup({});

      const newGroups = groups.map((g) => ({
        ...g,
        fileIds: g.fileIds.filter((id) => id !== draggedFileId),
      }));

      onGroupsChange(newGroups);
      setDraggedFileId(null);
    },
    [disabled, draggedFileId, groups, onGroupsChange]
  );

  /** 点击文件分配到分组（备选交互） */
  const handleFileClick = useCallback(
    (fileId: string, targetGroupId: string) => {
      if (disabled) return;
      const newGroups = groups.map((g) => ({
        ...g,
        fileIds: g.id === targetGroupId
          ? g.fileIds.includes(fileId)
            ? g.fileIds.filter((id) => id !== fileId)
            : [...g.fileIds, fileId]
          : g.fileIds.filter((id) => id !== fileId),
      }));
      onGroupsChange(newGroups);
    },
    [disabled, groups, onGroupsChange]
  );

  /** 校验是否可以继续（供父组件使用） */
  const canProceed = useMemo(() => {
    if (groups.length === 0) return false;
    if (groups.some((g) => g.fileIds.length === 0)) return false;
    const allAssigned = files.every((f) => groups.some((g) => g.fileIds.includes(f.id)));
    return allAssigned;
  }, [groups, files]);
  // 避免未使用警告
  void canProceed;

  if (files.length === 0) {
    return (
      <div className="bundle-group-empty">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
          <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z" />
          <polyline points="3.27 6.96 12 12.01 20.73 6.96" />
          <line x1="12" y1="22.08" x2="12" y2="12" />
        </svg>
        <p>请先在上一步上传素材文件</p>
      </div>
    );
  }

  return (
    <div className="bundle-group-manager">
      <div className="manager-header">
        <h3>配置 Bundle 分组</h3>
        <p className="hint">
          {config.key === 'talent'
            ? '将视频与音乐文件配对分组：每组包含 1 个音乐 + 多个舞蹈视频，组内视频不跨组调度'
            : '将素材文件分组，每组将生成独立的 Bundle'}
        </p>
      </div>

      {/* 未分配文件区域 */}
      <div
        className={`file-pool ${dragOverGroupId === 'unassigned' ? 'drag-over' : ''}`}
        onDragOver={handleUnassignedDragOver}
        onDragLeave={handleUnassignedDragLeave}
        onDrop={handleUnassignedDrop}
      >
        <div className="pool-header">
          <h4>未分配文件 ({unassignedFiles.length})</h4>
          {unassignedFiles.length > 0 && (
            <span className="hint">拖拽到右侧分组，或点击分组卡片分配</span>
          )}
        </div>
        <div className="file-pool-grid">
          {unassignedFiles.map((file) => (
            <div
              key={file.id}
              className={`file-card ${draggedFileId === file.id ? 'dragging' : ''}`}
              draggable={!disabled}
              onDragStart={(e) => handleDragStart(e, file.id)}
              onDragEnd={handleDragEnd}
              onClick={() => {}}
            >
              <div className="file-preview">
                {file.type === 'video' && file.previewUrl && (
                  <video src={file.previewUrl} muted playsInline />
                )}
                {file.type === 'audio' && (
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                    <path d="M11 5V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-9" />
                    <path d="M19 9V4a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v6" />
                  </svg>
                )}
                {file.type === 'image' && file.previewUrl && (
                  <img src={file.previewUrl} alt={file.name} />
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
              <div className="file-info">
                <span className="file-name" title={file.name}>{file.name}</span>
                <span className="file-meta">
                  <span className="chip">{file.typeLabel}</span>
                  <span>{(file.size / 1024 / 1024).toFixed(1)} MB</span>
                </span>
              </div>
            </div>
          ))}
          {unassignedFiles.length === 0 && (
            <div className="pool-empty">所有文件已分配</div>
          )}
        </div>
      </div>

      {/* 分组列表 */}
      <div className="groups-list">
        {groups.map((group, index) => {
          const groupFiles = getGroupFiles(group);
          const isDragOver = dragOverGroupId === group.id;
          const isEditing = editingGroupId === group.id;

          return (
            <div
              key={group.id}
              className={`group-card ${isDragOver ? 'drag-over' : ''}`}
              onDragOver={(e) => handleDragOver(e, group.id)}
              onDragLeave={handleDragLeave}
              onDrop={(e) => handleDrop(e, group.id)}
              style={{ '--group-color': group.color } as React.CSSProperties}
            >
              <div className="group-header">
                <div className="group-color-indicator" />
                {isEditing ? (
                  <input
                    type="text"
                    className="group-name-input"
                    value={editName}
                    onChange={(e) => setEditName(e.target.value)}
                    onBlur={() => handleNameChange(group.id, editName)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') handleNameChange(group.id, editName);
                      if (e.key === 'Escape') handleCancelEditName();
                    }}
                    autoFocus
                  />
                ) : (
                  <>
                    <h4
                      className="group-name"
                      onClick={() => handleStartEditName(group)}
                      title="点击编辑名称"
                    >
                      {group.name || `分组 ${index + 1}`}
                    </h4>
                    {group.code && (
                      <span className="group-code" title="用于版本号命名">{group.code}</span>
                    )}
                  </>
                )}
                <div className="group-actions">
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => handleStartEditName(group)}
                    disabled={disabled || isEditing}
                    aria-label="重命名"
                  >
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                      <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
                      <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
                    </svg>
                  </button>
                  <button
                    type="button"
                    className="icon-btn danger"
                    onClick={() => handleRemoveGroup(group.id)}
                    disabled={disabled || groups.length <= 1}
                    aria-label="删除分组"
                  >
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                      <polyline points="3 6 5 6 21 6" />
                      <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
                    </svg>
                  </button>
                </div>
              </div>

              {group.description && (
                <p className="group-description">{group.description}</p>
              )}

              {/* 分组文件区域 - 只处理组间拖拽的容器，不拦截组内事件 */}
              <div className="group-files">
                {groupFiles.length > 0 ? (
                  <div
                    className={`group-file-list ${dragOverInGroup[group.id] ? 'drag-over' : ''}`}
                  >
                    {groupFiles.map((file) => {
                      const dragState = dragOverInGroup[group.id];
                      const isDragOverTop = dragState?.fileId === file.id && dragState.position === 'top';
                      const isDragOverBottom = dragState?.fileId === file.id && dragState.position === 'bottom';

                      return (
                        <div
                          key={file.id}
                          className={`group-file-item ${draggedFileId === file.id ? 'dragging' : ''} ${isDragOverTop ? 'drag-over-top' : ''} ${isDragOverBottom ? 'drag-over-bottom' : ''}`}
                          draggable={!disabled}
                          onDragStart={(e) => handleDragStart(e, file.id)}
                          onDragEnd={handleDragEnd}
                          // 组内拖拽排序事件 - 阻止冒泡到组级容器
                          onDragOver={(e) => {
                            if (disabled || !draggedFileId || draggedFileId === file.id) return;
                            e.preventDefault();
                            e.stopPropagation(); // 关键：阻止冒泡到父容器的 handleDragOver
                            e.dataTransfer.dropEffect = 'move';
                            const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
                            const midY = rect.top + rect.height / 2;
                            const position = e.clientY < midY ? 'top' : 'bottom';
                            handleInGroupDragOver(e, group.id, file.id, position);
                          }}
                          onDragLeave={(e) => {
                            const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
                            if (e.clientY <= rect.top || e.clientY >= rect.bottom || e.clientX <= rect.left || e.clientX >= rect.right) {
                              handleInGroupDragLeave(group.id);
                            }
                          }}
                          onDrop={(e) => {
                            if (disabled || !draggedFileId || draggedFileId === file.id) return;
                            e.preventDefault();
                            e.stopPropagation();
                            // 实时计算 drop 位置，避免依赖异步 state
                            const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
                            const midY = rect.top + rect.height / 2;
                            const position = e.clientY < midY ? 'top' : 'bottom';
                            handleInGroupDrop(e, group.id, file.id, position);
                          }}
                        >
                          <div className="drag-handle" aria-label="拖拽排序" role="button" tabIndex={0}>
                            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                              <circle cx="9" cy="5" r="1.5" />
                              <circle cx="15" cy="5" r="1.5" />
                              <circle cx="9" cy="12" r="1.5" />
                              <circle cx="15" cy="12" r="1.5" />
                              <circle cx="9" cy="19" r="1.5" />
                              <circle cx="15" cy="19" r="1.5" />
                            </svg>
                          </div>
                          <div className="file-thumb">
                            {file.type === 'video' && file.previewUrl && (
                              <video src={file.previewUrl} muted playsInline />
                            )}
                            {file.type === 'audio' && (
                              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                                <path d="M11 5V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-9" />
                                <path d="M19 9V4a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v6" />
                              </svg>
                            )}
                            {file.type === 'image' && file.previewUrl && (
                              <img src={file.previewUrl} alt={file.name} />
                            )}
                            {file.type === 'document' && (
                              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                                <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                                <polyline points="14 2 14 8 20 8" />
                              </svg>
                            )}
                          </div>
                          <span className="file-name" title={file.name}>{file.name}</span>
                          <button
                            type="button"
                            className="icon-btn small"
                            onClick={(e) => {
                              e.stopPropagation();
                              handleFileClick(file.id, group.id);
                            }}
                            aria-label="移出分组"
                          >
                            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                              <line x1="18" y1="6" x2="6" y2="18" />
                              <line x1="6" y1="6" x2="18" y2="18" />
                            </svg>
                          </button>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="group-empty"
                    onDragOver={(e) => handleDragOver(e, group.id)}
                    onDragLeave={handleDragLeave}
                    onDrop={(e) => handleDrop(e, group.id)}
                    onClick={() => {}}
                  >
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                      <path d="M12 5v14M5 12h14" />
                    </svg>
                    <span>拖拽文件至此，或点击左侧文件分配</span>
                  </div>
                )}
              </div>

              <div className="group-footer">
                <label className="description-input">
                  <span>备注</span>
                  <input
                    type="text"
                    value={group.description}
                    onChange={(e) => handleDescriptionChange(group.id, e.target.value)}
                    placeholder="分组备注（可选）"
                    disabled={disabled}
                  />
                </label>
                <span className="file-count">{groupFiles.length} 个文件</span>
              </div>
            </div>
          );
        })}

        {/* 添加分组按钮 */}
        <button
          type="button"
          className="add-group-btn"
          onClick={handleAddGroup}
          disabled={disabled}
        >
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <line x1="12" y1="5" x2="12" y2="19" />
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
          <span>添加分组</span>
        </button>
      </div>

      {/* 底部状态 */}
      <div className="manager-footer">
        <div className="validation-status">
          {groups.length === 0 ? (
            <span className="status-warning">请至少创建一个分组</span>
          ) : groups.some((g) => g.fileIds.length === 0) ? (
            <span className="status-warning">每个分组至少需要 1 个文件</span>
          ) : files.some((f) => !groups.some((g) => g.fileIds.includes(f.id))) ? (
            <span className="status-warning">有 {unassignedFiles.length} 个文件未分配</span>
          ) : (
            <span className="status-success">所有文件已分配，可以继续</span>
          )}
        </div>
        <div className="stats">
          <span>{groups.length} 个分组</span>
          <span>{files.length} 个文件</span>
        </div>
      </div>
    </div>
  );
}