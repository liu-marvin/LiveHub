import type { PreviewClip } from '../types';

export interface PlaybackFrame {
  kind: string;
  data: Record<string, unknown>;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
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

export function outPose(clip: PreviewClip): string {
  return (clip.out_pose ?? clip.semantic?.out_pose ?? '').trim();
}