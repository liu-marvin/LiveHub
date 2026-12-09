import type { Envelope, MaterialImportResponse, MaterialImportRequest, SceneImportConfig } from '../types';

export class ApiError extends Error {
  constructor(
    message: string,
    readonly code: number,
    readonly traceId: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

export async function getMaterialScenes(): Promise<{ scenes: SceneImportConfig[] }> {
  return api('/api/material/scenes');
}

export async function importMaterial(request: MaterialImportRequest): Promise<MaterialImportResponse> {
  return api('/api/material/import', { method: 'POST', body: JSON.stringify(request) });
}

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error(`读取文件失败: ${file.name}`));
    reader.readAsDataURL(file);
  });
}

export function generateRequestId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isEnvelope(value: unknown): value is Envelope<unknown> {
  if (!isRecord(value)) return false;
  return (
    typeof value['code'] === 'number' &&
    typeof value['message'] === 'string' &&
    typeof value['trace_id'] === 'string' &&
    typeof value['ts'] === 'string' &&
    'data' in value
  );
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  });
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw new ApiError(`HTTP ${response.status}: invalid JSON`, response.status, '');
  }
  // 错误双判定：HTTP 2xx 且 code==0 才算成功。
  if (!response.ok || !isEnvelope(payload)) {
    const code = isEnvelope(payload) ? payload.code : response.status;
    const message = isEnvelope(payload) ? payload.message : `HTTP ${response.status}`;
    const trace = isEnvelope(payload) ? payload.trace_id : '';
    throw new ApiError(message, code, trace);
  }
  if (payload.code !== 0) {
    throw new ApiError(payload.message, payload.code, payload.trace_id);
  }
  return payload.data as T;
}

export function post<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, { method: 'POST', body: JSON.stringify(body) });
}

export function patch<T>(path: string, body?: unknown): Promise<T> {
  return api<T>(path, {
    method: 'PATCH',
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
}

export function get<T>(path: string): Promise<T> {
  return api<T>(path, { method: 'GET' });
}
