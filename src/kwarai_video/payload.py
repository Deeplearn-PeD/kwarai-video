"""Build ModelArk `contents/generations/tasks` request bodies from shots."""

from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
from typing import Any

from .media import mime_type
from .models import MediaKind, MediaRef, MediaSource, OutputParams, Project, Role, Shot, ShotMode
from .uploader import NullUploader, Uploader

MAX_BODY_BYTES = 64 * 1024 * 1024

CONTENT_TYPE = {MediaKind.IMAGE: "image_url", MediaKind.VIDEO: "video_url", MediaKind.AUDIO: "audio_url"}


class PayloadError(ValueError):
    pass


def data_uri(path: Path) -> str:
    return f"data:{mime_type(path)};base64,{base64.b64encode(path.read_bytes()).decode()}"


def prompt_labels(shot: Shot) -> dict[str, str]:
    """Map media id -> the name the prompt should use ("Image 1", "Video 2"...).

    ModelArk numbers each asset type by its position among items of the same type.
    """
    counters = {MediaKind.IMAGE: 0, MediaKind.VIDEO: 0, MediaKind.AUDIO: 0}
    labels = {}
    for m in _ordered_media(shot):
        counters[m.kind] += 1
        labels[m.id] = f"{m.kind.value.capitalize()} {counters[m.kind]}"
    return labels


def _ordered_media(shot: Shot) -> list[MediaRef]:
    if shot.mode == ShotMode.FIRST_LAST_FRAME:
        firsts = [m for m in shot.media if m.role == Role.FIRST_FRAME]
        lasts = [m for m in shot.media if m.role == Role.LAST_FRAME]
        return firsts + lasts
    return list(shot.media)


def resolve_media_url(m: MediaRef, assets_dir: Path, uploader: Uploader) -> str:
    if m.source == MediaSource.URL:
        return m.value
    if m.source == MediaSource.ASSET:
        return m.value if m.value.startswith("asset://") else f"asset://{m.value}"
    path = assets_dir / m.value
    if not path.exists():
        raise PayloadError(f"missing asset file: {m.value}")
    if m.kind == MediaKind.VIDEO:
        return uploader.upload(path)
    return data_uri(path)


def _item(kind: MediaKind, url: str, role: Role) -> dict[str, Any]:
    key = CONTENT_TYPE[kind]
    return {"type": key, key: {"url": url}, "role": role.value}


def build_payload(
    project: Project,
    shot: Shot,
    assets_dir: Path,
    uploader: Uploader | None = None,
    continuation_frame: Path | str | None = None,
    params: OutputParams | None = None,
) -> dict[str, Any]:
    """Return the JSON body for a task-creation request.

    `continuation_frame` is the previous shot's last frame (local path or URL); it is used
    as the first frame (frame modes) or appended as an extra reference image.
    """
    uploader = uploader or NullUploader()
    params = params or shot.params.merged(project.default_params)
    content: list[dict[str, Any]] = []
    if shot.prompt.strip():
        content.append({"type": "text", "text": shot.prompt.strip()})

    cont_url = None
    if shot.continue_from_previous:
        if continuation_frame is None:
            raise PayloadError("previous shot has no last frame to continue from")
        cont_url = continuation_frame if isinstance(continuation_frame, str) else data_uri(continuation_frame)

    if shot.mode != ShotMode.TEXT:
        if cont_url and shot.mode in (ShotMode.FIRST_FRAME, ShotMode.FIRST_LAST_FRAME):
            content.append(_item(MediaKind.IMAGE, cont_url, Role.FIRST_FRAME))
        for m in _ordered_media(shot):
            content.append(_item(m.kind, resolve_media_url(m, assets_dir, uploader), m.role))
        if cont_url and shot.mode == ShotMode.REFERENCE:
            content.append(_item(MediaKind.IMAGE, cont_url, Role.REFERENCE_IMAGE))

    body: dict[str, Any] = {
        "model": params.model.value,
        "content": content,
        "resolution": params.resolution,
        "ratio": params.ratio,
        "duration": params.duration,
        "generate_audio": params.generate_audio,
        "watermark": params.watermark,
        "return_last_frame": params.return_last_frame,
    }
    if params.seed != -1:
        body["seed"] = params.seed

    size = len(json.dumps(body).encode())
    if size > MAX_BODY_BYTES:
        raise PayloadError(f"request body is {size / 1e6:.1f} MB; ModelArk accepts at most 64 MB. "
                           "Use URLs instead of local files for large media.")
    return body


def redact(body: dict[str, Any], keep: int = 48) -> dict[str, Any]:
    """Copy of the body with data URIs truncated, for storage and display."""
    out = copy.deepcopy(body)
    for item in out.get("content", []):
        for key in ("image_url", "video_url", "audio_url"):
            if key in item and item[key]["url"].startswith("data:"):
                url = item[key]["url"]
                item[key]["url"] = f"{url[:keep]}…[{len(url)} chars]"
    return out
