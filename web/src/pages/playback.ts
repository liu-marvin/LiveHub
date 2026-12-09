import type {
  PreviewClip,
  WsAlertData,
  WsAudioDuckData,
  WsAudioPlayData,
  WsGeneralAudioData,
  WsMessage,
  WsStatusAudio,
  WsStatusData,
  WsStatusVideo,
  WsVideoPlayData,
} from '../types';

export interface PlaybackFrame {
  kind: string;
  data: Record<string, unknown>;
  ts?: number;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function readOptionalString(record: Record<string, unknown>, key: string): string | undefined {
  const val = record[key];
  return typeof val === 'string' ? val : undefined;
}

function readOptionalNumber(record: Record<string, unknown>, key: string): number | undefined {
  const val = record[key];
  return typeof val === 'number' && Number.isFinite(val) ? val : undefined;
}

function readOptionalBoolean(record: Record<string, unknown>, key: string): boolean | undefined {
  const val = record[key];
  return typeof val === 'boolean' ? val : undefined;
}

function readNullableString(record: Record<string, unknown>, key: string): string | null | undefined {
  const val = record[key];
  if (val === null) return null;
  return typeof val === 'string' ? val : undefined;
}

function readNullableNumber(record: Record<string, unknown>, key: string): number | null | undefined {
  const val = record[key];
  if (val === null) return null;
  return typeof val === 'number' && Number.isFinite(val) ? val : undefined;
}

export function isWsStatusVideo(value: unknown): value is WsStatusVideo {
  if (!isRecord(value)) return false;
  return (
    typeof value['bundle_version'] === 'string' &&
    typeof value['clip_id'] === 'string' &&
    typeof value['cursor_ms'] === 'number' &&
    typeof value['duration_ms'] === 'number'
  );
}

export function isWsStatusAudio(value: unknown): value is WsStatusAudio {
  if (!isRecord(value)) return false;
  const bgmClipId = value['bgm_clip_id'];
  const bundleVersion = value['bundle_version'];
  const url = value['url'];
  return (
    (bgmClipId === null || typeof bgmClipId === 'string') &&
    (bundleVersion === null || typeof bundleVersion === 'string') &&
    (url === null || typeof url === 'string') &&
    typeof value['audio_cursor_ms'] === 'number' &&
    typeof value['duration_ms'] === 'number' &&
    typeof value['duck_db'] === 'number' &&
    typeof value['bgm_ended'] === 'boolean'
  );
}

function parseStatusVideo(value: unknown): WsStatusVideo | null | undefined {
  if (value === null) return null;
  if (!isWsStatusVideo(value)) return undefined;
  return value;
}

function parseStatusAudio(value: unknown): WsStatusAudio | null | undefined {
  if (value === null) return null;
  if (!isWsStatusAudio(value)) return undefined;
  return value;
}

export function parseStatusData(data: Record<string, unknown>): WsStatusData {
  const streamingVal = data['streaming'];
  const streaming: boolean | null = typeof streamingVal === 'boolean' ? streamingVal : null;
  const modeVal = data['mode'];
  const mode = modeVal === 'live' ? 'live' : 'unconfigured';

  return {
    ready: readOptionalBoolean(data, 'ready'),
    streaming,
    obs_pipe_enabled: readOptionalBoolean(data, 'obs_pipe_enabled'),
    mode,
    scene: readOptionalString(data, 'scene'),
    bundle_version: readNullableString(data, 'bundle_version'),
    phase: readOptionalString(data, 'phase'),
    compliance_state: readOptionalString(data, 'compliance_state'),
    current_clip: readOptionalString(data, 'current_clip'),
    media_cursor_ms: readNullableNumber(data, 'media_cursor_ms'),
    media_state: readNullableString(data, 'media_state'),
    bgm_clip_id: readNullableString(data, 'bgm_clip_id'),
    audio_cursor_ms: readNullableNumber(data, 'audio_cursor_ms'),
    video: parseStatusVideo(data['video']),
    audio: parseStatusAudio(data['audio']),
    rtmp_endpoint_redacted: readNullableString(data, 'rtmp_endpoint_redacted'),
    started_at_ms: readNullableNumber(data, 'started_at_ms'),
    restart_count: readOptionalNumber(data, 'restart_count'),
    last_error: readOptionalString(data, 'last_error'),
    seq: readOptionalNumber(data, 'seq'),
  };
}

export function parseVideoPlayData(data: Record<string, unknown>): WsVideoPlayData | null {
  const clipId = readOptionalString(data, 'clip_id');
  if (!clipId) return null;
  return {
    bundle_version: readOptionalString(data, 'bundle_version'),
    clip_id: clipId,
    clip_type: readOptionalString(data, 'clip_type'),
    url: readOptionalString(data, 'url'),
    cursor_ms: readOptionalNumber(data, 'cursor_ms') ?? 0,
    duration_ms: readOptionalNumber(data, 'duration_ms'),
    muted: readOptionalBoolean(data, 'muted'),
    reason: readOptionalString(data, 'reason'),
    event_id: readOptionalString(data, 'event_id'),
    seq: readOptionalNumber(data, 'seq'),
  };
}

export function parseAudioPlayData(data: Record<string, unknown>): WsAudioPlayData | null {
  const clipId = readOptionalString(data, 'clip_id');
  if (!clipId) return null;
  return {
    bundle_version: readOptionalString(data, 'bundle_version'),
    clip_id: clipId,
    url: readOptionalString(data, 'url'),
    audio_cursor_ms: readOptionalNumber(data, 'audio_cursor_ms') ?? 0,
    duration_ms: readOptionalNumber(data, 'duration_ms'),
    loop: readOptionalBoolean(data, 'loop'),
    fade_in: readOptionalBoolean(data, 'fade_in'),
    duck_db: readOptionalNumber(data, 'duck_db') ?? 0,
    reason: readOptionalString(data, 'reason'),
    event_id: readOptionalString(data, 'event_id'),
    seq: readOptionalNumber(data, 'seq'),
  };
}

export function parseAudioDuckData(data: Record<string, unknown>): WsAudioDuckData | null {
  const duckDb = readOptionalNumber(data, 'duck_db');
  if (duckDb === undefined) return null;
  return {
    target: readOptionalString(data, 'target'),
    duck_db: duckDb,
    fade_ms: readOptionalNumber(data, 'fade_ms'),
    seq: readOptionalNumber(data, 'seq'),
  };
}

export function parseGeneralAudioData(data: Record<string, unknown>): WsGeneralAudioData | null {
  const eventType = readOptionalString(data, 'event_type');
  const url = readOptionalString(data, 'url');
  if (!eventType || !url) return null;
  return {
    event_type: eventType,
    url,
    duration_ms: readOptionalNumber(data, 'duration_ms'),
    duck_db: readOptionalNumber(data, 'duck_db') ?? -12,
    event_id: readOptionalString(data, 'event_id'),
    seq: readOptionalNumber(data, 'seq'),
  };
}

export function parseAlertData(data: Record<string, unknown>): WsAlertData {
  return {
    kind: readOptionalString(data, 'kind'),
    request_id: readOptionalString(data, 'request_id'),
    error: readOptionalString(data, 'error'),
    message: readOptionalString(data, 'message'),
    state: readOptionalString(data, 'state'),
    latency_ms: readOptionalNumber(data, 'latency_ms'),
    action_type: readOptionalString(data, 'action_type'),
    clip_id: readOptionalString(data, 'clip_id'),
  };
}

export function parsePlaybackFrame(raw: string): PlaybackFrame | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed)) return null;
    const kind = parsed['kind'];
    const data = parsed['data'];
    const ts = parsed['ts'];
    if (typeof kind !== 'string' || !isRecord(data)) return null;
    return {
      kind,
      data,
      ...(typeof ts === 'number' ? { ts } : {}),
    };
  } catch {
    return null;
  }
}

