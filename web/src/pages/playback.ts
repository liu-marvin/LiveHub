import type { PreviewClip } from '../types';

const TRANSITION_HINTS = [
  'transition', 'interstitial', 'filler', 'idle', 'smalltalk', 'interaction',
  'reaction', '过场', '过渡', '互动', '冷场',
];
const COLD_FIELD_HINTS = [
  'idle', 'cold', 'filler', 'smalltalk', 'topic', '待机', '冷场', '互动', '抛话',
];

export interface PlaybackFrame {
  kind: string;
  data: Record<string, unknown>;
}

export interface PendingPlay {
  clipId: string;
  reason: string;
  eventId?: string;
}

export function enqueuePending(
  queue: readonly PendingPlay[],
  item: PendingPlay,
  max = 12,
): { queue: PendingPlay[]; dropped: PendingPlay | null } {
  const next = [...queue, item];
  const dropped = next.length > max ? next.shift() ?? null : null;
  return { queue: next, dropped };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function parsePlaybackFrame(raw: string): PlaybackFrame | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed)) return null;
    const kind = parsed['kind'];
    const data = parsed['data'];
    if (typeof kind !== 'string' || !isRecord(data)) return null;
    return { kind, data };
  } catch {
    return null;
  }
}

function clipText(clip: PreviewClip): string {
  const semantic = clip.semantic ?? {};
  return [
    clip.clip_id,
    clip.response_key ?? '',
    semantic.intent ?? '',
    semantic.role ?? '',
    semantic.topic ?? '',
    clip.product_id ?? '',
    clip.clip_category ?? semantic.clip_category ?? '',
    clip.action ?? semantic.action ?? '',
    ...(clip.trigger_phrases ?? semantic.trigger_phrases ?? []),
    clip.in_pose ?? semantic.in_pose ?? '',
    clip.out_pose ?? semantic.out_pose ?? '',
    clip.interruptible ? 'interruptible' : '',
  ].join(' ').toLowerCase();
}

function inPose(clip: PreviewClip): string {
  return (clip.in_pose ?? clip.semantic?.in_pose ?? '').trim();
}

export function outPose(clip: PreviewClip): string {
  return (clip.out_pose ?? clip.semantic?.out_pose ?? '').trim();
}

function matchesHints(clip: PreviewClip, hints: readonly string[]): boolean {
  const text = clipText(clip);
  return hints.some((hint) => text.includes(hint));
}

function available(clips: readonly PreviewClip[]): PreviewClip[] {
  return clips.filter((clip) => clip.available && clip.clip_id.length > 0);
}

function pickFrom(
  clips: readonly PreviewClip[],
  currentClipId: string,
  hints: readonly string[],
  random: () => number,
  currentPose = '',
): string | null {
  const candidates = available(clips).filter((clip) => clip.clip_id !== currentClipId);
  if (candidates.length === 0) {
    return available(clips).find((clip) => clip.clip_id === currentClipId)?.clip_id ?? null;
  }
  const preferred = candidates.filter((clip) => matchesHints(clip, hints));
  const poseMatched = currentPose
    ? candidates.filter((clip) => inPose(clip) === currentPose)
    : [];
  const pool = poseMatched.length > 0
    ? poseMatched
    : preferred.length > 0 ? preferred : candidates;
  const index = Math.min(pool.length - 1, Math.max(0, Math.floor(random() * pool.length)));
  return pool[index]?.clip_id ?? null;
}

export function pickTransitionClip(
  clips: readonly PreviewClip[],
  currentClipId: string,
  random: () => number = Math.random,
  currentPose = '',
): string | null {
  return pickFrom(clips, currentClipId, TRANSITION_HINTS, random, currentPose);
}

export function pickColdFieldClip(
  clips: readonly PreviewClip[],
  currentClipId: string,
  random: () => number = Math.random,
): string | null {
  return pickFrom(clips, currentClipId, COLD_FIELD_HINTS, random);
}

export function shouldTriggerColdField(
  lastDispatchAtMs: number,
  nowMs: number,
  timeoutMs = 45_000,
): boolean {
  return nowMs >= lastDispatchAtMs && nowMs - lastDispatchAtMs >= timeoutMs;
}
