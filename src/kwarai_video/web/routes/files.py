"""Files of a project: assets, takes, the final video, the still preview."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from ...renderers.blender import PREVIEW_FILE
from ..deps import WS, load_project

router = APIRouter()


def _file(path, download: str | None = None):
    if not path.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(path, filename=download) if download else FileResponse(path)


@router.get("/files/{slug}/assets/{name}")
def asset_file(request: Request, ws: WS, slug: str, name: str):
    load_project(ws, slug)
    try:
        return _file(ws.asset_path(slug, name))
    except ValueError:
        raise HTTPException(404, "file not found") from None


@router.get("/files/{slug}/renders/{shot_id}/{run_id}/{name}")
def render_file(request: Request, ws: WS, slug: str, shot_id: str, run_id: str, name: str):
    load_project(ws, slug)
    try:
        return _file(ws.run_file(slug, shot_id, run_id, name))
    except ValueError:
        raise HTTPException(404, "file not found") from None


@router.get("/files/{slug}/renders/{shot_id}/preview.png")
def preview_file(request: Request, ws: WS, slug: str, shot_id: str):
    load_project(ws, slug)
    return _file(ws.renders_dir(slug) / shot_id / PREVIEW_FILE)


@router.get("/files/{slug}/final.mp4")
def final_file(request: Request, ws: WS, slug: str):
    load_project(ws, slug)
    return _file(ws.exports_dir(slug) / "final.mp4", download=f"{slug}.mp4")


@router.get("/files/{slug}/exports/{name}")
def export_file(request: Request, ws: WS, slug: str, name: str):
    """A rendered film or its subtitle sidecars (final_edited.mp4, .srt, .vtt, edit_preview.mp4)."""
    load_project(ws, slug)
    try:
        path = ws.exports_file(slug, name)
    except ValueError:
        raise HTTPException(404, "file not found") from None
    download = f"{slug}-{name}" if name.endswith((".mp4", ".srt", ".vtt")) else None
    return _file(path, download=download)


@router.get("/files/{slug}/edit/{name:path}")
def edit_file(request: Request, ws: WS, slug: str, name: str):
    """A file of the editing stage (render log, the burned-in subtitles...)."""
    load_project(ws, slug)
    try:
        path = ws.edit_path(slug, *name.split("/"))
    except ValueError:
        raise HTTPException(404, "file not found") from None
    return _file(path)
