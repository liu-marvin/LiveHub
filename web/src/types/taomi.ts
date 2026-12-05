/** taomi-dance-director API 契约 TypeScript 接口。

对应 taomi-dance-director 服务的 /choreograph 端点与 /jobs/{job_id} 轮询端点。
与 Python `src/content_factory/taomi_schema.py` 保持同步。
*/

export type DanceStyle =
  | "freestyle"
  | "hiphop"
  | "kpop"
  | "jazz"
  | "ballet"
  | "contemporary"
  | "locking"
  | "popping"
  | "house"
  | "waacking";

export type CameraAngle =
  | "close_up"
  | "medium"
  | "wide"
  | "low_angle"
  | "high_angle"
  | "tracking"
  | "static"
  | "drone";

export type MusicSection =
  | "intro"
  | "verse"
  | "chorus"
  | "bridge"
  | "outro"
  | "drop"
  | "breakdown";

export type JobStatus = "pending" | "running" | "completed" | "failed";

export interface ChoreographyMove {
  beat: number;
  move: string;
  camera: CameraAngle;
  duration: number;
  intensity: number;
}

export interface VideoPromptSegment {
  prompt: string;
  negative_prompt?: string;
  start_time: number;
  end_time: number;
  camera_hint?: string;
  lighting_hint?: string;
}

export interface MusicStructureSection {
  section: MusicSection;
  start: number;
  end: number;
}

export interface ChoreographMetadata {
  bpm: number;
  structure: MusicStructureSection[];
  difficulty: "easy" | "medium" | "hard" | "expert";
  key_frames: number[];
}

export interface ChoreographRequest {
  music_url: string;
  character_image: string;
  background_image?: string;
  style: DanceStyle;
  duration_s: number;
  callback_url?: string;
  options?: {
    camera_style?: "dynamic" | "static" | "cinematic";
    intensity_curve?: "steady" | "build_up" | "climax_middle" | "wave";
    key_frame_count?: number;
  };
}

export interface ChoreographResponse {
  job_id: string;
  status: JobStatus;
  progress: number;
  choreography: ChoreographyMove[];
  video_prompts: VideoPromptSegment[];
  metadata?: ChoreographMetadata;
  error?: string;
}

export interface JobStatusResponse {
  job_id: string;
  status: JobStatus;
  progress: number;
  result?: ChoreographResponse;
  error?: string;
  created_at: string;
  updated_at: string;
}

/** SSE 进度事件类型（前端消费） */
export type GenerationEventType = "progress" | "script_done" | "done" | "error";

export interface ProgressEvent {
  type: "progress";
  current: number;
  total: number;
  scene: string;
  stage: "generating" | "calling_model" | "parsing" | "choreography_done";
  message?: string;
}

export interface ScriptDoneEvent {
  type: "script_done";
  index: number;
  clip_id: string;
  scene: string;
}

export interface DoneEvent {
  type: "done";
  batch_id: string;
  job_ids: string[];
}

export interface ErrorEvent {
  type: "error";
  message: string;
}

export type GenerationEvent =
  | ProgressEvent
  | ScriptDoneEvent
  | DoneEvent
  | ErrorEvent;

/** 解析 SSE data 行的工具函数 */
export function parseGenerationEvent(line: string): GenerationEvent | null {
  if (!line.startsWith("data: ")) return null;
  try {
    return JSON.parse(line.slice(6)) as GenerationEvent;
  } catch {
    return null;
  }
}