export function parseWsMessage(raw: string): WsMessage | null {
  const frame = parsePlaybackFrame(raw);
  if (!frame) return null;
  const { kind, data, ts } = frame;

  switch (kind) {
    case 'status':
      return { kind: 'status', data: parseStatusData(data), ts };
    case 'video_play': {
      const parsed = parseVideoPlayData(data);
      return parsed ? { kind: 'video_play', data: parsed, ts } : null;
    }
    case 'play': {
      const parsed = parseVideoPlayData(data);
      return parsed ? { kind: 'play', data: parsed, ts } : null;
    }
    case 'audio_play': {
      const parsed = parseAudioPlayData(data);
      return parsed ? { kind: 'audio_play', data: parsed, ts } : null;
    }
    case 'audio_duck': {
      const parsed = parseAudioDuckData(data);
      return parsed ? { kind: 'audio_duck', data: parsed, ts } : null;
    }
    case 'audio_restore': {
      const parsed = parseAudioDuckData(data);
      return parsed ? { kind: 'audio_restore', data: parsed, ts } : null;
    }
    case 'general_audio': {
      const parsed = parseGeneralAudioData(data);
      return parsed ? { kind: 'general_audio', data: parsed, ts } : null;
    }
    case 'alert':
      return { kind: 'alert', data: parseAlertData(data), ts };
    default:
      return { kind: 'other', rawKind: kind, data, ts };
  }
}

export function outPose(clip: PreviewClip): string {
  return (clip.out_pose ?? clip.semantic?.out_pose ?? '').trim();
}
