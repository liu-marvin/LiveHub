import { useState } from 'react';
import type { SceneImportConfig } from '../pages/materialImportConfig';

interface SceneSelectorProps {
  scenes: SceneImportConfig[];
  onSelect: (scene: SceneImportConfig) => void;
  selectedScene?: SceneImportConfig;
  inline?: boolean;
}

export function SceneSelector({ scenes, onSelect, selectedScene, inline }: SceneSelectorProps) {
  const [hoveredKey, setHoveredKey] = useState<string | null>(null);

  return (
    <div className={`scene-selector ${inline ? 'inline' : ''}`}>
      {!inline && (
        <>
          <h2>选择导入场景</h2>
          <p className="hint">不同场景支持的素材类型、元数据字段不同，请根据实际业务选择</p>
        </>
      )}

      <div className="scene-grid" role="listbox" aria-label="导入场景">
        {scenes.map((scene) => {
          const isSelected = selectedScene?.key === scene.key;
          const fileTypeLabels = scene.fileTypes.map((ft) => ft.label).join('、');

          return (
            <button
              key={scene.key}
              type="button"
              role="option"
              aria-selected={isSelected}
              aria-label={`${scene.label}${isSelected ? '，已选中' : ''}`}
              className={`scene-card ${isSelected ? 'selected' : ''} ${hoveredKey === scene.key ? 'hovered' : ''}`}
              onClick={() => onSelect(scene)}
              onMouseEnter={() => setHoveredKey(scene.key)}
              onMouseLeave={() => setHoveredKey(null)}
            >
              <div className="scene-icon" aria-hidden="true">
                {SCENE_ICONS[scene.key]}
              </div>
              <div className="scene-info">
                <h3 className="scene-title">{scene.label}</h3>
                <p className="scene-desc">{scene.description}</p>
                <div className="scene-meta">
                  <span className="chip">{fileTypeLabels}</span>
                  <span className="chip">最多 {scene.maxTotalFiles} 个文件</span>
                  <span className="chip">单文件 ≤ {scene.maxFileSize / 1024 / 1024}MB</span>
                </div>
              </div>
              {isSelected && (
                <div className="scene-check" aria-hidden="true">
                  <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                </div>
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** 场景图标 SVG */
const SCENE_ICONS: Record<string, React.ReactNode> = {
  ecommerce: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="M21 6H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h18a2 2 0 0 1 2 2 2 2 0 0 1-2 2" />
      <path d="M3 12h18" />
      <path d="M12 6v12" />
    </svg>
  ),
  talent: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <circle cx="12" cy="12" r="10" />
      <path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83" />
    </svg>
  ),
  chitchat: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
    </svg>
  ),
  knowledge: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z" />
      <path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z" />
    </svg>
  ),
  local: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z" />
      <circle cx="12" cy="10" r="3" />
    </svg>
  ),
  matrix: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <rect x="3" y="3" width="7" height="7" rx="1" />
      <rect x="14" y="3" width="7" height="7" rx="1" />
      <rect x="3" y="14" width="7" height="7" rx="1" />
      <rect x="14" y="14" width="7" height="7" rx="1" />
    </svg>
  ),
  general: (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <circle cx="12" cy="12" r="10" />
      <path d="M12 8v4M12 16h.01M8 12h8M12 4v2M12 18v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41" />
    </svg>
  ),
};