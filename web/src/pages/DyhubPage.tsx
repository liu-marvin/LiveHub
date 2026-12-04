import { useEffect, useState } from 'react';

const DYHUB_PORT = 8757;
const CHECK_TIMEOUT_MS = 3000;

type DyhubStatus = 'checking' | 'ready' | 'error';

function dyhubBase(): string {
  return `${window.location.protocol}//${window.location.hostname}:${DYHUB_PORT}`;
}

export function DyhubPage() {
  const [status, setStatus] = useState<DyhubStatus>('checking');
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), CHECK_TIMEOUT_MS);
    setStatus('checking');

    fetch(`${dyhubBase()}/api/stats`, { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        if (alive) setStatus('ready');
      })
      .catch(() => {
        if (alive) setStatus('error');
      })
      .finally(() => window.clearTimeout(timer));

    return () => {
      alive = false;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [attempt]);

  if (status === 'checking') {
    return <div className="dyhub-state">正在检查 DyHub 服务…</div>;
  }

  if (status === 'error') {
    return (
      <div className="dyhub-state">
        <p>DyHub 服务未就绪：{dyhubBase()}</p>
        <button className="btn" type="button" onClick={() => setAttempt((value) => value + 1)}>
          重试
        </button>
      </div>
    );
  }

  return (
    <div className="dyhub-wrap">
      <iframe className="dyhub-frame" src={dyhubBase()} title="DyHub 弹幕中台" />
    </div>
  );
}
