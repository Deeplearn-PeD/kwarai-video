"""Domain model: projects, shots, media references, output parameters and runs.

A shot is produced by one of several engines: Seedance (generative video on BytePlus ModelArk), or an LLM that
writes code for a 3D animation which is rendered locally with Blender or Three.js.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

# project.yaml is meant to be edited by hand. Keys this version does not know are kept (and round-trip through a
# save) rather than dropped, so a typo in a key never deletes the user's data; the UI warns about them.
KEEP_EXTRA = ConfigDict(extra="allow")


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def unknown_keys(model: BaseModel) -> list[str]:
    """Keys of a hand-edited file that this version of the app does not recognise."""
    return sorted(model.model_extra or {})


class Engine(StrEnum):
    SEEDANCE = "seedance"  # generative video model (BytePlus ModelArk)
    BLENDER = "blender"  # LLM-written bpy script, rendered with Blender in background mode
    THREEJS = "threejs"  # LLM-written Three.js module, rendered frame by frame in headless Chromium

    @property
    def is_code(self) -> bool:
        return self != Engine.SEEDANCE

    @property
    def code_ext(self) -> str:
        return {Engine.BLENDER: ".py", Engine.THREEJS: ".js"}.get(self, "")


ENGINE_LABELS = {
    Engine.SEEDANCE: "Seedance 2.0 (generative video)",
    Engine.BLENDER: "Blender (LLM-generated Python)",
    Engine.THREEJS: "Three.js (LLM-generated JavaScript)",
}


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

    model_config = KEEP_EXTRA

    model: ModelVariant = ModelVariant.STANDARD
    resolution: str = "720p"
    ratio: str = "adaptive"
    duration: int = 5  # 4..15, or -1 to let the model decide
    generate_audio: bool = True
    watermark: bool = False
    seed: int = -1
    return_last_frame: bool = True

    @model_validator(mode="after")
    def _check(self) -> OutputParams:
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

    model_config = KEEP_EXTRA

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


class BlenderEngine(StrEnum):
    EEVEE = "eevee"
    CYCLES = "cycles"
    WORKBENCH = "workbench"


RENDER_RATIOS = [r for r in RATIOS if r != "adaptive"]
SHORT_SIDE = {"480p": 480, "720p": 720, "1080p": 1080, "4k": 2160}


class RenderSettings(BaseModel):
    """Output settings for locally rendered (code-driven) shots."""

    model_config = KEEP_EXTRA

    resolution: str = "720p"
    ratio: str = "16:9"
    duration: float = 5.0  # seconds
    fps: int = 24
    seed: int = 0  # passed to the generated code for deterministic randomness
    blender_engine: BlenderEngine = BlenderEngine.EEVEE
    samples: int = 32  # Eevee/Cycles render samples

    @model_validator(mode="after")
    def _check(self) -> RenderSettings:
        if self.resolution not in SHORT_SIDE:
            raise ValueError(f"resolution must be one of {list(SHORT_SIDE)}")
        if self.ratio not in RENDER_RATIOS:
            raise ValueError(f"ratio must be one of {RENDER_RATIOS}")
        if not 0.5 <= self.duration <= 120:
            raise ValueError("render duration must be between 0.5 and 120 seconds")
        if not 1 <= self.fps <= 60:
            raise ValueError("fps must be between 1 and 60")
        if not 1 <= self.samples <= 4096:
            raise ValueError("samples must be between 1 and 4096")
        if not 0 <= self.seed <= 2_147_483_647:
            raise ValueError("render seed must be in [0, 2147483647]")
        return self

    @property
    def size(self) -> tuple[int, int]:
        """(width, height) in pixels; the resolution names the short side, both sides are even."""
        a, b = (int(x) for x in self.ratio.split(":"))
        short = SHORT_SIDE[self.resolution]
        long = short * max(a, b) / min(a, b)
        even = lambda v: round(v / 2) * 2  # noqa: E731
        return (even(long), short) if a >= b else (short, even(long))

    @property
    def frame_count(self) -> int:
        return max(1, round(self.duration * self.fps))


class RenderOverrides(BaseModel):
    """Per-shot render overrides; None means 'inherit from project defaults'."""

    model_config = KEEP_EXTRA

    resolution: str | None = None
    ratio: str | None = None
    duration: float | None = None
    fps: int | None = None
    seed: int | None = None
    blender_engine: BlenderEngine | None = None
    samples: int | None = None

    def merged(self, defaults: RenderSettings) -> RenderSettings:
        data = defaults.model_dump()
        data.update(self.model_dump(exclude_none=True))
        return RenderSettings.model_validate(data)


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
    model_config = KEEP_EXTRA

    id: str = Field(default_factory=new_id)
    kind: MediaKind
    source: MediaSource
    value: str  # filename in assets/, URL, or asset id
    role: Role
    label: str = ""

    @property
    def display_name(self) -> str:
        return self.label or self.value


class AssetRole(StrEnum):
    """How a file is used by a code-driven (Blender / Three.js) shot."""

    MODEL = "model"  # 3D model loaded into the scene
    TEXTURE = "texture"  # image used in materials, decals, backgrounds
    HDRI = "hdri"  # environment map for lighting and reflections
    FONT = "font"  # font for 3D text
    REFERENCE = "reference"  # image shown to the LLM only, not loaded into the scene
    SOUNDTRACK = "soundtrack"  # audio muxed onto the rendered video
    BACKGROUND = "background"  # Blender only: video the render is composited over

    @property
    def in_scene(self) -> bool:
        """Whether the generated code loads this file (as opposed to the LLM or ffmpeg using it)."""
        return self in (AssetRole.MODEL, AssetRole.TEXTURE, AssetRole.HDRI, AssetRole.FONT)


ASSET_ROLE_LABELS = {
    AssetRole.MODEL: "3D model",
    AssetRole.TEXTURE: "Texture",
    AssetRole.HDRI: "HDRI environment",
    AssetRole.FONT: "Font",
    AssetRole.REFERENCE: "Reference image (for the LLM)",
    AssetRole.SOUNDTRACK: "Soundtrack",
    AssetRole.BACKGROUND: "Background video (render over it)",
}


class SceneAsset(BaseModel):
    """A project file attached to a code-driven shot."""

    model_config = KEEP_EXTRA

    id: str = Field(default_factory=new_id)
    role: AssetRole
    file: str  # filename in the project's assets/ directory
    name: str  # identifier the generated code uses to look the asset up
    note: str = ""  # what it is / how to use it, passed to the LLM
    info: str = ""  # facts measured on upload (size, bounds, duration...), passed to the LLM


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
    model_config = KEEP_EXTRA

    id: str = Field(default_factory=new_id)
    title: str = "Untitled shot"
    script_text: str = ""
    prompt: str = ""
    engine: Engine = Engine.SEEDANCE
    mode: ShotMode = ShotMode.TEXT
    media: list[MediaRef] = Field(default_factory=list)
    params: ParamOverrides = Field(default_factory=ParamOverrides)
    continue_from_previous: bool = False
    render: RenderOverrides = Field(default_factory=RenderOverrides)  # code engines only
    assets: list[SceneAsset] = Field(default_factory=list)  # code engines only
    auto_repair: bool = True  # code engines: send render errors back to the LLM for a fix
    selected_run: str | None = None
    notes: str = ""


class Project(BaseModel):
    model_config = KEEP_EXTRA

    name: str
    slug: str = ""
    description: str = ""
    script: str = ""
    default_params: OutputParams = Field(default_factory=OutputParams)
    default_render: RenderSettings = Field(default_factory=RenderSettings)
    default_engine: Engine = Engine.SEEDANCE
    style: str = ""  # visual style notes shared with the LLM for every code-driven shot
    shots: list[Shot] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime | None = None  # set by Workspace.save()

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
    GENERATING = "generating"  # code engines: the LLM is writing the scene code
    RENDERING = "rendering"  # code engines: Blender / Chromium is rendering frames
    REPAIRING = "repairing"  # code engines: the LLM is fixing code after a failed render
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
    model_config = KEEP_EXTRA

    id: str = Field(default_factory=lambda: utcnow().strftime("%Y%m%d-%H%M%S-") + new_id()[:4])
    shot_id: str
    engine: Engine = Engine.SEEDANCE
    status: RunStatus = RunStatus.PENDING
    task_id: str | None = None
    params: OutputParams | None = None  # Seedance runs
    render: RenderSettings | None = None  # code-engine runs
    prompt: str = ""
    request: dict[str, Any] | None = None  # payload snapshot (data URIs truncated)
    error: str | None = None
    video_file: str | None = None
    last_frame_file: str | None = None
    video_url: str | None = None  # Seedance runs: where the take was (or can be) downloaded from
    last_frame_url: str | None = None
    usage: dict[str, Any] | None = None  # what the Seedance task / the LLM used (tokens...), for cost tracking
    duration: float | None = None  # length of the take in seconds, measured after it was produced
    code_file: str | None = None  # snapshot of the scene code that was rendered
    log_file: str | None = None  # renderer output
    assets: dict[str, str] = Field(default_factory=dict)  # code engines: asset name -> file used
    attempts: int = 0  # LLM repair rounds used
    seed: int | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def length(self) -> float | None:
        """The take's length in seconds: measured when known, else what was asked for."""
        if self.duration is not None:
            return self.duration
        if self.render is not None:
            return self.render.duration
        if self.params is not None and self.params.duration > 0:
            return float(self.params.duration)
        return None
