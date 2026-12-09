import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, get, post } from '../lib/api';
import { connectWithRetry } from '../lib/reconnectingSocket';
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
import { outPose, parsePlaybackFrame, isRecord } from './playback';

const COMMON_CATEGORY_KEYS = new Set([
  'opening', 'interaction', 'transition', 'rhythm', 'fallback',
]);

function filterBySku(clips: PreviewClip[], sku: string): PreviewClip[] {
  if (!sku) return clips;
  return clips.filter((clip) => (
    !clip.product_id || clip.product_id === sku || COMMON_CATEGORY_KEYS.has(clip.clip_category ?? '')
  ));
}

// ===== 预览专用调度逻辑已移除（Ticket 06）=====
// 预览现在是纯镜像模式：仅在收到 WebSocket play 帧时播放切片
// 所有调度逻辑（冷场、转场、队列）已下沉至 B-core (System B)

interface EventDecision {
  clips?: string[];
  played?: number;
  status?: string;
  reason?: string | null;
  product_id?: string | null;
  trigger_phrase?: string | null;
  overlay?: { attempted?: boolean; accepted?: boolean; reason?: string };
}

interface EventResult {
  decision?: EventDecision;
}

type TimelineStatus = 'pending' | 'unmatched' | 'throttled' | 'queued' | 'playing' | 'played';

interface LiveInteractionItem {
  id: string;
  kind: string;
  user: string;
  text: string;
  at: number;
  source: string;
  scheduled: string;
  note: string;
  status: TimelineStatus;
}

interface AuditResultRow {
  audit_id: number;
  event_id: string;
  action: string;
}

const TIMELINE_STATUS_LABEL: Record<TimelineStatus, string> = {
  pending: '待调度',
  unmatched: '未命中规则',
  throttled: '切换限流',
  queued: '待播放队列',
  playing: '播放中',
  played: '已播完',
};

const TIMELINE_STATUS_FILTERS: ReadonlyArray<{ value: TimelineStatus; label: string }> = [
  { value: 'pending', label: '待调度' },
  { value: 'unmatched', label: '未命中规则' },
  { value: 'throttled', label: '切换限流' },
  { value: 'queued', label: '待播放队列' },
  { value: 'playing', label: '播放中' },
  { value: 'played', label: '已播完' },
];

const KIND_LABEL: Record<string, string> = {
  chat: '弹幕',
  enter: '进场',
  member: '进场',
  follow: '关注',
  like: '点赞',
  gift: '礼物',
  timer: '冷场',
};

const FAILED_DECISIONS = new Set([
  'unmatched', 'ignored', 'rejected', 'degraded', 'throttled',
]);

function timelineKind(kind: string): string {
  return KIND_LABEL[kind] ?? kind;
}

function readString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function roomToken(raw: string): string {
  const fromUrl = raw.match(/live\.douyin\.com\/(\d+)/);
  return fromUrl ? fromUrl[1] : raw.replace(/\D/g, '');
}

function dyhubUser(ev: Record<string, unknown>): string {
  const user = isRecord(ev['user']) ? ev['user'] : {};
  return readString(user['nickname']) || readString(user['id']) || '用户';
}

function dyhubText(ev: Record<string, unknown>): string {
  const data = isRecord(ev['data']) ? ev['data'] : {};
  const kind = readString(ev['type']);
  if (kind === 'chat') {
    const direct = readString(data['content']);
    if (direct) return direct;
    const parts = Array.isArray(data['parts']) ? data['parts'] : [];
    return parts.map((part) => isRecord(part) ? readString(part['text']) : '').join('');
  }
  if (kind === 'gift') {
    const name = readString(data['giftName']) || '礼物';
    const rawCount = data['repeatCount'];
    const count = typeof rawCount === 'number' && rawCount > 0 ? Math.floor(rawCount) : 1;
    return `${name}x${count}`;
  }
  if (kind === 'member') return `${dyhubUser(ev)} 来了`;
  if (kind === 'follow') return `${dyhubUser(ev)} 关注了直播间`;
  if (kind === 'like') return '点赞';
  return '';
}

interface StreamResult {
  accepted?: boolean;
  clip_id?: string;           // 兼容旧 /api/stream/play
  current_clip?: string;      // 新 /api/stream/start 返回
  bundle_version?: string;    // 新 /api/stream/start 返回
  phase?: string;             // 新 /api/stream/start 返回
  streaming?: boolean;        // 新 /api/stream/start 返回
  source?: string;
  scene?: string;
  rtmp_endpoint_redacted?: string;
  dyhub?: { registered?: boolean; reason?: string };
  error?: string;
}

interface DyhubWebhookTarget {
  id: string;
  roomId: string;
  url: string;
}

interface DyhubWebhookList {
  webhooks?: DyhubWebhookTarget[];
}

interface DyhubRoomInfo {
  roomId: string;
  status: string;
}

interface DyhubRoomList {
  rooms?: DyhubRoomInfo[];
}

interface DyhubRegisterResult {
  registered: boolean;
  reason: string;
  room_id: string;
}

async function dyhubRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path.replace(/^\/api\//, '/api/console/dyhub/'), {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  });
  const payload: unknown = await response.json().catch(() => ({}));
  const record: Record<string, unknown> = typeof payload === 'object' && payload !== null
    ? payload as Record<string, unknown>
    : {};
  if (!response.ok || typeof record['error'] === 'string') {
    const message = typeof record['error'] === 'string'
      ? record['error'] : `HTTP ${response.status}`;
    throw new Error(message);
  }
  return payload as T;
}

