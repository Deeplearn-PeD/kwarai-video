"""Application settings, loaded from environment variables or a `.env` file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # BytePlus ModelArk
    ark_api_key: str = ""
    ark_base_url: str = "https://ark.ap-southeast.bytepluses.com/api/v3"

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
    def workspace(self) -> Path:
        return self.kwarai_workspace.expanduser()


@lru_cache
def get_settings() -> Settings:
    return Settings()
