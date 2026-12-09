export type Mode = 'unconfigured' | 'live';
export type View = 'A' | 'B' | 'audit' | 'alerts' | 'metrics' | 'dyhub' | 'material';

export interface Envelope<T> {
  code: number;
  message: string;
  data: T;
  trace_id: string;
  ts: string;
}

/** ===== SSE 进度事件类型（TypeScript + Python 共享）===== */
export type SSEEventType = 'progress' | 'script_done' | 'done' | 'error';

export interface SSEProgressEvent {
  type: 'progress';
  current: number;
  total: number;
  scene: string;
  stage: string;
  message?: string;
}

export interface SSEScriptDoneEvent {
  type: 'script_done';
  index: number;
  clip_id: string;
  scene: string;
}

export interface SSEDoneEvent {
  type: 'done';
  batch_id: string;
  job_ids: string[];
}

export interface SSEErrorEvent {
  type: 'error';
  message: string;
}

export type SSEEvent =
  | SSEProgressEvent
  | SSEScriptDoneEvent
  | SSEDoneEvent
  | SSEErrorEvent;

export interface StatusA {
  env: string;
  provider_mode: string;
  profile: string;
  stage_distribution: Record<string, number>;
  active_bundle: string | null;
  batches: number;
  generation_mode: string;
  generation_available: boolean;
  scheduler_running: boolean;
  product_catalog?: ProductInfo[];
}

export interface ProductInfo {
  id: string;
  name: string;
}

export interface BundleStateInfo {
  bundle_version: string | null;
  bundle_group: string | null;
  bundle_group_code: string | null;
  phase: string; // 'idle' | 'entering' | 'main' | 'exiting' | 'transitioning'
  current_clip_id: string | null;
  music_clip_id: string | null;
  has_main_general: boolean;
  is_interruptible: boolean;
  // 冷场相关状态
  cold_scene_strategy: string; // 'round_robin' | 'weighted' | 'fixed_sequence' | 'disabled'
  cold_scene_triggered: boolean;
  cold_scene_trigger_ms: number;
  music_remaining_ms: number;
  music_duration_ms: number;
}

export interface StatusB {
  env: string;
  provider_mode: string;
  compliance_state: string;
  active_bundle: string | null;
  bundle_state: BundleStateInfo;
  broadcast_events: number;
  play_events: number;
  audit_events: number;
  latency_ms: number;
  latency_samples: number;
  latency_note: string;
}

export interface ModeSnapshot {
  mode: Mode;
  streaming: boolean | null;
  obs_pipe_enabled?: boolean;
  compliance_state?: string;
  phase?: string;
  bundle_version?: string | null;
  current_clip?: string;
  media_cursor_ms?: number | null;
  media_state?: string | null;
  last_error?: string;
  rtmp_endpoint_redacted?: string | null;
  restart_count?: number;
}

export interface SceneParamsPayload {
  person_image?: string;
  product_image?: string;
  host_intro?: string;
  sku_csv?: string;
  sku_id?: string;
  product_price?: string;
  promo_price?: string;
  product_intro?: string;
  music?: string;
  chat_topic?: string;
  chat_tone?: string;
  course_topic?: string;
  key_points?: string;
  depth?: string;
  store_image?: string;
  store_name?: string;
  address?: string;
  package?: string;
  room_count?: number;
  suffix?: string;
  product_id?: string;
  clip_category?: string;
  action?: string;
  trigger_phrases?: string[];
  has_variable_info?: boolean;
  interruptible?: boolean;
  in_pose?: string;
  out_pose?: string;
  }

export interface GeneratePayload {
  theme: string;
  person_image?: string;
  product_image?: string;
  scenes: string[];
  count: number;
  scene_params?: SceneParamsPayload;
  request_id?: string;
  render_provider?: 'local' | 'vidu' | 'kling' | 'heygen' | 'openmotion' | 'dance';
}

export interface BatchPayload {
  batch_id?: string;
  trigger_source: 'manual' | 'scheduler';
  count: number;
}

