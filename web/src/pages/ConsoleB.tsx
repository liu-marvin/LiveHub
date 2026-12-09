import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiError, get, patch, post } from '../lib/api';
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
  WsStatusAudio,
} from '../types';
import { Card, ErrorText, Stat } from '../components/ui';
import { isRecord, parseWsMessage } from './playback';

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
  general_audio?: boolean;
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

interface AuditOutcome {
  status: TimelineStatus;
  note: string;
}

const AUDIT_PAGE_LIMIT = 200;
const MAX_AUDIT_OUTCOME_CACHE = 500;

const AUDIT_ACTION_OUTCOMES: ReadonlyArray<{
  action: string;
  prefix: string;
  outcome: AuditOutcome;
}> = [
  { action: 'clip_unmatched', prefix: 'unmatched-dyhub-', outcome: { status: 'unmatched', note: '未命中规则' } },
  { action: 'clip_throttled', prefix: 'throttled-dyhub-', outcome: { status: 'throttled', note: '切换限流（12 次/分）' } },
  { action: 'clip_rejected', prefix: 'rejected-dyhub-', outcome: { status: 'unmatched', note: '整包拒绝：索引缺失或池为空' } },
  { action: 'clip_ignored', prefix: 'ignored-dyhub-', outcome: { status: 'unmatched', note: 'Realism引擎拒绝' } },
  { action: 'clip_degraded', prefix: 'degraded-dyhub-', outcome: { status: 'unmatched', note: '处理降级：内部错误' } },
];

const AUDIT_OUTCOME_BY_ACTION: Readonly<Record<string, AuditOutcome>> = Object.fromEntries(
  AUDIT_ACTION_OUTCOMES.map(({ action, outcome }) => [action, outcome]),
);

function recordAuditOutcomes(
  cache: Map<string, AuditOutcome>,
  rows: ReadonlyArray<AuditResultRow>,
  descending: boolean,
): number | null {
  let maxAuditId: number | null = null;
  const ordered = descending ? [...rows].reverse() : rows;
  for (const row of ordered) {
    if (maxAuditId === null || row.audit_id > maxAuditId) {
      maxAuditId = row.audit_id;
    }
    const outcome = AUDIT_OUTCOME_BY_ACTION[row.action];
    if (!outcome) continue;
    const key = `${row.action}:${row.event_id}`;
    if (cache.has(key)) cache.delete(key);
    cache.set(key, outcome);
  }
  while (cache.size > MAX_AUDIT_OUTCOME_CACHE) {
    const oldest = cache.keys().next().value;
    if (oldest === undefined) break;
    cache.delete(oldest);
  }
  return maxAuditId;
}

function matchAuditOutcome(
  itemId: string,
  cache: ReadonlyMap<string, AuditOutcome>,
): AuditOutcome | undefined {
  for (const { action, prefix } of AUDIT_ACTION_OUTCOMES) {
    const outcome = cache.get(`${action}:${prefix}${itemId}`);
    if (outcome) return outcome;
  }
  return undefined;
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
  share: '分享',
  timer: '冷场',
};

// 与服务端调度中心权威支持事件一致（api.py intent_to_trigger + on_user_event 关键词切场）
const DEFAULT_EVENT_PRESETS: ReadonlyArray<SceneEventPreset> = [
  { key: 'enter', label: '用户进场', text: '欢迎新朋友来到直播间', intent: 'user_enter' },
  { key: 'like', label: '用户点赞', text: '点赞支持', intent: 'user_like' },
  { key: 'gift', label: '用户刷礼物', text: '送出玫瑰x1', intent: 'user_gift' },
  { key: 'share', label: '用户分享直播间', text: '分享了直播间', intent: 'user_share' },
  { key: 'follow', label: '用户关注', text: '关注了主播', intent: 'user_follow' },
  { key: 'chat', label: '弹幕关键词匹配', text: '来一段舞蹈', intent: '' },
];

const GLOBAL_AUDIO_INTENTS = new Set([
  'user_enter',
  'user_like',
  'user_gift',
  'user_share',
  'user_follow',
]);

function defaultValueForIntent(intent: string): string {
  if (intent === 'user_like') return '10';
  if (intent === 'user_gift') return '1';
  return '';
}

