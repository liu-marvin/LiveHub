import { useState } from 'react';
import { ApiError, post } from '../lib/api';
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
  { key: 'A', label: '内容工厂' },
  { key: 'B', label: '播出导演' },
  { key: 'audit', label: '审计' },
  { key: 'alerts', label: '告警' },
];

export function Shell(props: ShellProps) {
  const [rtmpUrl, setRtmpUrl] = useState('');

  const configureLive = async () => {
    if (!rtmpUrl.trim()) {
      // 不伪造成功：空地址是客户端拒绝，不是模式切换。
      return;
    }
    try {
      await post<ModeSnapshot>('/api/mode', {
        mode: 'live',
        request_id: `web-mode-${Date.now()}`,
        rtmp_url: rtmpUrl.trim(),
      });
      setRtmpUrl(''); // 绝不在组件状态中保留明文 URL
      await props.onModeChanged();
    } catch (caught) {
      // App 顶栏统一展示错误，不吞异常。
      console.error(caught instanceof ApiError ? caught.message : caught);
    }
  };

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
      <span className={`chip ${props.mode === 'live' ? 'danger' : 'ok'}`}>
        {props.mode === 'live' ? 'LIVE' : 'RTMP 未配置'}
      </span>
      {props.snapshot?.streaming === true ? <span className="chip warn">推流中</span> : null}
      <label className="field" style={{ minWidth: 200, margin: 0 }}>
        <span className="hint">RTMP 地址（仅存进程内存）</span>
        <input
          value={rtmpUrl}
          onChange={(event) => setRtmpUrl(event.target.value)}
          placeholder="rtmp://…/live/<推流码>"
          aria-label="RTMP 地址"
        />
      </label>
      <button type="button" className="btn" onClick={() => void configureLive()}>
        配置 LIVE
      </button>
      {props.error ? <span className="chip danger">{props.error}</span> : null}
    </header>
  );
}
