"""Inspect local media files (images via Pillow, video/audio via ffprobe)."""

from __future__ import annotations

import json
import mimetypes
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .models import MediaKind

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic", ".heif"}
VIDEO_EXTS = {".mp4", ".mov"}
AUDIO_EXTS = {".wav", ".mp3"}


@dataclass
class MediaInfo:
    size_bytes: int
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    fps: float | None = None
    codec: str | None = None
    error: str | None = None


def kind_for_path(path: str | Path) -> MediaKind | None:
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXTS:
        return MediaKind.IMAGE
    if ext in VIDEO_EXTS:
        return MediaKind.VIDEO
    if ext in AUDIO_EXTS:
        return MediaKind.AUDIO
    return None


def mime_type(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    overrides = {".jpg": "image/jpeg", ".heic": "image/heic", ".heif": "image/heif", ".mp3": "audio/mp3",
                 ".wav": "audio/wav", ".tif": "image/tiff"}
    return overrides.get(ext) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def ffprobe_available() -> bool:
    return shutil.which("ffprobe") is not None


def _parse_rate(rate: str | None) -> float | None:
    if not rate or rate == "0/0":
        return None
    if "/" in rate:
        num, den = rate.split("/")
        return float(num) / float(den) if float(den) else None
    return float(rate)


def probe(path: Path, kind: MediaKind) -> MediaInfo:
    info = MediaInfo(size_bytes=path.stat().st_size)
    if kind == MediaKind.IMAGE:
        try:
            with Image.open(path) as im:
                info.width, info.height = im.size
        except Exception as exc:  # noqa: BLE001 - unreadable formats (e.g. HEIC without plugin)
            info.error = f"could not read image: {exc}"
        return info

    if not ffprobe_available():
        info.error = "ffprobe not found; cannot inspect media"
        return info
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, check=True, timeout=30,
        )
        data = json.loads(out.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError) as exc:
        info.error = f"ffprobe failed: {exc}"
        return info

    fmt_duration = data.get("format", {}).get("duration")
    info.duration = float(fmt_duration) if fmt_duration else None
    wanted = "video" if kind == MediaKind.VIDEO else "audio"
    for stream in data.get("streams", []):
        if stream.get("codec_type") == wanted:
            info.codec = stream.get("codec_name")
            if wanted == "video":
                info.width = stream.get("width")
                info.height = stream.get("height")
                info.fps = _parse_rate(stream.get("avg_frame_rate")) or _parse_rate(stream.get("r_frame_rate"))
            if info.duration is None and stream.get("duration"):
                info.duration = float(stream["duration"])
            break
    else:
        info.error = f"no {wanted} stream found"
    return info
