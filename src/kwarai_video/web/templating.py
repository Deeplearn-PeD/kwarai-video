"""The Jinja environment shared by every page, with the labels and helpers the templates use."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.templating import Jinja2Templates

from ..assets import ALL_EXTS, fits
from ..models import (
    ASSET_ROLE_LABELS,
    ENGINE_LABELS,
    MODE_LABELS,
    MODEL_LABELS,
    RATIOS,
    RENDER_RATIOS,
    RESOLUTIONS,
    SHORT_SIDE,
    AssetRole,
    BlenderEngine,
    Engine,
    MediaKind,
    MediaSource,
    ModelVariant,
    Role,
    RunStatus,
    ShotMode,
)
from . import flash

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(
    MODE_LABELS=MODE_LABELS, MODEL_LABELS=MODEL_LABELS, RATIOS=RATIOS, RESOLUTIONS=RESOLUTIONS,
    ModelVariant=ModelVariant, ShotMode=ShotMode, Role=Role, MediaKind=MediaKind, MediaSource=MediaSource,
    RunStatus=RunStatus, quote=quote, Engine=Engine, ENGINE_LABELS=ENGINE_LABELS, RENDER_RATIOS=RENDER_RATIOS,
    RENDER_RESOLUTIONS=list(SHORT_SIDE), BlenderEngine=BlenderEngine, AssetRole=AssetRole,
    ASSET_ROLE_LABELS=ASSET_ROLE_LABELS, asset_fits=fits,
    ASSET_ACCEPT=",".join(sorted(ALL_EXTS)),
)

ROLE_LABELS = {
    Role.FIRST_FRAME: "First frame", Role.LAST_FRAME: "Last frame", Role.REFERENCE_IMAGE: "Reference image",
    Role.REFERENCE_VIDEO: "Reference video", Role.REFERENCE_AUDIO: "Reference audio",
}
templates.env.globals["ROLE_LABELS"] = ROLE_LABELS


def clock(secs: float | None) -> str:
    """1.5 -> '0:01.5', 83.25 -> '1:23.3'."""
    if secs is None:
        return "–"
    mins, rest = divmod(secs, 60)
    return f"{int(mins)}:{rest:04.1f}"


def since(moment: datetime | None) -> str:
    """Time elapsed since `moment`, for phases that have no known end ('12 s', '3 m 5 s')."""
    if moment is None:
        return ""
    secs = max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))
    return f"{secs // 60} m {secs % 60} s" if secs >= 60 else f"{secs} s"


templates.env.filters["clock"] = clock
templates.env.filters["since"] = since

USAGE_NAMES = {"input_tokens": "in", "output_tokens": "out", "completion_tokens": "tokens", "total_tokens": "total"}


def usage_text(usage: dict | None) -> str:
    """{"input_tokens": 5, "output_tokens": 9, "cache_read_input_tokens": 3}

    becomes "in 5 · out 9 · cache_read_input 3 tokens".
    """
    if not usage:
        return ""
    parts = [f"{USAGE_NAMES.get(k, k.removesuffix('_tokens'))} {v}" for k, v in usage.items()
             if isinstance(v, (int, float))]
    return " · ".join(parts) + " tokens"


templates.env.filters["usage"] = usage_text


def render(request: Request, name: str, **ctx):
    """Render a template with the status bar. Pages (`name.html`) also show the pending flash toasts;
    partials (`_name.html`) do not, so a partial requested with a flash cookie leaves it for the next page."""
    if not name.startswith("_"):
        toasts = flash.read(request)
        if toasts:
            ctx["toasts"] = [t.as_dict() for t in toasts]
    response = templates.TemplateResponse(request, name, {"status": request.app.state.status(), **ctx})
    if not name.startswith("_"):
        response.delete_cookie(flash.COOKIE, path="/")
    return response
