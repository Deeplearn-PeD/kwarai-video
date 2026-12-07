"""Seed media of a shot: uploads, links, roles and their order (which numbers them as "Image 1", "Video 1"...)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from ...media import kind_for_path
from ...models import MediaKind, MediaRef, MediaSource, Role, Shot, ShotMode
from ...validation import default_role, normalize_roles
from ..deps import WS, shot_or_404, shot_url
from ..flash import back
from ..forms import merge_media_order

router = APIRouter()


def _auto_mode(shot: Shot) -> None:
    """Switch a text-only shot to a sensible mode once media is attached."""
    if shot.mode == ShotMode.TEXT and shot.media:
        shot.mode = ShotMode.REFERENCE
        normalize_roles(shot)


@router.post("/p/{slug}/shots/{shot_id}/media/upload")
def upload_media(request: Request, ws: WS, slug: str, shot_id: str,
                 files: Annotated[list[UploadFile], File()]):
    added, rejected = 0, []
    with ws.edit(slug) as project:
        shot = shot_or_404(project, shot_id)
        for f in files:
            if not f.filename:
                continue
            kind = kind_for_path(f.filename)
            if kind is None:
                rejected.append(f.filename)
                continue
            name = ws.import_asset(slug, f.filename, f.file)
            shot.media.append(MediaRef(kind=kind, source=MediaSource.FILE, value=name,
                                      role=default_role(shot.mode, kind, shot.media), label=f.filename))
            added += 1
        _auto_mode(shot)
    err = f"Unsupported file type: {', '.join(rejected)}" if rejected else None
    return back(shot_url(slug, shot_id) + "#media", msg=f"Added {added} file(s)" if added else None, err=err)


@router.post("/p/{slug}/shots/{shot_id}/media/link")
def link_media(request: Request, ws: WS, slug: str, shot_id: str, kind: Annotated[MediaKind, Form()],
               source: Annotated[MediaSource, Form()], value: Annotated[str, Form()],
               label: Annotated[str, Form()] = ""):
    value = value.strip()
    if not value:
        return back(shot_url(slug, shot_id) + "#media", err="A URL or asset id is required")
    with ws.edit(slug) as project:
        shot = shot_or_404(project, shot_id)
        shot.media.append(MediaRef(kind=kind, source=source, value=value, label=label.strip(),
                                  role=default_role(shot.mode, kind, shot.media)))
        _auto_mode(shot)
    return back(shot_url(slug, shot_id) + "#media")


@router.post("/p/{slug}/shots/{shot_id}/media/{media_id}/role")
def set_role(request: Request, ws: WS, slug: str, shot_id: str, media_id: str, role: Annotated[Role, Form()]):
    with ws.edit(slug) as project:
        for m in shot_or_404(project, shot_id).media:
            if m.id == media_id:
                m.role = role
    return back(shot_url(slug, shot_id) + "#media")


@router.post("/p/{slug}/shots/{shot_id}/media/{media_id}/move")
def move_media(request: Request, ws: WS, slug: str, shot_id: str, media_id: str, direction: Annotated[str, Form()]):
    with ws.edit(slug) as project:
        media = shot_or_404(project, shot_id).media
        i = next((k for k, m in enumerate(media) if m.id == media_id), None)
        if i is not None:
            j = i - 1 if direction == "up" else i + 1
            if 0 <= j < len(media):
                media[i], media[j] = media[j], media[i]
    return back(shot_url(slug, shot_id) + "#media")


@router.post("/p/{slug}/shots/{shot_id}/media/order")
def order_media(request: Request, ws: WS, slug: str, shot_id: str, order: Annotated[str, Form()]):
    """A new order of the media (ids, comma-separated), as sent by drag and drop."""
    try:
        with ws.edit(slug) as project:
            shot = shot_or_404(project, shot_id)
            shot.media = merge_media_order(shot.media, order)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if request.headers.get("x-fetch"):
        return {"ok": True}
    return back(shot_url(slug, shot_id) + "#media")


@router.post("/p/{slug}/shots/{shot_id}/media/{media_id}/delete")
def delete_media(request: Request, ws: WS, slug: str, shot_id: str, media_id: str):
    with ws.edit(slug) as project:
        shot = shot_or_404(project, shot_id)
        shot.media = [m for m in shot.media if m.id != media_id]
    return back(shot_url(slug, shot_id) + "#media")
