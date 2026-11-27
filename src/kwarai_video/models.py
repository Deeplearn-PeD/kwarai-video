"""Domain model: projects, shots, media references, output parameters and runs."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ModelVariant(StrEnum):
    STANDARD = "dreamina-seedance-2-0-260128"
    FAST = "dreamina-seedance-2-0-fast-260128"
    MINI = "dreamina-seedance-2-0-mini-260615"


MODEL_LABELS = {
    ModelVariant.STANDARD: "Seedance 2.0 (quality)",
    ModelVariant.FAST: "Seedance 2.0 Fast",
    ModelVariant.MINI: "Seedance 2.0 Mini",
}

RESOLUTIONS = ["480p", "720p", "1080p", "4k"]
LOW_RES_ONLY = {ModelVariant.FAST, ModelVariant.MINI}
RATIOS = ["adaptive", "16:9", "21:9", "4:3", "1:1", "3:4", "9:16"]


class OutputParams(BaseModel):
    """Generation parameters sent as top-level fields of the ModelArk request."""

    model: ModelVariant = ModelVariant.STANDARD
    resolution: str = "720p"
    ratio: str = "adaptive"
    duration: int = 5  # 4..15, or -1 to let the model decide
    generate_audio: bool = True
    watermark: bool = False
    seed: int = -1
    return_last_frame: bool = True

    @model_validator(mode="after")
    def _check(self) -> "OutputParams":
        if self.resolution not in RESOLUTIONS:
            raise ValueError(f"resolution must be one of {RESOLUTIONS}")
        if self.model in LOW_RES_ONLY and self.resolution not in ("480p", "720p"):
            raise ValueError(f"{MODEL_LABELS[self.model]} only supports 480p and 720p")
        if self.ratio not in RATIOS:
            raise ValueError(f"ratio must be one of {RATIOS}")
        if self.duration != -1 and not 4 <= self.duration <= 15:
            raise ValueError("duration must be between 4 and 15 seconds, or -1 (auto)")
        if not -1 <= self.seed <= 2_147_483_647:
            raise ValueError("seed must be in [-1, 2147483647]")
        return self


class ParamOverrides(BaseModel):
    """Per-shot overrides; None means 'inherit from project defaults'."""

    model: ModelVariant | None = None
    resolution: str | None = None
    ratio: str | None = None
    duration: int | None = None
    generate_audio: bool | None = None
    watermark: bool | None = None
    seed: int | None = None
    return_last_frame: bool | None = None

    def merged(self, defaults: OutputParams) -> OutputParams:
        data = defaults.model_dump()
        data.update(self.model_dump(exclude_none=True))
        return OutputParams.model_validate(data)


class MediaKind(StrEnum):
    IMAGE = "image"
    VIDEO = "video"
    AUDIO = "audio"


class MediaSource(StrEnum):
    FILE = "file"  # path relative to the project's assets/ directory
    URL = "url"  # public http(s) URL
    ASSET = "asset"  # ModelArk asset id (asset://...)


class Role(StrEnum):
    FIRST_FRAME = "first_frame"
    LAST_FRAME = "last_frame"
    REFERENCE_IMAGE = "reference_image"
    REFERENCE_VIDEO = "reference_video"
    REFERENCE_AUDIO = "reference_audio"


class MediaRef(BaseModel):
    id: str = Field(default_factory=new_id)
    kind: MediaKind
    source: MediaSource
    value: str  # filename in assets/, URL, or asset id
    role: Role
    label: str = ""

    @property
    def display_name(self) -> str:
        return self.label or self.value


class ShotMode(StrEnum):
    TEXT = "text"  # text-to-video, no media
    FIRST_FRAME = "first_frame"  # image-to-video from a first frame
    FIRST_LAST_FRAME = "first_last_frame"  # interpolate between first and last frame
    REFERENCE = "reference"  # omni reference: images / videos / audio


MODE_LABELS = {
    ShotMode.TEXT: "Text only",
    ShotMode.FIRST_FRAME: "First frame",
    ShotMode.FIRST_LAST_FRAME: "First + last frame",
    ShotMode.REFERENCE: "References (images / videos / audio)",
}


class Shot(BaseModel):
    id: str = Field(default_factory=new_id)
    title: str = "Untitled shot"
    script_text: str = ""
    prompt: str = ""
    mode: ShotMode = ShotMode.TEXT
    media: list[MediaRef] = Field(default_factory=list)
    params: ParamOverrides = Field(default_factory=ParamOverrides)
    continue_from_previous: bool = False
    selected_run: str | None = None
    notes: str = ""


class Project(BaseModel):
    name: str
    slug: str = ""
    description: str = ""
    script: str = ""
    default_params: OutputParams = Field(default_factory=OutputParams)
    shots: list[Shot] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)

    def shot(self, shot_id: str) -> Shot:
        for s in self.shots:
            if s.id == shot_id:
                return s
        raise KeyError(shot_id)

    def shot_index(self, shot_id: str) -> int:
        for i, s in enumerate(self.shots):
            if s.id == shot_id:
                return i
        raise KeyError(shot_id)

    def previous_shot(self, shot_id: str) -> Shot | None:
        i = self.shot_index(shot_id)
        return self.shots[i - 1] if i > 0 else None


class RunStatus(StrEnum):
    PENDING = "pending"  # created locally, not yet submitted (e.g. waiting on previous shot)
    SUBMITTING = "submitting"
    QUEUED = "queued"
    RUNNING = "running"
    DOWNLOADING = "downloading"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.EXPIRED, RunStatus.CANCELLED)


class Run(BaseModel):
    id: str = Field(default_factory=lambda: utcnow().strftime("%Y%m%d-%H%M%S-") + new_id()[:4])
    shot_id: str
    status: RunStatus = RunStatus.PENDING
    task_id: str | None = None
    params: OutputParams
    prompt: str = ""
    request: dict[str, Any] | None = None  # payload snapshot (data URIs truncated)
    error: str | None = None
    video_file: str | None = None
    last_frame_file: str | None = None
    seed: int | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