interface ConsoleBProps {
  onModeChanged: () => void;
  assetsVersion: number;
  dyhubRoom: string;
  setDyhubRoom: (room: string) => void;
  liveRoom: string;
  setLiveRoom: (room: string) => void;
}

export function ConsoleB({
  onModeChanged,
  assetsVersion,
  dyhubRoom,
  setDyhubRoom,
  liveRoom,
  setLiveRoom,
}: ConsoleBProps) {
  const [status, setStatus] = useState<StatusB | null>(null);
  const [stream, setStream] = useState<ModeSnapshot | null>(null);
  const [index, setIndex] = useState<PreviewIndex | null>(null);
  const [clipId, setClipId] = useState('');
  const [eventText, setEventText] = useState('多少钱？');
  const [eventKind, setEventKind] = useState('chat');
  const [eventIntent, setEventIntent] = useState('price');
  const [skuFilter, setSkuFilter] = useState('');
  const [triggerPhrase, setTriggerPhrase] = useState('');
  const [logs, setLogs] = useState<PlayLogEntry[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [activeSlot, setActiveSlot] = useState(0);
  const [scenes, setScenes] = useState<SceneInfo[]>([]);
  const [currentScene, setCurrentScene] = useState('');
  const [presets, setPresets] = useState<SceneEventPreset[]>([]);
  const [switchingScene, setSwitchingScene] = useState(false);
  const [dyhubRoomState, setDyhubRoomState] = useState('未知');
  const [dyhubWebhook, setDyhubWebhook] = useState('未注册');
  const [dyhubBusy, setDyhubBusy] = useState(false);
  interface ColdSceneConfig {
    weighted?: { weights: Record<string, number> };
    fixed_sequence?: string[];
  }

  const [coldSceneStrategy, setColdSceneStrategy] = useState('round_robin');
  const [coldSceneConfig, setColdSceneConfig] = useState<ColdSceneConfig>({});
  const [coldSceneConfigBusy, setColdSceneConfigBusy] = useState(false);
  const [liveItems, setLiveItems] = useState<LiveInteractionItem[]>([]);
  const [liveState, setLiveState] = useState('未连接');
  const [liveNote, setLiveNote] = useState('');
  const [bCoreState, setBCoreState] = useState('未连接');
  const [sourceFilter, setSourceFilter] = useState('');
  const [kindFilter, setKindFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');

  const videoRefs = useRef<[HTMLVideoElement | null, HTMLVideoElement | null]>([null, null]);
  const activeSlotRef = useRef(0);
  const switchTokenRef = useRef(0);
  const clipsRef = useRef<PreviewClip[]>([]);
  const currentClipIdRef = useRef('');
  const currentSeqRef = useRef(0);
  const safeRef = useRef(false);
  const followingObsRef = useRef(false);
  const obsClockRef = useRef<{
    clipId: string; position: number; receivedAt: number; playing: boolean;
  } | null>(null);
  const pendingObsClipRef = useRef('');
  const sceneConfiguredRef = useRef(true);
  const skuFilterRef = useRef('');
  const allClipsRef = useRef<PreviewClip[]>([]);
  const assetsVersionRef = useRef(assetsVersion);
  const seenLiveIdsRef = useRef<Set<string>>(new Set());
  const auditSyncFailedRef = useRef(false);
  const auditCursorRef = useRef(0);
  // 预加载相关状态（仅预加载，不自动播放）
  const preloadClipIdRef = useRef<string>('');
  const preloadSeqRef = useRef(0);

  const appendLog = useCallback((entry: PlayLogEntry) => {
    setLogs((current) => [...current.slice(-199), entry]);
  }, []);

  const markScheduled = useCallback((eventId: string, clipId: string) => {
    if (!eventId || !clipId) return;
    setLiveItems((current) => current.map((item) => (
      item.id === eventId
        ? { ...item, scheduled: clipId, status: 'queued' as const, note: '' }
        : item
    )));
  }, []);

  const addConsoleEvent = useCallback((payload: EventPayload, decision: EventDecision | undefined) => {
    const clips = decision?.clips ?? [];
    const status = decision?.status ?? '';
    const failed = FAILED_DECISIONS.has(status);
    // 保留具体失败状态用于显示，throttled 单独展示
    const displayStatus: TimelineStatus = failed
      ? (status === 'throttled' ? 'throttled' : 'unmatched')
      : (clips.length > 0 ? 'queued' : 'pending');
    setLiveItems((current) => [{
      id: payload.event_id,
      kind: payload.kind,
      user: 'console',
      text: payload.text ?? '',
      at: Date.now(),
      source: '模拟',
      scheduled: failed ? '' : (clips[0] ?? ''),
      note: failed ? (decision?.reason ?? '未命中规则') : '',
      status: displayStatus,
    }, ...current].slice(0, 50));
  }, []);

  // 预加载下一个切片到 standby video（不播放，只缓冲）
  const preloadNextClip = useCallback((clipId: string) => {
    if (!clipId || clipId === preloadClipIdRef.current) return;
    const slot = 1 - activeSlotRef.current;
    const video = videoRefs.current[slot];
    if (!video) return;

    preloadClipIdRef.current = clipId;
    preloadSeqRef.current += 1;
    const seq = preloadSeqRef.current;

    video.muted = true;
    video.preload = 'auto';
    video.src = `/api/preview/${encodeURIComponent(clipId)}?seq=${seq}`;
    video.load(); // 触发预加载，不播放
  }, []);

  const syncObsPosition = useCallback((video: HTMLVideoElement, clipId: string, force = false) => {
    const clock = obsClockRef.current;
    if (!clock || clock.clipId !== clipId || !Number.isFinite(video.duration) || video.duration <= 0) {
      return null;
    }
    const elapsed = clock.playing ? (performance.now() - clock.receivedAt) / 1000 : 0;
    const target = Math.min(Math.max(0, video.duration - 0.05), clock.position + elapsed);
    if (force || Math.abs(video.currentTime - target) > 0.35) {
      video.currentTime = target;
    }
    return clock.playing;
  }, []);

  const playClip = useCallback((nextClipId: string, reason: string): boolean => {
    // OBS may still be on air after B restarts in SAFE. Mirroring a
    // confirmed stream is read-only; keep blocking local playout in SAFE.
    if (!nextClipId || (safeRef.current && reason !== 'obs.follow')) return false;
    const slot = 1 - activeSlotRef.current;
    const video = videoRefs.current[slot];
    if (!video) return false;

    const token = ++switchTokenRef.current;
    currentSeqRef.current += 1;
    let settled = false;
    let fallbackTimer: number | null = null;

    const commit = async () => {
      if (settled || token !== switchTokenRef.current) return;
      settled = true;
      if (fallbackTimer !== null) window.clearTimeout(fallbackTimer);
      video.removeEventListener('canplay', commit);
      video.muted = true;
      try {
        const obsPlaying = reason === 'obs.follow' ? syncObsPosition(video, nextClipId, true) : null;
        if (obsPlaying === false) video.pause();
        else await video.play();
      } catch (caught) {
        if (token === switchTokenRef.current) {
          if (reason === 'obs.follow') pendingObsClipRef.current = '';
          setError(`网页预览播放失败：${caught instanceof Error ? caught.message : String(caught)}`);
        }
        return;
      }
      if (token !== switchTokenRef.current) return;
      if (reason === 'obs.follow') pendingObsClipRef.current = '';
      const previousSlot = activeSlotRef.current;
      // 瞬时切换 activeSlot：OBS 端已完成视频硬切 + 音频 120ms 交叉淡化
      // 前端仅需同步 activeSlot 状态，CSS 处理不透明度硬切（无 transition）
      activeSlotRef.current = slot;
      setActiveSlot(slot);
      currentClipIdRef.current = nextClipId;
      setClipId(nextClipId);
      // 清除预加载状态（当前片段已播放）
      if (preloadClipIdRef.current === nextClipId) {
        preloadClipIdRef.current = '';
      }
      setLiveItems((current) => current.map((item) => (
        (!safeRef.current || reason !== 'obs.follow') && item.scheduled === nextClipId && item.status === 'queued'
          ? { ...item, status: 'playing' as const }
          : item
      )));
      appendLog({ type: reason, clip_id: nextClipId, at: Date.now() });

      // 旧视频在切换瞬间暂停（OBS 已隐藏，前端同步暂停释放资源）
      const old = videoRefs.current[previousSlot];
      if (old && previousSlot !== activeSlotRef.current) old.pause();

      // 播放提交后，立即预加载下一片段（实现真正的双缓冲）
      // 后端已推送下一个 play 帧，前端只需在本地预加载以备不时之需
      const current = clipsRef.current.find((clip) => clip.clip_id === nextClipId);
      const next = current ? outPose(current) : '';
      if (next) {
        const nextClip = clipsRef.current.find((c) => c.in_pose === next || c.semantic?.in_pose === next);
        if (nextClip) preloadNextClip(nextClip.clip_id);
      }
    };

    // 如果预加载的就是当前要播放的，直接使用预加载的 video（无需重新 load）
    if (preloadClipIdRef.current === nextClipId && video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) {
      // 预加载已就绪，直接提交
      commit();
      return true;
    }

    // 否则正常加载
    video.addEventListener('canplay', commit, { once: true });
    video.muted = true;
    video.preload = 'auto';
    video.src = `/api/preview/${encodeURIComponent(nextClipId)}?seq=${currentSeqRef.current}`;
    video.load();
    // 缩短 fallback 到 800ms（预加载机制下大概率不会触发）
    fallbackTimer = window.setTimeout(commit, 800);
    return true;
  }, [appendLog, preloadNextClip, syncObsPosition]);

  const handleEnded = useCallback((slot: number) => {
    if (slot !== activeSlotRef.current) return;
    setLiveItems((current) => current.map((item) => (
      item.status === 'playing' ? { ...item, status: 'played' as const } : item
    )));
    // 纯镜像模式：clip 结束不自动续播，等待后端 play 帧
    // OBS 跟随模式由 followObs 轮询同步
  }, []);

  const [currentBundleVersion, setCurrentBundleVersion] = useState<string>('');

  const refresh = useCallback(async () => {
    try {
      const [nextStatus, nextIndex, nextStream] = await Promise.all([
        get<StatusB>('/api/status?profile=B'),
        get<PreviewIndex>('/api/preview/clips'),
        get<ModeSnapshot>('/api/mode'),
      ]);
      setStatus(nextStatus);
      setStream(nextStream);

      // 从 status 获取当前激活的 bundle version
      const bundleVersion = nextStatus?.bundle_state?.bundle_version ?? nextIndex.bundle_version;
      if (bundleVersion) setCurrentBundleVersion(bundleVersion);

      // 预览 clips：不过滤 bundle_version，显示场景下所有 bundle 的 clips
      const availableClips = sceneConfiguredRef.current
        ? nextIndex.clips.filter((clip) => clip.available)
        : [];
      allClipsRef.current = availableClips;
      const visibleClips = filterBySku(availableClips, skuFilterRef.current);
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

  useEffect(() => {
    let alive = true;
    let running = false;
    const followObs = async () => {
      if (running) return;
      running = true;
      try {
        const snapshot = await get<ModeSnapshot>('/api/stream/status');
        if (!alive) return;
        setStream(snapshot);
        if (snapshot.streaming === null) return;
        const wasFollowing = followingObsRef.current;
        followingObsRef.current = snapshot.streaming;
        if (!snapshot.streaming) {
          obsClockRef.current = null;
          pendingObsClipRef.current = '';
          if (wasFollowing) {
            const current = videoRefs.current[activeSlotRef.current];
            if (current?.ended) {
              // 后端已停止推流，前端仅清理状态
            }
          }
          return;
        }
        const clipId = snapshot.current_clip?.trim() ?? '';
        const cursor = snapshot.media_cursor_ms;
        const state = snapshot.media_state;
        obsClockRef.current = typeof cursor === 'number' && Number.isFinite(cursor) && cursor >= 0 &&
          (state === 'OBS_MEDIA_STATE_PLAYING' || state === 'OBS_MEDIA_STATE_PAUSED' || state === 'OBS_MEDIA_STATE_ENDED')
          ? { clipId, position: cursor / 1000, receivedAt: performance.now(), playing: state === 'OBS_MEDIA_STATE_PLAYING' }
          : null;
        if (!clipId || pendingObsClipRef.current === clipId ||
            !allClipsRef.current.some((clip) => clip.clip_id === clipId)) return;
        const current = videoRefs.current[activeSlotRef.current];
        if (currentClipIdRef.current !== clipId || (current?.ended && !obsClockRef.current)) {
          pendingObsClipRef.current = clipId;
          if (!playClip(clipId, 'obs.follow')) pendingObsClipRef.current = '';
        } else if (current) {
          const playing = syncObsPosition(current, clipId, current.ended);
          if (playing === false) current.pause();
          if (playing === true && current.paused && current.duration - current.currentTime > 0.1) {
            current.muted = true;
            void current.play().catch(() => { /* retry on the next OBS sample */ });
          }
        }
      } catch {
        // A polling failure is not evidence that OBS stopped.
      } finally {
        running = false;
      }
    };
    void followObs();
    const timer = window.setInterval(() => { void followObs(); }, 1000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [playClip, syncObsPosition]);

  useEffect(() => {
    skuFilterRef.current = skuFilter;
    const visible = filterBySku(allClipsRef.current, skuFilter);
    clipsRef.current = visible;
    setIndex((current) => current
      ? { ...current, clips: visible, clip_count: visible.length }
      : current);
  }, [skuFilter]);

  useEffect(() => {
    if (assetsVersionRef.current === assetsVersion) return;
    assetsVersionRef.current = assetsVersion;
    void refresh();
  }, [assetsVersion, refresh]);

  const refreshDyhub = useCallback(async (targetRoom?: string) => {
    const rawRoom = (targetRoom ?? dyhubRoom).trim();
    const token = roomToken(rawRoom) || rawRoom;
    try {
      const [hooks, rooms] = await Promise.all([
        dyhubRequest<DyhubWebhookList>('/api/webhooks'),
        dyhubRequest<DyhubRoomList>('/api/rooms'),
      ]);
      const registered = hooks.webhooks?.some(
        (target) => target.url.includes('/api/dyhub/callback')
          && (!token || String(target.roomId) === token),
      ) === true;
      setDyhubWebhook(registered ? '已注册' : '未注册');
      const room = rooms.rooms?.find((item) => item.roomId === token);
      setDyhubRoomState(room ? room.status : '未连接');
    } catch {
      setDyhubWebhook('dyhub 不可用');
      setDyhubRoomState('dyhub 不可用');
    }
  }, [dyhubRoom]);

  const refreshColdSceneConfig = useCallback(async () => {
    if (!currentScene) return;
    try {
      const catalog = await get<SceneCatalog>('/api/scenes');
      const scene = catalog.scenes.find((s) => s.key === currentScene);
      if (scene) {
        setColdSceneStrategy(scene.cold_scene_strategy ?? 'round_robin');
        setColdSceneConfig((scene.cold_scene_config as ColdSceneConfig) ?? {});
      }
    } catch {
      // ignore
    }
  }, [currentScene]);

  const updateColdSceneConfig = async () => {
    if (!currentScene || coldSceneConfigBusy) return;
    setColdSceneConfigBusy(true);
    setError('');
    try {
      await fetch(`/api/scene/${encodeURIComponent(currentScene)}/config`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          cold_scene_strategy: coldSceneStrategy,
          cold_scene_config: coldSceneConfig,
        }),
      });
      await refreshColdSceneConfig();
      appendLog({ type: 'cold_scene_config.updated', message: JSON.stringify({ strategy: coldSceneStrategy, config: coldSceneConfig }), at: Date.now() });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setColdSceneConfigBusy(false);
    }
  };

  useEffect(() => {
    void refreshDyhub();
  }, []);

  const connectDyhubRoom = async () => {
    const room = dyhubRoom.trim();
    const token = roomToken(room);
    if (!token) {
      setError('请填写 roomid 或直播间链接');
      return;
    }
    setDyhubBusy(true);
    setError('');
    try {
      const result = await dyhubRequest<{ ok?: boolean }>('/api/rooms/connect', {
        method: 'POST',
        body: JSON.stringify({ roomId: token }),
      });
      appendLog({ type: 'dyhub.connect', message: JSON.stringify(result), at: Date.now() });
      try {
        const linked = await post<DyhubRegisterResult>('/api/dyhub/register', {
          room_id: token,
        });
        appendLog({ type: 'dyhub.link', message: JSON.stringify(linked), at: Date.now() });
        if (!linked.registered) {
          setError(`DyHub 回调注册失败：${linked.reason || '未知原因'}`);
        }
      } catch (regErr) {
        setError(regErr instanceof Error ? regErr.message : String(regErr));
      }
      setLiveRoom(token);
      await refreshDyhub(token);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setDyhubBusy(false);
    }
  };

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
      if (alive) await refreshColdSceneConfig();
    };
    void bootstrap();
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const disconnect = connectWithRetry(
      `${scheme}://${window.location.hostname}:8766/ws`,
      (state) => setBCoreState({ connecting: '连接中', connected: '已连接', reconnecting: '重连中' }[state]),
      (event) => {
        const frame = parsePlaybackFrame(event.data);
        if (!frame) return;
        if (frame.kind === 'play') {
          const clip = frame.data['clip_id'];
          const eventId = frame.data['event_id'];
          const bundleVersion = frame.data['bundle_version'];
          const reason = frame.data['reason']; // Ticket 04: reason 字段
          const clipIdValue = typeof clip === 'string' ? clip : '';
          if (clipIdValue) {
            playClip(clipIdValue, typeof reason === 'string' ? reason : 'event.play');
            markScheduled(typeof eventId === 'string' ? eventId : '', clipIdValue);
            // 同步 bundle_version：后端切换 bundle 时会在 play 帧中带上新的 bundle_version
            if (typeof bundleVersion === 'string' && bundleVersion) {
              setCurrentBundleVersion(bundleVersion);
            }
            return;
          }
        }
        if (frame.kind === 'status') {
          // Ticket 08: status 帧镜像
          const streaming = frame.data['streaming'];
          const currentClip = frame.data['current_clip'];
          const mediaCursorMs = frame.data['media_cursor_ms'];
          const mediaState = frame.data['media_state'];
          const bundleVersion = frame.data['bundle_version'];

          if (streaming === true) {
            followingObsRef.current = true;
            // 如果当前预览的 clip 与 OBS 不同，同步切换
            if (typeof currentClip === 'string' && currentClip && currentClip !== currentClipIdRef.current) {
              playClip(currentClip, 'status.sync');
            }
            // 更新 obsClockRef 用于位置同步
            if (typeof mediaCursorMs === 'number' && mediaCursorMs >= 0 && typeof currentClip === 'string') {
              const stateStr = typeof mediaState === 'string' ? mediaState : 'OBS_MEDIA_STATE_PLAYING';
              obsClockRef.current = {
                clipId: currentClip,
                position: mediaCursorMs / 1000,
                receivedAt: performance.now(),
                playing: stateStr === 'OBS_MEDIA_STATE_PLAYING',
              };
            }
          } else if (streaming === false) {
            followingObsRef.current = false;
            obsClockRef.current = null;
            // 推流停止：暂停当前视频
            const video = videoRefs.current[activeSlotRef.current];
            if (video && !video.paused) {
              video.pause();
            }
          }
          if (typeof bundleVersion === 'string' && bundleVersion) {
            setCurrentBundleVersion(bundleVersion);
          }
          return;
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
      },
    );
    return () => {
      alive = false;
      disconnect();
    };
  }, [appendLog, playClip, markScheduled, refresh]);

  useEffect(() => {
    const token = roomToken(liveRoom);
    if (!token) {
      setLiveState('未连接');
      setLiveNote('请填写有效的 roomid 或直播间链接');
      return;
    }
    setLiveState('连接中');
    setLiveNote('');
    setLiveItems([]);
    seenLiveIdsRef.current.clear();
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const socket = new WebSocket(
      `${scheme}://${window.location.hostname}:8757/ws?roomId=${encodeURIComponent(token)}`
      + '&types=chat,gift,member,like,follow',
    );
    socket.onmessage = (event: MessageEvent<string>) => {
      let payload: unknown;
      try { payload = JSON.parse(event.data); } catch { return; }
      if (!isRecord(payload)) return;
      const kind = readString(payload['type']);
      if (kind === '__hello' || kind === '__connecting') {
        setLiveState('连接中');
        setLiveNote(readString(payload['error']));
        return;
      }
      if (kind === '__connected') {
        setLiveState('已连接');
        setLiveNote('');
        return;
      }
      if (kind === '__error') {
        setLiveState('连接失败');
        setLiveNote(readString(payload['error']) || 'dyhub 房间连接失败');
        return;
      }
      const id = readString(payload['id']);
      if (!id || seenLiveIdsRef.current.has(id)) return;
      seenLiveIdsRef.current.add(id);
      const mirror = readString(payload['platform']) === 'livehub'
        || readString(payload['rawMethod']) === 'livehub.mirror';
      const item: LiveInteractionItem = {
        id,
        kind,
        user: dyhubUser(payload),
        text: dyhubText(payload),
        at: Date.now(),
        source: 'dyhub',
        scheduled: '',
        note: mirror ? '镜像事件 · 不调度' : '待调度',
        status: 'pending',
      };
      setLiveItems((current) => [item, ...current].slice(0, 50));
    };
    socket.onerror = () => {
      setLiveState('连接失败');
      setLiveNote('dyhub WebSocket 不可用');
    };
    socket.onclose = () => {
      setLiveState((current) => current === '已连接' ? '已断开' : current);
    };
    return () => socket.close();
  }, [liveRoom]);

  useEffect(() => {
    let alive = true;
    const syncAuditResults = async (): Promise<void> => {
      try {
        // /api/audit 按 audit_id ASC 只返回最早的 200 行；必须用 cursor 增量
        // 拉取，否则表内超过 200 行后新写入的未命中/限流审计永远读不到。
        const audit = await get<{ items: AuditResultRow[] }>(
          `/api/audit?limit=200&cursor=${auditCursorRef.current}`,
        );
        if (!alive) return;
        auditSyncFailedRef.current = false;
        const unmatched = new Set<string>();
        const throttled = new Set<string>();
        const rejected = new Set<string>();
        const ignored = new Set<string>();
        const degraded = new Set<string>();
        for (const row of audit.items) {
          if (row.action === 'clip_unmatched') unmatched.add(row.event_id);
          if (row.action === 'clip_throttled') throttled.add(row.event_id);
          // 新增：覆盖整包拒绝、realism拒绝、各类降级
          if (row.action === 'clip_rejected') rejected.add(row.event_id);
          if (row.action === 'clip_ignored') ignored.add(row.event_id);
          if (row.action === 'clip_degraded') degraded.add(row.event_id);
        }
        const last = audit.items[audit.items.length - 1];
        if (last) auditCursorRef.current = last.audit_id;
        setLiveItems((current) => current.map((item): LiveInteractionItem => {
          if (item.source !== 'dyhub' || item.status !== 'pending') return item;
          const unmatchedKey = `unmatched-dyhub-${item.id}`;
          const throttledKey = `throttled-dyhub-${item.id}`;
          const rejectedKey = `rejected-dyhub-${item.id}`;
          const ignoredKey = `ignored-dyhub-${item.id}`;
          const degradedKey = `degraded-dyhub-${item.id}`;
          if (unmatched.has(unmatchedKey)) {
            return { ...item, status: 'unmatched', note: '未命中规则' };
          }
          if (throttled.has(throttledKey)) {
            return { ...item, status: 'throttled', note: '切换限流（12 次/分）' };
          }
          if (rejected.has(rejectedKey)) {
            return { ...item, status: 'unmatched', note: '整包拒绝：索引缺失或池为空' };
          }
          if (ignored.has(ignoredKey)) {
            return { ...item, status: 'unmatched', note: 'Realism引擎拒绝' };
          }
          if (degraded.has(degradedKey)) {
            return { ...item, status: 'unmatched', note: '处理降级：内部错误' };
          }
          return item;
        }));
      } catch (caught) {
        if (!alive || auditSyncFailedRef.current) return;
        auditSyncFailedRef.current = true;
        appendLog({
          type: 'audit.result_sync_failed',
          message: caught instanceof ApiError ? caught.message : String(caught),
          at: Date.now(),
        });
      }
    };
    void syncAuditResults();
    const timer = window.setInterval(() => { void syncAuditResults(); }, 5000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [appendLog]);

  const switchScene = async (target: SceneInfo) => {
    if (target.key === currentScene || switchingScene) return;
    setSwitchingScene(true);
    setError('');
    try {
      const result = await post<SceneSwitchResult>('/api/scene/switch', { scene: target.key });
      sceneConfiguredRef.current = result.configured;
      switchTokenRef.current += 1;
      // 重置预加载状态
      preloadClipIdRef.current = '';
      preloadSeqRef.current = 0;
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
        ? { ...scene, primary_bundle_version: result.primary_bundle_version,
            bundle_versions: result.bundle_versions,
            configured: result.configured, events: result.events }
        : scene));
      setCurrentScene(result.scene);
      setPresets(result.events);
      const first = result.events[0];
      setEventIntent(first?.intent ?? '');
      setEventText(first?.text ?? '');
      setEventKind(first?.key ?? 'chat');
      await refresh();
      await refreshColdSceneConfig();
      const clip = clipsRef.current[0];
      if (result.configured && clip) playClip(clip.clip_id, 'scene.switch');
      const versions = result.bundle_versions?.length ? result.bundle_versions.join(', ') : (result.primary_bundle_version ?? '未配置资源');
      appendLog({
        type: 'scene.switch',
        message: `${result.scene} · ${versions}`,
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
        product_id: skuFilter || undefined,
        trigger_phrase: triggerPhrase.trim() || (preset ? preset.text : undefined),
      };
      const data = await post<EventResult>('/api/event', payload);
      appendLog({ type: 'event.sent', message: JSON.stringify(data), at: Date.now() });
      addConsoleEvent(payload, data.decision);
      const decision = data.decision;
      if (decision?.status === 'unmatched') {
        appendLog({
          type: 'event.unmatched',
          message: `${decision.reason ?? 'no matching clip'}${decision.trigger_phrase ? ` · ${decision.trigger_phrase}` : ''}`,
          at: Date.now(),
        });
      }
      const clips = decision?.clips ?? [];
      if ((decision?.played ?? 0) > 0 && clips.length > 0) {
        playClip(clips[0], 'event.play');
      }
      await refresh();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  const startStream = async () => {
    setBusy(true);
    setError('');
    try {
      const result = await post<StreamResult>('/api/stream/start', {
        request_id: `web-stream-start-${Date.now()}`,
        room_id: roomToken(dyhubRoom.trim()) || undefined,
      });
      appendLog({ type: 'stream.start', message: JSON.stringify(result), at: Date.now() });
      if (result.accepted) {
        setStream((prev) => prev ? { ...prev, mode: 'live', streaming: true, current_clip: result.current_clip } : prev);
        if (result.dyhub) {
          appendLog({ type: 'dyhub.link', message: JSON.stringify(result.dyhub), at: Date.now() });
        }
        await refreshDyhub();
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
      const result = await post<{ streaming?: boolean | null }>('/api/stream/stop', {
        request_id: `web-stream-stop-${Date.now()}`,
      });
      appendLog({ type: 'stream.stop', message: JSON.stringify(result), at: Date.now() });
      setStream((prev) => prev ? { ...prev, streaming: result.streaming ?? null } : prev);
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
        // 重置预加载状态
        preloadClipIdRef.current = '';
        preloadSeqRef.current = 0;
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

  const skuOptions = useMemo(
    () => Array.from(new Set((index?.clips ?? [])
      .map((clip) => clip.product_id)
      .filter((id): id is string => Boolean(id)))),
    [index],
  );
  const sourceOptions = useMemo(
    () => Array.from(new Set(liveItems.map((item) => item.source))),
    [liveItems],
  );
  const kindOptions = useMemo(
    () => Array.from(new Set(liveItems.map((item) => item.kind))),
    [liveItems],
  );
  const visibleItems = useMemo(() => liveItems.filter((item) => (
    (!sourceFilter || item.source === sourceFilter)
    && (!kindFilter || item.kind === kindFilter)
    && (!statusFilter || item.status === statusFilter)
  )), [liveItems, sourceFilter, kindFilter, statusFilter]);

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
            ? (() => {
                const scene = scenes.find((s) => s.key === currentScene);
                const versions = scene?.bundle_versions?.length
                  ? scene.bundle_versions.join(', ')
                  : (scene?.primary_bundle_version ?? '未配置');
                const activeBundle = currentBundleVersion ? ` · 当前激活: ${currentBundleVersion}` : '';
                return `当前资源：${versions} · 事件预设 ${presets.length} 条${activeBundle}`;
              })()
            : '正在加载场景…'}
          {switchingScene ? ' · 切换中…' : ''}
        </p>
        <ErrorText message={error} />
      </section>

      {currentScene && (
        <section className="card" style={{ marginBottom: 18 }}>
          <h2>冷场策略配置</h2>
          <div className="field">
            <label htmlFor="cold-scene-strategy">冷场策略</label>
            <select
              id="cold-scene-strategy"
              value={coldSceneStrategy}
              onChange={(e) => setColdSceneStrategy(e.target.value)}
              disabled={coldSceneConfigBusy}
            >
              <option value="round_robin">轮询</option>
              <option value="weighted">加权随机</option>
              <option value="fixed_sequence">固定序列</option>
              <option value="disabled">禁用</option>
            </select>
          </div>
          {coldSceneStrategy === 'weighted' && (
            <div className="field">
              <label htmlFor="cold-scene-weights">权重配置 (JSON)</label>
              <textarea
                id="cold-scene-weights"
                value={JSON.stringify(coldSceneConfig.weighted?.weights ?? {}, null, 2)}
                onChange={(e) => {
                  try {
                    const weights = JSON.parse(e.target.value);
                    setColdSceneConfig({ ...coldSceneConfig, weighted: { weights } });
                  } catch {
                    // ignore invalid JSON
                  }
                }}
                disabled={coldSceneConfigBusy}
                rows={4}
                style={{ fontFamily: 'monospace', fontSize: '12px' }}
              />
              <p className="hint">格式: {"{"}"bundle_group_name": weight, ...{"}"}</p>
            </div>
          )}
          {coldSceneStrategy === 'fixed_sequence' && (
            <div className="field">
              <label htmlFor="cold-scene-sequence">固定序列 (JSON)</label>
              <textarea
                id="cold-scene-sequence"
                value={JSON.stringify(coldSceneConfig.fixed_sequence ?? [], null, 2)}
                onChange={(e) => {
                  try {
                    const sequence = JSON.parse(e.target.value);
                    setColdSceneConfig({ ...coldSceneConfig, fixed_sequence: sequence });
                  } catch {
                    // ignore invalid JSON
                  }
                }}
                disabled={coldSceneConfigBusy}
                rows={3}
                style={{ fontFamily: 'monospace', fontSize: '12px' }}
              />
              <p className="hint">格式: ["bundle_group_name1", "bundle_group_name2", ...]</p>
            </div>
          )}
          <div className="actions">
            <button
              className="btn primary"
              type="button"
              disabled={coldSceneConfigBusy}
              onClick={() => void updateColdSceneConfig()}
            >
              {coldSceneConfigBusy ? '保存中…' : '保存配置'}
            </button>
          </div>
          <p className="hint">
            轮询：按 bundle_groups 顺序轮流切换；加权随机：根据配置权重随机选择；固定序列：按预设顺序切换；禁用：不自动切换。
          </p>
        </section>
      )}

      <section className="grid cols-3" style={{ marginBottom: 18 }}>
        <Card title="合规状态"><Stat label="state" value={status?.compliance_state ?? '—'} /></Card>
        <Card title="播出事件"><Stat label="play_event" value={status?.play_events ?? 0} /></Card>
        <Card title="AI 标识"><Stat label="ai_label" value={status?.env === 'LIVE' ? 'LIVE' : 'always-on'} /></Card>
      </section>

      <div className="grid cols-2">
        <div className="grid">
        <Card title="切片预览">
          <div className="field">
            <label htmlFor="sku-filter">SKU 过滤</label>
            <select id="sku-filter" value={skuFilter}
              onChange={(e) => setSkuFilter(e.target.value)}>
              <option value="">全部（含通用切片）</option>
              {skuOptions.map((sku) => (
                <option key={sku} value={sku}>{sku}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="clip-select">选择切片</label>
            <select id="clip-select" value={clipId} onChange={(e) => {
              const value = e.target.value;
              if (!value) return;
              playClip(value, 'manual');
            }}>
              {index?.clips.map((clip) => (
                <option key={clip.clip_id} value={clip.clip_id}>
                  {clip.clip_id}
                  {clip.product_id ? ` · ${clip.product_id}` : ''}
                  {clip.action ? ` · ${clip.action}` : ''}
                  {clip.has_variable_info ? ' · 含可变信息' : ''}
                </option>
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
          <p className="hint">{currentBundleVersion || index?.bundle_version || '无 ACTIVE 资源包'} · Range 206 · 零上游调用 · A/B 淡入衔接</p>
        </Card>

        <Card title="事件时间线" badge={`${visibleItems.length} / ${liveItems.length} 条`}>
          <div className="stat-grid">
            <Stat label="订阅房间" value={roomToken(liveRoom) || '—'} />
            <Stat label="连接状态" value={liveState} />
            <Stat label="调度结果通道" value={bCoreState} />
          </div>
          {liveNote ? <p className="hint">{liveNote}</p> : null}
          {bCoreState !== '已连接' ? (
            <p className="hint">正在尝试连接 B-core WS 8766。断线期间未收到结果的事件可能仍显示「待调度」。</p>
          ) : null}
          <div className="timeline-filters">
            <select aria-label="来源筛选" value={sourceFilter}
              onChange={(event) => setSourceFilter(event.target.value)}>
              <option value="">全部来源</option>
              {sourceOptions.map((source) => (
                <option key={source} value={source}>{source}</option>
              ))}
            </select>
            <select aria-label="类型筛选" value={kindFilter}
              onChange={(event) => setKindFilter(event.target.value)}>
              <option value="">全部类型</option>
              {kindOptions.map((kind) => (
                <option key={kind} value={kind}>{timelineKind(kind)}</option>
              ))}
            </select>
            <select aria-label="结果筛选" value={statusFilter}
              onChange={(event) => setStatusFilter(event.target.value)}>
              <option value="">全部结果</option>
              {TIMELINE_STATUS_FILTERS.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </div>
          <div className="timeline-list" aria-live="polite">
            {visibleItems.length === 0 ? (
              <div className="timeline-empty">
                {liveItems.length === 0 ? '等待事件…' : '当前筛选无匹配事件'}
              </div>
            ) : visibleItems.map((item) => (
              <div className="timeline-row" key={item.id} title={item.note || undefined}>
                <span className="timeline-at">
                  {new Date(item.at).toLocaleTimeString('zh-CN', { hour12: false })}
                </span>
                <span className="timeline-source">{item.source}</span>
                <span className="timeline-kind">{timelineKind(item.kind)}</span>
                <span className="timeline-text">{item.text || item.user || '—'}</span>
                <span className={`timeline-status ${item.status}`}>
                  {TIMELINE_STATUS_LABEL[item.status]}
                </span>
              </div>
            ))}
          </div>
          <p className="hint">
            事件来自 dyhub WS 8757；调度结果依赖 B-core WS 8766（需 uvicorn WebSocket 协议库），未命中与切换限流由只读审计增量补标；播放仅推进已排队事件。
          </p>
        </Card>
        </div>

        <div className="grid">
          <Card title="OBS 推流控制">
            <div className="stat-grid">
              <Stat label="mode" value={stream?.mode ?? '—'} />
              <Stat label="streaming" value={stream?.streaming === true ? '推流中' : stream?.streaming === false ? '未推流' : '状态未知'} />
              <Stat label="endpoint" value={stream?.rtmp_endpoint_redacted || '—'} />
            </div>
            {stream?.last_error ? <p className="hint">{stream.last_error}</p> : null}
            <div className="actions">
              <button
                className="btn primary"
                type="button"
                disabled={busy || stream?.streaming !== false}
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

          <Card title="DyHub 事件接入">
            <div className="field">
              <label htmlFor="dyhub-room">直播间 roomid / 链接</label>
              <input
                id="dyhub-room"
                value={dyhubRoom}
                onChange={(event) => setDyhubRoom(event.target.value)}
                placeholder="243662118740 或 https://live.douyin.com/..."
              />
            </div>
            <div className="stat-grid">
              <Stat label="房间状态" value={dyhubRoomState} />
              <Stat label="回调 Webhook" value={dyhubWebhook} />
            </div>
            <div className="actions">
              <button
                className="btn"
                type="button"
                disabled={dyhubBusy}
                onClick={() => void connectDyhubRoom()}
              >
                连接房间
              </button>
              <button
                className="btn"
                type="button"
                disabled={dyhubBusy}
                onClick={() => void refreshDyhub()}
              >
                刷新状态
              </button>
            </div>
            <p className="hint">
              B-core 启动时按 <code>DYHUB_ROOM_ID</code> 把 <code>/api/dyhub/callback</code> 幂等注册到 dyhub，
              连接/切换房间与开始推流时会同步重注册到当前房间；弹幕事件经 Webhook 回到播出调度，结果不回写 dyhub。
            </p>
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
              <label htmlFor="event-trigger">触发短语（可选）</label>
              <input id="event-trigger" value={triggerPhrase}
                placeholder="例如：背后再看一下呗"
                onChange={(e) => setTriggerPhrase(e.target.value)} />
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