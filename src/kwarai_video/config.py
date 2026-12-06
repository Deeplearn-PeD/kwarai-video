"""Application settings, loaded from environment variables or a `.env` file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


# Models whose Anthropic-compatible endpoint accepts image input (checked by a test call for MiniMax-M4).
VISION_MODEL_PREFIXES = ("claude-", "minimax-m4")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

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

    # Local storage
    kwarai_workspace: Path = Path.home() / "kwarai-projects"

    # Job runner
    max_concurrency: int = 3
    poll_interval: float = 10.0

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