export interface EventPayload {
  source: string;
  kind: string;
  event_id: string;
  user?: string;
  text?: string;
  intent?: string;
  room_id?: string;
  product_id?: string;
  trigger_phrase?: string;
  value?: number;
}

export interface AuditRow {
  audit_id: number;
  event_type: string;
  action: string;
  actor: string;
  actor_role: string;
  actor_source: string;
  result: string;
  reason: string;
  env: string;
  occurred_at: string;
}

export interface AlertRow {
  alert_id: number;
  event_type: string;
  severity: string;
  channel: string;
  delivered: number;
  detail_json: string;
  created_at: string;
}

export interface PreviewClip {
  clip_id: string;
  bundle_version?: string;
  clip_type?: string;
  clip_phase?: string;
  duration_ms?: number;
  mime_type?: string;
  url?: string;
  semantic?: {
    intent?: string;
    role?: string;
    topic?: string;
    clip_category?: string;
    action?: string;
    trigger_phrases?: string[];
    has_variable_info?: boolean;
    interruptible?: boolean;
    in_pose?: string;
    out_pose?: string;
  };
  media?: string;
  response_key?: string;
  available: boolean;
  product_id?: string;
  clip_category?: string;
  action?: string;
  trigger_phrases?: string[];
  has_variable_info?: boolean;
  interruptible?: boolean;
  in_pose?: string;
  out_pose?: string;
}

export interface PreviewIndex {
  bundle_version: string;
  carrier: string;
  clip_count: number;
  clips: PreviewClip[];
}

export interface PlayLogEntry {
  type: string;
  clip_id?: string;
  state?: string;
  message?: string;
  at: number;
}

export interface SceneEventPreset {
  key: string;
  label: string;
  text: string;
  intent: string;
}

export interface BundleGroupInfo {
  name: string;
  bundle_version: string;
}

export interface SceneInfo {
  key: string;
  label: string;
  primary_bundle_version: string | null;   // 主 bundle 版本（第一个 bundle_group 的版本）
  bundle_versions?: string[];              // 所有版本的扁平列表
  bundle_groups?: BundleGroupInfo[];       // 分组详情
  event_library: string | null;
  configured: boolean;
  events: SceneEventPreset[];
  cold_scene_strategy?: string;            // round_robin | weighted | fixed_sequence | disabled
  cold_scene_config?: Record<string, unknown>;
}

export interface SceneCatalog {
  default_scene: string;
  current_scene: string;
  scenes: SceneInfo[];
}

export interface SceneSwitchResult {
  scene: string;
  label: string;
  primary_bundle_version: string | null;
  bundle_versions?: string[];
  bundle_groups?: BundleGroupInfo[];
  configured: boolean;
  events: SceneEventPreset[];
}

export interface ClipMetrics {
  hit_count: number;
  unmatched_count: number;
  play_count: number;
  limit: number;
  top_clips: Array<{ clip_id: string; count: number }>;
  top_unmatched_phrases: Array<{ trigger_phrase: string; count: number }>;
  source: string;
}

/** ===== 素材导入相关类型 ===== */
export type SceneKey = 'ecommerce' | 'talent' | 'chitchat' | 'knowledge' | 'local' | 'matrix' | 'general';

export interface MaterialFile {
  id: string;
  name: string;
  type: 'video' | 'audio' | 'image' | 'document';
  size: number;
  file: File;
  metadata: MaterialMetadata;
  error?: string;
  previewUrl?: string;
  typeLabel?: string;
}

export interface MaterialMetadata {
  clipCategory?: string;
  action?: string;
  triggerPhrases?: string | string[];
  hasVariableInfo?: boolean;
  interruptible?: boolean;
  inPose?: string;
  outPose?: string;
  [key: string]: unknown;
}

/** Bundle 分组配置 */
export interface BundleGroup {
  id: string;
  name: string;
  code: string;       // 英文 code，用于版本号命名
  description: string;
  fileIds: string[];  // 属于该分组的文件 ID
  color: string;      // UI 区分颜色
}

