"""taomi-dance-director API 契约 Pydantic 模型。

对应 taomi-dance-director 服务的 /choreograph 端点与 /jobs/{job_id} 轮询端点。
"""
from __future__ import annotations

from pydantic import BaseModel, Field, HttpUrl
from typing import Literal, Optional
from typing_extensions import Annotated


class ChoreographyMove(BaseModel):
    """单个编舞动作。"""
    beat: float = Field(ge=0, description="相对音乐开始的秒数")
    move: str = Field(description="动作描述（中文或英文）")
    camera: Literal[
        "close_up", "medium", "wide", "low_angle",
        "high_angle", "tracking", "static", "drone"
    ]
    duration: float = Field(gt=0, description="动作持续秒数")
    intensity: float = Field(ge=0, le=1, description="动作强度/幅度")


class VideoPromptSegment(BaseModel):
    """视频生成提示词分段。"""
    prompt: str = Field(description="视频生成正向提示词")
    negative_prompt: Optional[str] = Field(default=None, description="反向提示词")
    start_time: float = Field(ge=0)
    end_time: float = Field(ge=0)
    camera_hint: Optional[str] = None
    lighting_hint: Optional[str] = None


class MusicStructureSection(BaseModel):
    """音乐结构段落。"""
    section: Literal[
        "intro", "verse", "chorus", "bridge", "outro", "drop", "breakdown"
    ]
    start: float = Field(ge=0)
    end: float = Field(ge=0)


class ChoreographMetadata(BaseModel):
    """编舞元数据。"""
    bpm: float = Field(ge=40, le=200)
    structure: list[MusicStructureSection]
    difficulty: Literal["easy", "medium", "hard", "expert"]
    key_frames: list[float] = Field(default_factory=list)


class ChoreographRequest(BaseModel):
    """POST /choreograph 请求体。"""
    music_url: Annotated[str, Field(description="音乐文件 URL 或 data URI")]
    character_image: Annotated[str, Field(description="人物形象图片 URL 或 data URI")]
    background_image: str = Field(default="", description="背景图片 URL 或 data URI")
    style: Literal[
        "freestyle", "hiphop", "kpop", "jazz", "ballet",
        "contemporary", "locking", "popping", "house", "waacking"
    ]
    duration_s: int = Field(ge=5, le=60)
    callback_url: Optional[str] = None
    options: Optional[dict] = None


class ChoreographResponse(BaseModel):
    """POST /choreograph 响应体（同步/异步统一）。"""
    job_id: str
    status: Literal["pending", "running", "completed", "failed"]
    progress: int = Field(ge=0, le=100)
    choreography: list[ChoreographyMove] = Field(default_factory=list)
    video_prompts: list[VideoPromptSegment] = Field(default_factory=list)
    metadata: Optional[ChoreographMetadata] = None
    error: Optional[str] = None


class JobStatusResponse(BaseModel):
    """GET /jobs/{job_id} 响应体。"""
    job_id: str
    status: Literal["pending", "running", "completed", "failed"]
    progress: int = Field(ge=0, le=100)
    result: Optional[ChoreographResponse] = None
    error: Optional[str] = None
    created_at: str
    updated_at: str