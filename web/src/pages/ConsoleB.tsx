import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, get, post } from '../lib/api';
import type {
  EventPayload,
  ModeSnapshot,
  PlayLogEntry,
  PreviewClip,
  PreviewIndex,
  SceneCatalog,
  SceneEventPreset,
  SceneInfo,
  SceneSwitchResult,
  StatusB,
} from '../types';
import { Card, ErrorText, Stat } from '../components/ui';
import {
  enqueuePending,
  parsePlaybackFrame,
  pickColdFieldClip,
  pickTransitionClip,
  shouldTriggerColdField,
} from './playback';

const FADE_MS = 180;
const COLD_FIELD_TIMEOUT_MS = 45_000;

interface EventDecision {
  clips?: string[];
  played?: number;
  status?: string;
}

interface EventResult {
  decision?: EventDecision;
}

interface StreamResult {
  accepted?: boolean;
  clip_id?: string;
  source?: string;
  scene?: string;
  rtmp_endpoint_redacted?: string;
  error?: string;
}

export function ConsoleB({ onModeChanged }: { onModeChanged: () => void }) {
  const [status, setStatus] = useState<StatusB | null>(null);
  const [stream, setStream] = useState<ModeSnapshot | null>(null);
  const [index, setIndex] = useState<PreviewIndex | null>(null);
  const [clipId, setClipId] = useState('');
  const [eventText, setEventText] = useState('多少钱？');
  const [eventKind, setEventKind] = useState('chat');
  const [eventIntent, setEventIntent] = useState('price');
  const [logs, setLogs] = useState<PlayLogEntry[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [activeSlot, setActiveSlot] = useState(0);
  const [scenes, setScenes] = useState<SceneInfo[]>([]);
  const [currentScene, setCurrentScene] = useState('');
  const [presets, setPresets] = useState<SceneEventPreset[]>([]);
  const [switchingScene, setSwitchingScene] = useState(false);

  const videoRefs = useRef<[HTMLVideoElement | null, HTMLVideoElement | null]>([null, null]);
  const activeSlotRef = useRef(0);
  const switchTokenRef = useRef(0);
  const fadeTimerRef = useRef<number | null>(null);
  const queueRef = useRef<ReturnType<typeof enqueuePending>['queue']>([]);
  const clipsRef = useRef<PreviewClip[]>([]);
  const currentClipIdRef = useRef('');
  const currentSeqRef = useRef(0);
  const lastDispatchAtRef = useRef<number>(Date.now());
  const lastEventIdRef = useRef('');
  const safeRef = useRef(false);
  const sceneConfiguredRef = useRef(true);

  const appendLog = useCallback((entry: PlayLogEntry) => {
    setLogs((current) => [...current.slice(-199), entry]);
  }, []);

  const playClip = useCallback((nextClipId: string, reason: string): boolean => {
    if (!nextClipId || safeRef.current) return false;
    const slot = 1 - activeSlotRef.current;
    const video = videoRefs.current[slot];
    if (!video) return false;

    const token = ++switchTokenRef.current;
    currentSeqRef.current += 1;
    let settled = false;
    let fallbackTimer: number | null = null;

    const commit = () => {
      if (settled || token !== switchTokenRef.current) return;
      settled = true;
      if (fallbackTimer !== null) window.clearTimeout(fallbackTimer);
      const previousSlot = activeSlotRef.current;
      void video.play().catch(() => {});
      activeSlotRef.current = slot;
      setActiveSlot(slot);
      currentClipIdRef.current = nextClipId;
      setClipId(nextClipId);
      appendLog({ type: reason, clip_id: nextClipId, at: Date.now() });
      if (fadeTimerRef.current !== null) window.clearTimeout(fadeTimerRef.current);
      fadeTimerRef.current = window.setTimeout(() => {
        const old = videoRefs.current[previousSlot];
        if (old && previousSlot !== activeSlotRef.current) old.pause();
      }, FADE_MS);
    };

    video.addEventListener('canplay', commit, { once: true });
    video.muted = true;
    video.src = `/api/preview/${encodeURIComponent(nextClipId)}?seq=${currentSeqRef.current}`;
    video.load();
    fallbackTimer = window.setTimeout(commit, 1200);
    return true;
  }, [appendLog]);

  const advancePlayback = useCallback(() => {
    const pending = queueRef.current.shift();
    if (pending) {
      playClip(pending.clipId, pending.reason);
      return;
    }
    const next = pickTransitionClip(clipsRef.current, currentClipIdRef.current);
    if (next) playClip(next, 'transition');
  }, [playClip]);

  const handleEnded = useCallback((slot: number) => {
    if (slot !== activeSlotRef.current) return;
    advancePlayback();
  }, [advancePlayback]);

  const enqueuePlay = useCallback((item: { clipId: string; reason: string; eventId?: string }) => {
    if (!item.clipId || safeRef.current) return;
    if (item.eventId) {
      if (item.eventId === lastEventIdRef.current) return;
      lastEventIdRef.current = item.eventId;
    }
    lastDispatchAtRef.current = Date.now();
    if (!currentClipIdRef.current) {
      playClip(item.clipId, item.reason);
      return;
    }
    const result = enqueuePending(queueRef.current, item);
    queueRef.current = result.queue;
    if (result.dropped) {
      appendLog({ type: 'queue.dropped', clip_id: result.dropped.clipId, at: Date.now() });
    }
    appendLog({ type: `${item.reason}.queued`, clip_id: item.clipId, at: Date.now() });
  }, [appendLog, playClip]);

  const refresh = useCallback(async () => {
    try {
      const [nextStatus, nextIndex, nextStream] = await Promise.all([
        get<StatusB>('/api/status?profile=B'),
        get<PreviewIndex>('/api/preview/clips'),
        get<ModeSnapshot>('/api/mode'),
      ]);
      setStatus(nextStatus);
      setStream(nextStream);
      const visibleClips = sceneConfiguredRef.current
        ? nextIndex.clips.filter((clip) => clip.available)
        : [];
      setIndex({ ...nextIndex, clips: visibleClips, clip_count: visibleClips.length });
      clipsRef.current = visibleClips;
      if (!currentClipIdRef.current && switchTokenRef.current === 0 && clipsRef.current[0]) {
        playClip(clipsRef.current[0].clip_id, 'baseline');
      }
      setError('');
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    }
  }, [playClip]);

  const applyIntent = useCallback((intent: string) => {
    const preset = presets.find((item) => item.intent === intent);
    setEventIntent(intent);
    if (preset) {
      setEventText(preset.text);
      setEventKind(preset.key);
    }
  }, [presets]);

  useEffect(() => {
    safeRef.current = status?.compliance_state === 'SAFE';
  }, [status]);

  useEffect(() => {
    let alive = true;
    const bootstrap = async () => {
      try {
        const catalog = await get<SceneCatalog>('/api/scenes');
        if (!alive) return;
        const active = catalog.scenes.find((scene) => scene.key === catalog.current_scene);
        setScenes(catalog.scenes);
        setCurrentScene(catalog.current_scene);
        setPresets(active?.events ?? []);
        sceneConfiguredRef.current = active?.configured ?? false;
        const first = active?.events[0];
        if (first) {
          setEventIntent(first.intent);
          setEventText(first.text);
          setEventKind(first.key);
        }
      } catch (caught) {
        if (alive) setError(caught instanceof ApiError ? caught.message : String(caught));
      }
      if (alive) await refresh();
    };
    void bootstrap();
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const socket = new WebSocket(`${scheme}://${window.location.hostname}:8766/ws`);
    socket.onmessage = (event: MessageEvent<string>) => {
      const frame = parsePlaybackFrame(event.data);
      if (!frame) return;
      if (frame.kind === 'play') {
        const clip = frame.data['clip_id'];
        const eventId = frame.data['event_id'];
        const clipIdValue = typeof clip === 'string' ? clip : '';
        if (clipIdValue) {
          enqueuePlay({
            clipId: clipIdValue,
            reason: 'event.play',
            eventId: typeof eventId === 'string' ? eventId : undefined,
          });
          return;
        }
      }
      const state = frame.data['state'];
      const message = frame.data['message'];
      appendLog({
        type: frame.kind,
        clip_id: typeof frame.data['clip_id'] === 'string' ? frame.data['clip_id'] : undefined,
        state: typeof state === 'string' ? state : undefined,
        message: typeof message === 'string' ? message : undefined,
        at: Date.now(),
      });
    };
    return () => {
      alive = false;
      socket.close();
    };
  }, [appendLog, enqueuePlay, refresh]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (safeRef.current) return;
      if (!shouldTriggerColdField(lastDispatchAtRef.current, Date.now(), COLD_FIELD_TIMEOUT_MS)) return;
      const next = pickColdFieldClip(clipsRef.current, currentClipIdRef.current);
      if (!next) return;
      enqueuePlay({ clipId: next, reason: 'coldfield' });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [enqueuePlay]);

  useEffect(() => () => {
    if (fadeTimerRef.current !== null) window.clearTimeout(fadeTimerRef.current);
  }, []);

  const switchScene = async (target: SceneInfo) => {
    if (target.key === currentScene || switchingScene) return;
    setSwitchingScene(true);
    setError('');
    try {
      const result = await post<SceneSwitchResult>('/api/scene/switch', { scene: target.key });
      sceneConfiguredRef.current = result.configured;
      queueRef.current = [];
      switchTokenRef.current += 1;
      if (fadeTimerRef.current !== null) {
        window.clearTimeout(fadeTimerRef.current);
        fadeTimerRef.current = null;
      }
      for (const video of videoRefs.current) {
        if (!video) continue;
        video.pause();
        video.removeAttribute('src');
        video.load();
      }
      currentClipIdRef.current = '';
      currentSeqRef.current = 0;
      setClipId('');
      setScenes((prev) => prev.map((scene) => scene.key === result.scene
        ? { ...scene, bundle_version: result.bundle_version,
            configured: result.configured, events: result.events }
        : scene));
      setCurrentScene(result.scene);
      setPresets(result.events);
      const first = result.events[0];
      setEventIntent(first?.intent ?? '');
      setEventText(first?.text ?? '');
      setEventKind(first?.key ?? 'chat');
      await refresh();
      const clip = clipsRef.current[0];
      if (result.configured && clip) playClip(clip.clip_id, 'scene.switch');
      appendLog({
        type: 'scene.switch',
        message: `${result.scene} · ${result.bundle_version ?? '未配置资源'}`,
        at: Date.now(),
      });
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setSwitchingScene(false);
    }
  };

  const sendEvent = async (preset?: SceneEventPreset) => {
    setBusy(true);
    setError('');
    try {
      const payload: EventPayload = {
        source: 'console',
        kind: preset?.key ?? eventKind,
        event_id: `web-evt-${Date.now()}`,
        text: preset ? preset.text : eventText,
        intent: preset ? preset.intent : eventIntent,
      };
      const data = await post<EventResult>('/api/event', payload);
      appendLog({ type: 'event.sent', message: JSON.stringify(data), at: Date.now() });
      const decision = data.decision;
      const clips = decision?.clips ?? [];
      if ((decision?.played ?? 0) > 0 && clips.length > 0) {
        enqueuePlay({ clipId: clips[0], reason: 'event.play', eventId: payload.event_id });
      }
      await refresh();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const startStream = async () => {
    const target = (clipId || currentClipIdRef.current || '').trim();
    if (!target) {
      setError('请先选择切片再开始推流');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const result = await post<StreamResult>('/api/stream/play', {
        clip_id: target,
        request_id: `web-stream-play-${Date.now()}`,
      });
      appendLog({ type: 'stream.play', clip_id: target, message: JSON.stringify(result), at: Date.now() });
      if (result.accepted) {
        setStream((prev) => prev ? { ...prev, mode: 'live', streaming: true, current_clip: target } : prev);
      }
      await refresh();
      await onModeChanged();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const stopStream = async () => {
    setBusy(true);
    setError('');
    try {
      const result = await post<{ streaming?: boolean }>('/api/stream/stop', {
        request_id: `web-stream-stop-${Date.now()}`,
      });
      appendLog({ type: 'stream.stop', message: JSON.stringify(result), at: Date.now() });
      setStream((prev) => prev ? { ...prev, streaming: result.streaming === true } : prev);
      await refresh();
      await onModeChanged();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const brake = async (path: '/api/emergency_stop' | '/api/recover') => {
    setBusy(true);
    setError('');
    try {
      await post<unknown>(path, {
        request_id: `web-${path.slice(5)}-${Date.now()}`,
        source: 'console',
        operator: 'operator',
        reason: 'web console action',
      });
      if (path === '/api/recover') {
        // SAFE 期间预览被暂停且视频已 ended；恢复后需主动重启播放队列。
        safeRef.current = false;
        const resume = currentClipIdRef.current || clipsRef.current[0]?.clip_id || '';
        currentClipIdRef.current = '';
        if (resume) playClip(resume, 'recover');
      }
      await refresh();
      await onModeChanged();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>播出导演</h1>
          <p>切片预览、事件注入、紧急制动与推流状态</p>
        </div>
        <div className="actions">
          <button className="btn danger" type="button" disabled={busy} onClick={() => void brake('/api/emergency_stop')}>
            紧急制动 → SAFE
          </button>
          <button className="btn" type="button" disabled={busy} onClick={() => void brake('/api/recover')}>
            从 SAFE 恢复
          </button>
        </div>
      </div>

      <section className="card" style={{ marginBottom: 18 }}>
        <h2>直播场景</h2>
        <div className="actions" role="group" aria-label="直播场景">
          {scenes.map((scene) => (
            <button
              key={scene.key}
              type="button"
              aria-pressed={scene.key === currentScene}
              className={scene.key === currentScene ? 'btn primary' : 'btn'}
              disabled={busy || switchingScene}
              onClick={() => void switchScene(scene)}
            >
              {scene.label}{scene.configured ? '' : ' · 未配置'}
            </button>
          ))}
        </div>
        <p className="hint">
          {currentScene
            ? `当前资源：${scenes.find((scene) => scene.key === currentScene)?.bundle_version ?? '未配置'} · 事件预设 ${presets.length} 条`
            : '正在加载场景…'}
          {switchingScene ? ' · 切换中…' : ''}
        </p>
        <ErrorText message={error} />
      </section>

      <section className="grid cols-3" style={{ marginBottom: 18 }}>
        <Card title="合规状态"><Stat label="state" value={status?.compliance_state ?? '—'} /></Card>
        <Card title="播出事件"><Stat label="play_event" value={status?.play_events ?? 0} /></Card>
        <Card title="AI 标识"><Stat label="ai_label" value={status?.env === 'LIVE' ? 'LIVE' : 'always-on'} /></Card>
      </section>

      <div className="grid cols-2">
        <Card title="切片预览">
          <div className="field">
            <label htmlFor="clip-select">选择切片</label>
            <select id="clip-select" value={clipId} onChange={(e) => {
              const value = e.target.value;
              if (!value) return;
              queueRef.current = [];
              lastDispatchAtRef.current = Date.now();
              playClip(value, 'manual');
            }}>
              {index?.clips.map((clip) => (
                <option key={clip.clip_id} value={clip.clip_id}>{clip.clip_id}</option>
              ))}
            </select>
          </div>
          <div className="video-wrap">
            <video
              ref={(node) => { videoRefs.current[0] = node; }}
              className={activeSlot === 0 ? 'preview-video active' : 'preview-video'}
              controls
              muted
              playsInline
              onEnded={() => handleEnded(0)}
            />
            <video
              ref={(node) => { videoRefs.current[1] = node; }}
              className={activeSlot === 1 ? 'preview-video active' : 'preview-video'}
              controls
              muted
              playsInline
              onEnded={() => handleEnded(1)}
            />
          </div>
          <p className="hint">{index?.bundle_version ?? '无 ACTIVE 资源包'} · Range 206 · 零上游调用 · A/B 淡入衔接</p>
        </Card>

        <div className="grid">
          <Card title="OBS 推流控制">
            <div className="stat-grid">
              <Stat label="mode" value={stream?.mode ?? '—'} />
              <Stat label="streaming" value={stream?.streaming ? '推流中' : '未推流'} />
              <Stat label="endpoint" value={stream?.rtmp_endpoint_redacted || '—'} />
            </div>
            {stream?.last_error ? <p className="hint">{stream.last_error}</p> : null}
            <div className="actions">
              <button
                className="btn primary"
                type="button"
                disabled={busy || stream?.streaming === true}
                onClick={() => void startStream()}
              >
                开始推流
              </button>
              <button
                className="btn danger"
                type="button"
                disabled={busy || stream?.streaming !== true}
                onClick={() => void stopStream()}
              >
                停止推流
              </button>
            </div>
            <p className="hint">切片写入 OBS 媒体源「媒体」，切到 AI_LIVE 场景并由 OBS 推流；RTMP 地址在 OBS 设置中配置。</p>
          </Card>

          <Card title="事件测试台">
            <div className="actions">
              {presets.map((preset, index) => (
                <button
                  key={`${preset.key}-${preset.label}-${index}`}
                  className={preset.intent === eventIntent ? 'btn primary' : 'btn'}
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    applyIntent(preset.intent);
                    void sendEvent(preset);
                  }}
                >
                  {preset.label}
                </button>
              ))}
              {presets.length === 0 ? <p className="hint">当前场景事件库为空</p> : null}
            </div>
            <h3>自定义事件</h3>
            <div className="field">
              <label htmlFor="event-text">文本</label>
              <input id="event-text" value={eventText} onChange={(e) => setEventText(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="event-intent">意图</label>
              <select id="event-intent" value={eventIntent} onChange={(e) => applyIntent(e.target.value)}>
                {presets.map((preset, index) => (
                  <option key={`${preset.intent}-${index}`} value={preset.intent}>
                    {preset.label} · {preset.intent}
                  </option>
                ))}
              </select>
            </div>
            <div className="actions">
              <button className="btn primary" type="button" disabled={busy} onClick={() => void sendEvent()}>发送事件</button>
            </div>
            <ErrorText message={error} />
          </Card>

          <Card title="播出日志">
            <div className="log" aria-live="polite">
              {logs.length === 0 ? <div>等待事件…</div> : logs.map((entry, idx) => (
                <div key={`${entry.at}-${idx}`}>
                  [{new Date(entry.at).toLocaleTimeString()}] {entry.type}
                  {entry.clip_id ? ` · ${entry.clip_id}` : ''}
                  {entry.state ? ` · ${entry.state}` : ''}
                  {entry.message ? ` · ${entry.message.slice(0, 140)}` : ''}
                </div>
              ))}
            </div>
          </Card>
        </div>
      </div>
    </>
  );
}
