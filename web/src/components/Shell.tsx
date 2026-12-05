
import type { Mode, ModeSnapshot, View } from '../types';

interface ShellProps {
  view: View;
  onView: (view: View) => void;
  mode: Mode;
  snapshot: ModeSnapshot | null;
  error: string;
  onModeChanged: () => void;
}

const NAV: Array<{ key: View; label: string }> = [
  { key: 'A', label: '切片工厂' },
  { key: 'B', label: '播出导演' },
  { key: 'material', label: '素材导入' },
  { key: 'audit', label: '审计' },
  { key: 'alerts', label: '告警' },
  { key: 'metrics', label: '命中看板' },
  { key: 'dyhub', label: 'DyHub' },
];

export function Shell(props: ShellProps) {

  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-mark" aria-hidden="true" />
        <span>liveHub <small>控制台 V2</small></span>
      </div>
      <nav className="nav" aria-label="主导航">
        {NAV.map((item) => (
          <button
            key={item.key}
            type="button"
            aria-current={props.view === item.key ? 'page' : undefined}
            onClick={() => props.onView(item.key)}
          >
            {item.label}
          </button>
        ))}
      </nav>
      <span className="spacer" />
    </header>
  );
}