function resolveScenePresets(events: SceneEventPreset[] | undefined): SceneEventPreset[] {
  return events && events.length > 0 ? events : [...DEFAULT_EVENT_PRESETS];
}

const FAILED_DECISIONS = new Set([
  'unmatched', 'ignored', 'rejected', 'degraded', 'throttled',
]);

function timelineKind(kind: string): string {
  return KIND_LABEL[kind] ?? kind;
}

function readString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function dbToVolume(duckDb: number): number {
  return Math.min(1, Math.max(0, Math.pow(10, duckDb / 20)));
}

function isNotAllowedError(caught: unknown): boolean {
  if (caught instanceof Error && caught.name === 'NotAllowedError') return true;
  return isRecord(caught) && caught['name'] === 'NotAllowedError';
}

function buildPreviewUrl(
  clipId: string,
  bundleVersion?: string | null,
  explicitUrl?: string | null,
): string {
  if (explicitUrl && explicitUrl.trim()) return explicitUrl;
  if (bundleVersion && bundleVersion.trim()) {
    return `/api/preview/${encodeURIComponent(bundleVersion)}/${encodeURIComponent(clipId)}`;
  }
  return `/api/preview/${encodeURIComponent(clipId)}`;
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
  const [eventText, setEventText] = useState('欢迎新朋友来到直播间');
  const [eventKind, setEventKind] = useState('enter');
  const [eventIntent, setEventIntent] = useState('user_enter');
  const [eventValue, setEventValue] = useState('');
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
    cold_scene_trigger_ms?: number;
    cold_scene_min_interval_ms?: number;
  }

  const [coldSceneStrategy, setColdSceneStrategy] = useState('round_robin');
  const [coldSceneConfig, setColdSceneConfig] = useState<ColdSceneConfig>({});
  const [coldSceneConfigBusy, setColdSceneConfigBusy] = useState(false);
  const [audioBlocked, setAudioBlocked] = useState(false);
  const [liveItems, setLiveItems] = useState<LiveInteractionItem[]>([]);
  const [liveState, setLiveState] = useState('未连接');
  const [liveNote, setLiveNote] = useState('');
  const [bCoreState, setBCoreState] = useState('未连接');
  const [sourceFilter, setSourceFilter] = useState('');
  const [kindFilter, setKindFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const sceneConfigured = scenes.find((scene) => scene.key === currentScene)?.configured ?? false;

  const videoRefs = useRef<[HTMLVideoElement | null, HTMLVideoElement | null]>([null, null]);
  const bgmAudioRef = useRef<HTMLAudioElement | null>(null);
  const generalAudioRef = useRef<HTMLAudioElement | null>(null);
  const audioBlockedRef = useRef(false);
  const latestAudioStateRef = useRef<WsStatusAudio | null>(null);
  const currentBgmUrlRef = useRef('');
  const currentBundleVersionRef = useRef('');
  const nonLiveRef = useRef(false);
  const activeSlotRef = useRef(0);
  const switchTokenRef = useRef(0);
  const clipsRef = useRef<PreviewClip[]>([]);
  const currentClipIdRef = useRef('');
  const currentSeqRef = useRef(0);
  const safeRef = useRef(false);
  const sceneConfiguredRef = useRef(true);
  const skuFilterRef = useRef('');
  const allClipsRef = useRef<PreviewClip[]>([]);
  const assetsVersionRef = useRef(assetsVersion);
  const seenLiveIdsRef = useRef<Set<string>>(new Set());
  const auditSyncFailedRef = useRef(false);
  const auditCursorRef = useRef<number | null>(null);
  const auditOutcomesRef = useRef<Map<string, AuditOutcome>>(new Map());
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
    const generalAudioTriggered = decision?.general_audio === true;
    // 保留具体失败状态用于显示，throttled 单独展示；命中通用互动音频时立即标为播放中
    const displayStatus: TimelineStatus = failed
      ? (status === 'throttled' ? 'throttled' : 'unmatched')
      : (clips.length > 0 ? 'queued' : (generalAudioTriggered ? 'playing' : 'pending'));
    setLiveItems((current) => [{
      id: payload.event_id,
      kind: payload.kind,
      user: 'console',
      text: payload.text ?? '',
      at: Date.now(),
      source: '模拟',
      scheduled: failed ? '' : (clips[0] ?? ''),
      note: failed
        ? (decision?.reason ?? '未命中规则')
        : (generalAudioTriggered && clips.length === 0 ? '通用互动音频已触发' : ''),
      status: displayStatus,
    }, ...current].slice(0, 50));
  }, []);

  // 预加载下一个切片到 standby video（不播放，只缓冲）
  const preloadNextClip = useCallback((nextClipId: string) => {
    if (!nextClipId || nextClipId === preloadClipIdRef.current) return;
    const matched = clipsRef.current.find((c) => c.clip_id === nextClipId);
    if (matched?.clip_type === 'music') return;
    const slot = 1 - activeSlotRef.current;
    const video = videoRefs.current[slot];
    if (!video) return;

    preloadClipIdRef.current = nextClipId;
    preloadSeqRef.current += 1;
    const seq = preloadSeqRef.current;

    const previewUrl = buildPreviewUrl(
      nextClipId,
      matched?.bundle_version ?? currentBundleVersionRef.current,
      matched?.url,
    );
    video.muted = true;
    video.preload = 'auto';
    video.src = `${previewUrl}?seq=${seq}`;
    video.load(); // 触发预加载，不播放
  }, []);

  const syncBgmAudio = useCallback((
    url: string,
    cursorMs: number,
    duckDb: number,
    loop: boolean,
  ) => {
    const audioEl = bgmAudioRef.current;
    if (!audioEl || !url) return;

    audioEl.volume = dbToVolume(duckDb);
    audioEl.loop = loop;

    const seekToCursor = () => {
      const targetSec = Math.max(0, cursorMs / 1000);
      if (targetSec <= 0) return;
      if (Number.isFinite(audioEl.duration) && audioEl.duration > 0) {
        audioEl.currentTime = Math.min(targetSec, Math.max(0, audioEl.duration - 0.1));
      } else {
        audioEl.currentTime = targetSec;
      }
    };

    if (currentBgmUrlRef.current !== url) {
      currentBgmUrlRef.current = url;
      audioEl.src = url;
      if (cursorMs > 0) {
        audioEl.addEventListener('loadedmetadata', seekToCursor, { once: true });
      }
      audioEl.load();
    } else if (Math.abs(audioEl.currentTime * 1000 - cursorMs) > 1500) {
      seekToCursor();
    }

    if (audioBlockedRef.current || nonLiveRef.current) return;
    void audioEl.play().catch((caught) => {
      if (isNotAllowedError(caught)) {
        audioBlockedRef.current = true;
        setAudioBlocked(true);
      }
    });
  }, []);

  const unlockAudio = useCallback(() => {
    audioBlockedRef.current = false;
    setAudioBlocked(false);
    const genAudio = generalAudioRef.current;
    if (genAudio && genAudio.paused) {
      const prevMuted = genAudio.muted;
      genAudio.muted = true;
      void genAudio.play().then(() => {
        genAudio.pause();
        genAudio.muted = prevMuted;
      }).catch(() => {
        genAudio.muted = prevMuted;
      });
    }
    // 新增：解锁当前激活的视频槽位
    const activeVideo = videoRefs.current[activeSlotRef.current];
    if (activeVideo && activeVideo.paused) {
      void activeVideo.play().catch(() => {});
    }
    const latest = latestAudioStateRef.current;
    if (!latest || !latest.bgm_clip_id || latest.bgm_ended || nonLiveRef.current) {
      return;
    }
    const url = buildPreviewUrl(latest.bgm_clip_id, latest.bundle_version, latest.url);
    syncBgmAudio(url, latest.audio_cursor_ms, latest.duck_db, false);
  }, [syncBgmAudio]);

  const playClip = useCallback((
    nextClipId: string,
    reason: string,
    options?: { bundleVersion?: string; url?: string; cursorMs?: number },
  ): boolean => {
    // OBS may still be on air after B restarts in SAFE. Mirroring a
    // confirmed stream is read-only; keep blocking local playout in SAFE.
    if (!nextClipId || safeRef.current || nonLiveRef.current) return false;
    const slot = 1 - activeSlotRef.current;
    const video = videoRefs.current[slot];
    if (!video) return false;

    const token = ++switchTokenRef.current;
    currentSeqRef.current += 1;
    let settled = false;
    let fallbackTimer: number | null = null;
    const cursorMs = options?.cursorMs ?? 0;

    const commit = async () => {
      if (settled || token !== switchTokenRef.current) return;
      settled = true;
      if (fallbackTimer !== null) window.clearTimeout(fallbackTimer);
      video.removeEventListener('canplay', commit);
      video.muted = true;
      if (cursorMs > 0) {
        const targetSec = cursorMs / 1000;
        if (Number.isFinite(video.duration) && video.duration > 0) {
          video.currentTime = Math.min(targetSec, Math.max(0, video.duration - 0.1));
        } else {
          video.currentTime = targetSec;
        }
      }
      try {
        await video.play();
      } catch (caught) {
        if (isNotAllowedError(caught)) {
          // 浏览器自动播放策略阻止：需要用户手势解锁
          setError('请点击页面任意位置启用视频播放');
          videoBlockedRef.current = true;
          setAudioBlocked(true);
          return;
        }
        if (token === switchTokenRef.current) {
          setError(`网页预览播放失败：${caught instanceof Error ? caught.message : String(caught)}`);
        }
        return;
      }
      if (token !== switchTokenRef.current) return;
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
        item.scheduled === nextClipId && item.status === 'queued'
          ? { ...item, status: 'playing' as const }
          : item
      )));
      appendLog({ type: reason, clip_id: nextClipId, at: Date.now() });

      // 旧视频在切换瞬间暂停（OBS 已隐藏，前端同步暂停释放资源）
      const old = videoRefs.current[previousSlot];
      if (old && previousSlot !== activeSlotRef.current) old.pause();
    };

    // 如果预加载的就是当前要播放的，直接使用预加载的 video（无需重新 load）
    if (
      cursorMs <= 0 &&
      preloadClipIdRef.current === nextClipId &&
      video.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA
    ) {
      // 预加载已就绪，直接提交
      void commit();
      return true;
    }

    const previewUrl = buildPreviewUrl(
      nextClipId,
      options?.bundleVersion ?? currentBundleVersionRef.current,
      options?.url,
    );
    // 否则正常加载
    video.addEventListener('canplay', commit, { once: true });
    video.muted = true;
    video.preload = 'auto';
    video.src = `${previewUrl}?seq=${currentSeqRef.current}`;
    video.load();
    // 缩短 fallback 到 800ms（预加载机制下大概率不会触发）
    fallbackTimer = window.setTimeout(commit, 800);
    return true;
  }, [appendLog]);

  const handleEnded = useCallback((slot: number) => {
    if (slot !== activeSlotRef.current) return;
    setLiveItems((current) => current.map((item) => (
      item.status === 'playing' ? { ...item, status: 'played' as const } : item
    )));
    // 纯镜像模式：clip 结束不自动续播，等待后端 play 帧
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
      if (bundleVersion) {
        currentBundleVersionRef.current = bundleVersion;
        setCurrentBundleVersion(bundleVersion);
      }

      // 预览 clips：不过滤 bundle_version，显示场景下所有 bundle 的 clips
      const availableClips = sceneConfiguredRef.current
        ? nextIndex.clips.filter((clip) => clip.available)
        : [];
      allClipsRef.current = availableClips;
      const visibleClips = filterBySku(availableClips, skuFilterRef.current);
      setIndex({ ...nextIndex, clips: visibleClips, clip_count: visibleClips.length });
      clipsRef.current = visibleClips;
      setError('');
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : String(caught));
    }
  }, []);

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
      await patch<unknown>(`/api/scene/${encodeURIComponent(currentScene)}/config`, {
        cold_scene_strategy: coldSceneStrategy,
        cold_scene_config: coldSceneConfig,
      });
      await refreshColdSceneConfig();
      appendLog({ type: 'cold_scene_config.updated', message: JSON.stringify({ strategy: coldSceneStrategy, config: coldSceneConfig }), at: Date.now() });
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.message : caught instanceof Error ? caught.message : String(caught));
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
    setEventValue(defaultValueForIntent(intent));
    if (preset) {
      setEventText(preset.text);
      setEventKind(preset.key);
    }
  }, [presets]);

  useEffect(() => {
    const compliance = status?.compliance_state;
    safeRef.current = compliance === 'SAFE';
    if (compliance) {
      nonLiveRef.current = compliance !== 'AI_LIVE';
    }
  }, [status]);

  useEffect(() => {
    let alive = true;
    const bootstrap = async () => {
      try {
        const catalog = await get<SceneCatalog>('/api/scenes');
        if (!alive) return;
        const active = catalog.scenes.find((scene) => scene.key === catalog.current_scene);
        const activePresets = resolveScenePresets(active?.events);
        setScenes(catalog.scenes);
        setCurrentScene(catalog.current_scene);
        setPresets(activePresets);
        sceneConfiguredRef.current = active?.configured ?? false;
        const first = activePresets[0];
        if (first) {
          setEventIntent(first.intent);
          setEventText(first.text);
          setEventKind(first.key);
          setEventValue(defaultValueForIntent(first.intent));
        }
      } catch (caught) {
        if (alive) setError(caught instanceof ApiError ? caught.message : String(caught));
      }
      if (alive) await refresh();
    };
    void bootstrap();
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const disconnect = connectWithRetry(
      `${scheme}://${window.location.host}/ws`,
      (state) => setBCoreState({ connecting: '连接中', connected: '已连接', reconnecting: '重连中' }[state]),
      (event) => {
        const msg = parseWsMessage(event.data);
        if (!msg) return;

        if (msg.kind === 'video_play' || msg.kind === 'play') {
          const { clip_id, bundle_version, url, cursor_ms, reason, event_id } = msg.data;
          if (bundle_version) {
            currentBundleVersionRef.current = bundle_version;
            setCurrentBundleVersion(bundle_version);
          }
          playClip(clip_id, reason ?? 'event.play', {
            bundleVersion: bundle_version,
            url,
            cursorMs: cursor_ms,
          });
          markScheduled(event_id ?? '', clip_id);
          return;
        }

        if (msg.kind === 'audio_play') {
          const { clip_id, bundle_version, url, audio_cursor_ms, duration_ms, duck_db, loop } = msg.data;
          const resolvedUrl = buildPreviewUrl(
            clip_id,
            bundle_version ?? currentBundleVersionRef.current,
            url,
          );
          latestAudioStateRef.current = {
            bgm_clip_id: clip_id,
            bundle_version: bundle_version ?? (currentBundleVersionRef.current || null),
            url: resolvedUrl,
            audio_cursor_ms,
            duration_ms: duration_ms ?? 0,
            duck_db,
            bgm_ended: false,
          };
          if (!nonLiveRef.current) {
            syncBgmAudio(resolvedUrl, audio_cursor_ms, duck_db, loop ?? false);
          }
          return;
        }

        if (msg.kind === 'audio_duck' || msg.kind === 'audio_restore') {
          const { duck_db } = msg.data;
          if (latestAudioStateRef.current) {
            latestAudioStateRef.current = { ...latestAudioStateRef.current, duck_db };
          }
          if (bgmAudioRef.current) {
            bgmAudioRef.current.volume = dbToVolume(duck_db);
          }
          return;
        }

        if (msg.kind === 'general_audio') {
          const { url, duck_db, event_type } = msg.data;
          if (bgmAudioRef.current) {
            bgmAudioRef.current.volume = dbToVolume(duck_db);
          }
          if (latestAudioStateRef.current) {
            latestAudioStateRef.current = { ...latestAudioStateRef.current, duck_db };
          }
          const genAudio = generalAudioRef.current;
          if (genAudio && !nonLiveRef.current && !audioBlockedRef.current) {
            genAudio.src = url;
            genAudio.currentTime = 0;
            void genAudio.play().catch((caught) => {
              if (isNotAllowedError(caught)) {
                audioBlockedRef.current = true;
                setAudioBlocked(true);
              }
            });
          }
          appendLog({ type: 'general_audio', message: event_type, at: Date.now() });
          return;
        }

        if (msg.kind === 'status') {
          const data = msg.data;
          const snapshot: ModeSnapshot = {
            mode: data.mode,
            streaming: data.streaming,
            ...(data.obs_pipe_enabled !== undefined ? { obs_pipe_enabled: data.obs_pipe_enabled } : {}),
            ...(data.compliance_state !== undefined ? { compliance_state: data.compliance_state } : {}),
            ...(data.phase !== undefined ? { phase: data.phase } : {}),
            ...(data.bundle_version !== undefined ? { bundle_version: data.bundle_version } : {}),
            ...(data.current_clip !== undefined ? { current_clip: data.current_clip } : {}),
            ...(data.media_cursor_ms !== undefined ? { media_cursor_ms: data.media_cursor_ms } : {}),
            ...(data.media_state !== undefined ? { media_state: data.media_state } : {}),
            ...(data.rtmp_endpoint_redacted !== undefined ? { rtmp_endpoint_redacted: data.rtmp_endpoint_redacted } : {}),
            ...(data.restart_count !== undefined ? { restart_count: data.restart_count } : {}),
            ...(data.last_error !== undefined ? { last_error: data.last_error } : {}),
          };
          setStream(snapshot);

          if (data.bundle_version) {
            currentBundleVersionRef.current = data.bundle_version;
            setCurrentBundleVersion(data.bundle_version);
          }

          const complianceState = data.compliance_state;
          if (complianceState) {
            setStatus((prev) => prev ? { ...prev, compliance_state: complianceState } : prev);
            const isNonLive = complianceState !== 'AI_LIVE';
            nonLiveRef.current = isNonLive;
            safeRef.current = complianceState === 'SAFE';
            if (isNonLive) {
              for (const video of videoRefs.current) {
                if (video && !video.paused) video.pause();
              }
              if (bgmAudioRef.current && !bgmAudioRef.current.paused) {
                bgmAudioRef.current.pause();
              }
              if (generalAudioRef.current && !generalAudioRef.current.paused) {
                generalAudioRef.current.pause();
              }
              return;
            }
          }

          if (!nonLiveRef.current) {
            if (data.video) {
              const { clip_id, bundle_version, url, cursor_ms } = data.video;
              if (clip_id && clip_id !== currentClipIdRef.current) {
                playClip(clip_id, 'sync', {
                  bundleVersion: bundle_version,
                  url,
                  cursorMs: cursor_ms,
                });
              } else {
                const activeVideo = videoRefs.current[activeSlotRef.current];
                if (activeVideo) {
                  if (Math.abs(activeVideo.currentTime * 1000 - cursor_ms) > 1500) {
                    activeVideo.currentTime = Math.max(0, cursor_ms / 1000);
                  }
                  if (activeVideo.paused) {
                    void activeVideo.play().catch(() => {});
                  }
                }
              }
            } else if (data.streaming === true && data.current_clip && data.current_clip !== currentClipIdRef.current) {
              playClip(data.current_clip, 'sync');
            }

            if (data.audio !== undefined) {
              latestAudioStateRef.current = data.audio;
              const audio = data.audio;
              if (audio && audio.bgm_clip_id && !audio.bgm_ended) {
                const resolvedUrl = buildPreviewUrl(
                  audio.bgm_clip_id,
                  audio.bundle_version,
                  audio.url,
                );
                syncBgmAudio(resolvedUrl, audio.audio_cursor_ms, audio.duck_db, false);
              } else if (bgmAudioRef.current && !bgmAudioRef.current.paused) {
                bgmAudioRef.current.pause();
              }
            }
          }
          return;
        }

        if (msg.kind === 'alert') {
          appendLog({
            type: msg.data.kind ?? 'alert',
            clip_id: msg.data.clip_id,
            state: msg.data.state,
            message: msg.data.error ?? msg.data.message,
            at: Date.now(),
          });
          return;
        }

        const state = msg.data['state'];
        const message = msg.data['message'];
        appendLog({
          type: msg.rawKind,
          clip_id: typeof msg.data['clip_id'] === 'string' ? msg.data['clip_id'] : undefined,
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
  }, [appendLog, playClip, markScheduled, refresh, syncBgmAudio]);

  useEffect(() => {
    void refreshColdSceneConfig();
  }, [refreshColdSceneConfig]);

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
      const cachedOutcome = mirror ? undefined : matchAuditOutcome(id, auditOutcomesRef.current);
      const item: LiveInteractionItem = {
        id,
        kind,
        user: dyhubUser(payload),
        text: dyhubText(payload),
        at: Date.now(),
        source: 'dyhub',
        scheduled: '',
        note: mirror ? '镜像事件 · 不调度' : (cachedOutcome?.note ?? '待调度'),
        status: cachedOutcome?.status ?? 'pending',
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
    let syncing = false;
    const syncAuditResults = async (): Promise<void> => {
      if (syncing) return;
      syncing = true;
      try {
        // 首次同步用 order=desc 直接拉取最新一屏（最近 200 行）并初始化游标，
        // 避免大表从 cursor=0 逐页爬行追不上；命中结果写入有界缓存，保证刷新后
        // 刚重进 liveItems 或审计先于 WS 到达的事件也能及时补标。
        const isInitialTail = auditCursorRef.current === null;
        const path = isInitialTail
          ? `/api/audit?limit=${AUDIT_PAGE_LIMIT}&order=desc`
          : `/api/audit?limit=${AUDIT_PAGE_LIMIT}&cursor=${auditCursorRef.current}`;
        const audit = await get<{ items: AuditResultRow[] }>(path);
        if (!alive) return;
        auditSyncFailedRef.current = false;
        const maxAuditId = recordAuditOutcomes(
          auditOutcomesRef.current,
          audit.items,
          isInitialTail,
        );
        if (maxAuditId !== null) {
          auditCursorRef.current = maxAuditId;
        } else if (isInitialTail) {
          auditCursorRef.current = 0;
        }
        setLiveItems((current) => {
          let changed = false;
          const next = current.map((item): LiveInteractionItem => {
            if (item.source !== 'dyhub' || item.status !== 'pending') return item;
            const outcome = matchAuditOutcome(item.id, auditOutcomesRef.current);
            if (!outcome) return item;
            changed = true;
            return { ...item, status: outcome.status, note: outcome.note };
          });
          return changed ? next : current;
        });
      } catch (caught) {
        if (!alive || auditSyncFailedRef.current) return;
        auditSyncFailedRef.current = true;
        appendLog({
          type: 'audit.result_sync_failed',
          message: caught instanceof ApiError ? caught.message : String(caught),
          at: Date.now(),
        });
      } finally {
        syncing = false;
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
      for (const audio of [bgmAudioRef.current, generalAudioRef.current]) {
        if (!audio) continue;
        audio.pause();
        audio.removeAttribute('src');
        audio.load();
      }
      currentBgmUrlRef.current = '';
      latestAudioStateRef.current = null;
      currentClipIdRef.current = '';
      currentSeqRef.current = 0;
      setClipId('');
      setScenes((prev) => prev.map((scene) => scene.key === result.scene
        ? { ...scene, primary_bundle_version: result.primary_bundle_version,
            bundle_versions: result.bundle_versions,
            configured: result.configured, events: result.events }
        : scene));
      const nextPresets = resolveScenePresets(result.events);
      setCurrentScene(result.scene);
      setPresets(nextPresets);
      const first = nextPresets[0];
      setEventIntent(first?.intent ?? '');
      setEventText(first?.text ?? '');
      setEventKind(first?.key ?? 'chat');
      setEventValue(defaultValueForIntent(first?.intent ?? ''));
      await refresh();
      await refreshColdSceneConfig();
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
      const targetIntent = preset ? preset.intent : eventIntent;
      const targetText = preset ? preset.text : eventText;
      const rawValue = preset ? defaultValueForIntent(preset.intent) : eventValue.trim();
      const parsedValue = rawValue !== '' && /^\d+$/.test(rawValue) ? Number(rawValue) : undefined;
      const resolvedTrigger = triggerPhrase.trim()
        || (preset && !GLOBAL_AUDIO_INTENTS.has(preset.intent) ? preset.text : undefined);
      const payload: EventPayload = {
        source: 'console',
        kind: preset?.key ?? eventKind,
        event_id: `web-evt-${Date.now()}`,
        text: targetText,
        intent: targetIntent || undefined,
        product_id: skuFilter || undefined,
        trigger_phrase: resolvedTrigger,
        ...(parsedValue !== undefined ? { value: parsedValue } : {}),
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
        // 纯镜像：恢复后等待后端 play / status 帧驱动预览，不在本地自播。
        safeRef.current = false;
        preloadClipIdRef.current = '';
        preloadSeqRef.current = 0;
        currentClipIdRef.current = '';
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
          {audioBlocked && (
            <button className="btn primary" type="button" onClick={unlockAudio}>
              点击开启声音
            </button>
          )}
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
          <div className="field">
            <label htmlFor="cold-scene-trigger-ms">冷场触发阈值 (ms)</label>
            <input
              id="cold-scene-trigger-ms"
              type="number"
              min={0}
              step={1000}
              value={coldSceneConfig.cold_scene_trigger_ms ?? ''}
              placeholder="默认 60000"
              disabled={coldSceneConfigBusy}
              onChange={(e) => {
                const raw = e.target.value;
                setColdSceneConfig((prev) => {
                  if (raw === '') {
                    const { cold_scene_trigger_ms: _, ...rest } = prev;
                    return rest;
                  }
                  const num = Number(raw);
                  return Number.isFinite(num) ? { ...prev, cold_scene_trigger_ms: num } : prev;
                });
              }}
            />
          </div>
          <div className="field">
            <label htmlFor="cold-scene-min-interval-ms">冷场最小切换间隔 (ms)</label>
            <input
              id="cold-scene-min-interval-ms"
              type="number"
              min={0}
              step={1000}
              value={coldSceneConfig.cold_scene_min_interval_ms ?? ''}
              placeholder="默认 10000"
              disabled={coldSceneConfigBusy}
              onChange={(e) => {
                const raw = e.target.value;
                setColdSceneConfig((prev) => {
                  if (raw === '') {
                    const { cold_scene_min_interval_ms: _, ...rest } = prev;
                    return rest;
                  }
                  const num = Number(raw);
                  return Number.isFinite(num) ? { ...prev, cold_scene_min_interval_ms: num } : prev;
                });
              }}
            />
          </div>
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
              preloadNextClip(value);
            }}>
              {(index?.clips ?? [])
                .filter((clip) => clip.clip_type !== 'music')
                .map((clip) => (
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
            <audio ref={bgmAudioRef} preload="auto" style={{ display: 'none' }} />
            <audio ref={generalAudioRef} preload="auto" style={{ display: 'none' }} />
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
            {!sceneConfigured ? <p className="hint">当前场景未配置资源包，无法开始推流。</p> : null}
            <div className="actions">
              <button
                className="btn primary"
                type="button"
                disabled={busy || !sceneConfigured || (stream?.obs_pipe_enabled ?? stream?.streaming) === true}
                onClick={() => void startStream()}
              >
                开始推流
              </button>
              <button
                className="btn danger"
                type="button"
                disabled={busy || (stream?.obs_pipe_enabled ?? stream?.streaming) !== true}
                onClick={() => void stopStream()}
              >
                停止推流
              </button>
            </div>
            <p className="hint">双静音视频槽（媒体A/媒体B）+ 独立音频源（BGM音频/互动音频）同步切到 AI_LIVE 场景并由 OBS 推流；RTMP 地址在 OBS 设置中配置。</p>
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
                  <option key={`${preset.key}-${preset.intent}-${index}`} value={preset.intent}>
                    {preset.intent ? `${preset.label} · ${preset.intent}` : `无意图（关键词匹配）· ${preset.key}`}
                  </option>
                ))}
                {!presets.some((preset) => preset.intent === '') ? (
                  <option value="">无意图（关键词匹配）· chat</option>
                ) : null}
              </select>
            </div>
            <div className="field">
              <label htmlFor="event-value">数量（value，可选）</label>
              <input
                id="event-value"
                type="number"
                min={0}
                step={1}
                value={eventValue}
                placeholder={eventIntent === 'user_like' ? '10（达到累计点赞阈值）' : eventIntent === 'user_gift' ? '1（礼物数量/钻石值）' : '可选，非负整数'}
                onChange={(e) => setEventValue(e.target.value)}
              />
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