// Re-export from materialImportConfig for consistency
export type { SceneImportConfig, MetadataFieldDef, FileTypeGroup } from './pages/materialImportConfig';

export interface MaterialImportRequest {
  scene: string;
  materials: Array<{
    fileName: string;
    fileType: string;
    fileSize: number;
    fileData: string;
    metadata: MaterialMetadata;
    bundleGroup?: string;
    bundleGroupCode?: string;
    bundleGroupName?: string;
  }>;
  requestId: string;
}

export interface MaterialImportResponse {
  accepted: boolean;
  importedBundleCount: number;
  bundles?: Array<{ bundleVersion: string; bundleGroup?: string; bundleGroupCode?: string; clips: Array<{ clipId: string; clipCategory?: string; action?: string; fileName: string }> }>;
  errors?: Array<{ fileName: string; error: string }>;
}

/** ===== WebSocket 双轨纯镜像协议类型 ===== */
export interface WsStatusVideo {
  bundle_version: string;
  clip_id: string;
  clip_type?: string;
  url?: string;
  cursor_ms: number;
  duration_ms: number;
  paused?: boolean;
}

export interface WsStatusAudio {
  bgm_clip_id: string | null;
  bundle_version: string | null;
  url: string | null;
  audio_cursor_ms: number;
  duration_ms: number;
  duck_db: number;
  bgm_ended: boolean;
  general_audio_event?: string | null;
  general_audio_url?: string | null;
}

export interface WsStatusData {
  ready?: boolean;
  streaming: boolean | null;
  obs_pipe_enabled?: boolean;
  mode: Mode;
  scene?: string;
  bundle_version?: string | null;
  phase?: string;
  compliance_state?: string;
  current_clip?: string;
  media_cursor_ms?: number | null;
  media_state?: string | null;
  bgm_clip_id?: string | null;
  audio_cursor_ms?: number | null;
  video?: WsStatusVideo | null;
  audio?: WsStatusAudio | null;
  rtmp_endpoint_redacted?: string | null;
  started_at_ms?: number | null;
  restart_count?: number;
  last_error?: string;
  seq?: number;
}

export interface WsVideoPlayData {
  bundle_version?: string;
  clip_id: string;
  clip_type?: string;
  url?: string;
  cursor_ms: number;
  duration_ms?: number;
  muted?: boolean;
  reason?: string;
  event_id?: string;
  seq?: number;
}

export interface WsAudioPlayData {
  bundle_version?: string;
  clip_id: string;
  url?: string;
  audio_cursor_ms: number;
  duration_ms?: number;
  loop?: boolean;
  fade_in?: boolean;
  duck_db: number;
  reason?: string;
  event_id?: string;
  seq?: number;
}

export interface WsAudioDuckData {
  target?: string;
  duck_db: number;
  fade_ms?: number;
  seq?: number;
}

export interface WsGeneralAudioData {
  event_type: string;
  url: string;
  duration_ms?: number;
  duck_db: number;
  event_id?: string;
  seq?: number;
}

export interface WsAlertData {
  kind?: string;
  request_id?: string;
  error?: string;
  message?: string;
  state?: string;
  latency_ms?: number;
  action_type?: string;
  clip_id?: string;
}

export type WsMessage =
  | { kind: 'status'; data: WsStatusData; ts?: number }
  | { kind: 'video_play'; data: WsVideoPlayData; ts?: number }
  | { kind: 'play'; data: WsVideoPlayData; ts?: number }
  | { kind: 'audio_play'; data: WsAudioPlayData; ts?: number }
  | { kind: 'audio_duck'; data: WsAudioDuckData; ts?: number }
  | { kind: 'audio_restore'; data: WsAudioDuckData; ts?: number }
  | { kind: 'general_audio'; data: WsGeneralAudioData; ts?: number }
  | { kind: 'alert'; data: WsAlertData; ts?: number }
  | { kind: 'other'; rawKind: string; data: Record<string, unknown>; ts?: number };
