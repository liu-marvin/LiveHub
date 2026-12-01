import { useEffect, useState } from 'react';
import { ApiError, get } from './lib/api';
import type { Mode, ModeSnapshot, View } from './types';
import { Shell } from './components/Shell';
import { ConsoleA } from './pages/ConsoleA';
import { ConsoleB } from './pages/ConsoleB';
import { AuditPage } from './pages/AuditPage';

export function App() {
  const [view, setView] = useState<View>('B');
  const [mode, setMode] = useState<Mode>('unconfigured');
  const [snapshot, setSnapshot] = useState<ModeSnapshot | null>(null);
  const [error, setError] = useState('');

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
        {view === 'A' ? <ConsoleA /> : null}
        {view === 'B' ? <ConsoleB onModeChanged={refreshMode} /> : null}
        {view === 'audit' ? <AuditPage kind="audit" /> : null}
        {view === 'alerts' ? <AuditPage kind="alerts" /> : null}
      </main>
    </div>
  );
}
