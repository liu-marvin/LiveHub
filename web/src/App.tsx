import { useEffect, useState } from 'react';
import { ApiError, get } from './lib/api';
import type { Mode, ModeSnapshot, View } from './types';
import { Shell } from './components/Shell';
import { ConsoleA } from './pages/ConsoleA';
import { ConsoleB } from './pages/ConsoleB';
import { AuditPage } from './pages/AuditPage';
import { DyhubPage } from './pages/DyhubPage';
import { MaterialImport } from './pages/MaterialImport';

export function App() {
  const [view, setView] = useState<View>('B');
  const [mode, setMode] = useState<Mode>('unconfigured');
  const [snapshot, setSnapshot] = useState<ModeSnapshot | null>(null);
  const [error, setError] = useState('');
  const [assetsVersion, setAssetsVersion] = useState(0);
  // 提升到 App 层级，页面切换时保持状态
  const [dyhubRoom, setDyhubRoom] = useState('243662118740');
  const [liveRoom, setLiveRoom] = useState('243662118740');

  const refreshMode = async () => {
    try {
      const data = await get<ModeSnapshot>('/api/mode');
      setMode(data.mode);
      setSnapshot(data);
      setError('');
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    }
  };

  useEffect(() => {
    void refreshMode();
  }, []);

  return (
    <div className="app">
      <Shell
        view={view}
        onView={setView}
        mode={mode}
        snapshot={snapshot}
        error={error}
        onModeChanged={refreshMode}
      />
      <main className="page">
        {view === 'A' ? (
          <ConsoleA onAssetsChanged={() => setAssetsVersion((v) => v + 1)} />
        ) : null}
        {view === 'B' ? (
          <ConsoleB
            onModeChanged={refreshMode}
            assetsVersion={assetsVersion}
            dyhubRoom={dyhubRoom}
            setDyhubRoom={setDyhubRoom}
            liveRoom={liveRoom}
            setLiveRoom={setLiveRoom}
          />
        ) : null}
        {view === 'audit' ? <AuditPage kind="audit" /> : null}
        {view === 'alerts' ? <AuditPage kind="alerts" /> : null}
        {view === 'metrics' ? <AuditPage kind="metrics" /> : null}
        {view === 'dyhub' ? <DyhubPage /> : null}
        {view === 'material' ? <MaterialImport onAssetsChanged={() => setAssetsVersion((v) => v + 1)} /> : null}
      </main>
    </div>
  );
}
