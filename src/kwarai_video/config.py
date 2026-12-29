"""Application settings, loaded from environment variables or a `.env` file."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Models whose Anthropic-compatible endpoint accepts image input (checked by a test call for MiniMax-M4).
VISION_MODEL_PREFIXES = ("claude-", "minimax-m4")


def env_files() -> tuple[str, ...]:
    """Where a `.env` is looked for: `KW_ENV_FILE` when set, else the current directory, then the user's config
    directory (so the app still finds its keys when started from somewhere else)."""
    if os.environ.get("KW_ENV_FILE"):
        return (os.environ["KW_ENV_FILE"],)
    return (".env", str(Path.home() / ".config" / "kwarai-video" / ".env"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=env_files(), env_file_encoding="utf-8", extra="ignore")

    def __init__(self, *args, **kwargs):
        # Remember where settings were actually read from (tests pass `_env_file=None` to read none).
        env_file = kwargs.get("_env_file", env_files())
        candidates = (env_file,) if isinstance(env_file, str) else tuple(env_file or ())
        super().__init__(*args, **kwargs)
        self._env_file_candidates = [Path(p).expanduser() for p in candidates]

    _env_file_candidates: list[Path]  # where settings were looked for (private, not a field)

    # BytePlus ModelArk
    ark_api_key: str = ""
    ark_base_url: str = "https://ark.ap-southeast.bytepluses.com/api/v3"

    # LLM that writes Blender / Three.js code. Any Anthropic Messages-compatible endpoint works:
    # MiniMax (default), Anthropic (set LLM_BASE_URL empty and LLM_MODEL=claude-...), or a gateway.
    llm_api_key: str = Field("", validation_alias=AliasChoices("llm_api_key", "minimax_api_key"))
    llm_base_url: str = "https://api.minimax.io/anthropic"
    llm_model: str = "MiniMax-M4"
    llm_max_tokens: int = 32000
    # Reasoning effort: low | medium | high | xhigh | max. Empty = per model: "high" for Claude, "low" otherwise
    # (MiniMax-M4 at higher effort can spend its whole output budget planning).
    llm_effort: str = ""
    llm_timeout: float = 600.0
    # Send reference images to the LLM as images: "auto" = for models known to accept images (Claude, MiniMax-M4),
    # or "true" / "false"
    llm_vision: str = "auto"

    # Local renderers for code-driven shots
    blender_bin: str = "blender"
    threejs_version: str = "0.170.0"
    threejs_cdn: str = "https://cdn.jsdelivr.net/npm"
    monaco_version: str = "0.52.2"  # code editor in the shot page's Code tab
    monaco_cdn: str = "https://cdn.jsdelivr.net/npm"
    render_concurrency: int = 1
    render_timeout: float = 3600.0
    max_repairs: int = 2  # LLM fix-up rounds after a failed render

    # ----- the editing stage (subtitles, silence cuts, inserted images) -----------------------
    # Speech to text runs on this machine. Requires: uv sync --extra stt (faster-whisper), or a whisper.cpp
    # binary (https://github.com/ggml-org/whisper.cpp) named by WHISPER_BIN. STT_ENGINE picks one: auto takes
    # the first that is available.
    stt_engine: str = "auto"  # auto | faster-whisper | whisper.cpp
    whisper_bin: str = "whisper-cli"
    whisper_model: str = "large-v3-turbo"  # faster-whisper model name; whisper.cpp looks for ggml-<name>.bin
    whisper_cpp_model: Path | None = None  # a specific .ggml/.bin model file for whisper.cpp
    whisper_model_dir: Path = Path("~/.cache/kwarai-video/whisper")  # where models are downloaded / looked for
    stt_device: str = "auto"  # auto | cuda | cpu
    stt_compute: str = "auto"  # auto | int8 | float16 | int8_float16 ... (faster-whisper)
    # Images generated for an insertion (optional; the LLM endpoint itself cannot make images).
    # openai: any OpenAI-compatible /images/generations endpoint. minimax: MiniMax image-01.
    image_provider: str = ""  # "" | openai | minimax
    image_api_key: str = ""  # default: LLM_API_KEY for minimax
    image_base_url: str = ""  # openai-compatible endpoint (default https://api.openai.com/v1)
    image_model: str = ""  # default per provider
    image_timeout: float = 180.0
    edit_timeout: float = 3600.0  # for rendering the edited film

    # Local storage
    kwarai_workspace: Path = Path.home() / "kwarai-projects"

    # Job runner
    max_concurrency: int = 3
    poll_interval: float = 10.0
    download_retries: int = 3  # attempts to fetch a generated take before giving up (it stays recoverable)
    retry_delay: float = 2.0  # seconds before the first retry; doubles each time

    # Optional S3-compatible uploader for local seed videos (BytePlus TOS, AWS S3, R2, MinIO...)
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_prefix: str = "kwarai-video/"
    s3_url_expiry: int = 6 * 3600

    @property
    def vision(self) -> bool:
        if self.llm_vision.lower() in ("true", "1", "yes", "on"):
            return True
        if self.llm_vision.lower() in ("false", "0", "no", "off"):
            return False
        model = self.llm_model.lower()
        return model.startswith(VISION_MODEL_PREFIXES)

    @property
    def workspace(self) -> Path:
        return self.kwarai_workspace.expanduser()

    @property
    def stt_model_dir(self) -> Path:
        return self.whisper_model_dir.expanduser()

    @property
    def whisper_cpp_model_file(self) -> Path:
        """The model file whisper.cpp loads: WHISPER_CPP_MODEL, or ggml-<WHISPER_MODEL>.bin in the model dir."""
        if self.whisper_cpp_model is not None:
            return self.whisper_cpp_model.expanduser()
        return self.stt_model_dir / f"ggml-{self.whisper_model}.bin"

    @property
    def env_file_used(self) -> str | None:
        """The settings file that was read, if any; shown in the UI so a missing one is not silent."""
        for path in self._env_file_candidates:
            if path.is_file():
                return str(path.resolve())
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
