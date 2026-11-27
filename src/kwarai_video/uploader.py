"""Make local media reachable by ModelArk through a public (presigned) URL."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Protocol

from .config import Settings
from .media import mime_type


class Uploader(Protocol):
    available: bool

    def upload(self, path: Path) -> str:
        """Upload a local file and return a URL that ModelArk can fetch."""
        ...


class NullUploader:
    available = False

    def upload(self, path: Path) -> str:
        raise RuntimeError(
            "No uploader configured: local videos must be hosted at a public URL. "
            "Set S3_BUCKET (and credentials) or reference the video by URL."
        )


class S3Uploader:
    """Uploads to any S3-compatible store (AWS S3, BytePlus TOS, Cloudflare R2, MinIO)."""

    available = True

    def __init__(self, settings: Settings):
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise RuntimeError("Install the s3 extra: uv sync --extra s3") from exc
        self.bucket = settings.s3_bucket
        self.prefix = settings.s3_prefix
        self.expiry = settings.s3_url_expiry
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url or None,
            region_name=settings.s3_region or None,
            aws_access_key_id=settings.s3_access_key_id or None,
            aws_secret_access_key=settings.s3_secret_access_key or None,
        )

    def upload(self, path: Path) -> str:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        key = f"{self.prefix}{digest}{path.suffix.lower()}"
        self.client.upload_file(str(path), self.bucket, key, ExtraArgs={"ContentType": mime_type(path)})
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=self.expiry
        )


def make_uploader(settings: Settings) -> Uploader:
    if settings.s3_bucket:
        return S3Uploader(settings)
    return NullUploader()
