"""Scene assets of code-driven shots: uploads, attaching project files, roles and notes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from ...assets import clean_name, fits, inspect, make_asset
from ...assets import default_role as asset_role_for
from ...models import ASSET_ROLE_LABELS, AssetRole
from ..deps import WS, load_project, shot_or_404, shot_url
from ..flash import back

router = APIRouter()


def assets_url(slug: str, shot_id: str) -> str:
    return shot_url(slug, shot_id) + "#assets"


def code_shot(ws, slug: str, shot_id: str):
    project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    if not shot.engine.is_code:
        raise HTTPException(400, "this shot uses Seedance, not generated code")
    return project, shot


@router.post("/p/{slug}/shots/{shot_id}/assets/upload")
def upload_assets(request: Request, ws: WS, slug: str, shot_id: str,
                  files: Annotated[list[UploadFile], File()], role: Annotated[str, Form()] = ""):
    wanted = AssetRole(role) if role else None
    added, rejected = [], []
    with ws.edit(slug) as project:
        shot = shot_or_404(project, shot_id)
        if not shot.engine.is_code:
            raise HTTPException(400, "this shot uses Seedance, not generated code")
        for f in files:
            if not f.filename:
                continue
            if (wanted and not fits(wanted, f.filename)) or (not wanted and asset_role_for(f.filename) is None):
                rejected.append(f.filename)
                continue
            name = ws.import_asset(slug, f.filename, f.file)
            asset = make_asset(name, ws.asset_path(slug, name), shot.assets, wanted, label=f.filename)
            if asset is None:  # cannot happen after the extension check above, but the type allows it
                rejected.append(f.filename)
                continue
            shot.assets.append(asset)
            added.append(asset.name)
    msg = (f"Added {', '.join(added)}. Regenerate or revise the code so it uses them." if added else None)
    err = f"Unsupported for this role: {', '.join(rejected)}" if rejected else None
    return back(assets_url(slug, shot_id), msg=msg, err=err)


@router.post("/p/{slug}/shots/{shot_id}/assets/attach")
def attach_asset(request: Request, ws: WS, slug: str, shot_id: str, file: Annotated[str, Form()]):
    _, shot = code_shot(ws, slug, shot_id)
    try:
        path = ws.asset_path(slug, file)
    except ValueError:
        raise HTTPException(400, "invalid file") from None
    if not path.is_file():
        return back(assets_url(slug, shot_id), err=f"{file} is not in the project's assets")
    asset = make_asset(file, path, shot.assets)
    if asset is None:
        return back(assets_url(slug, shot_id), err=f"{file} is not a supported asset type")
    with ws.edit(slug) as project:
        shot_or_404(project, shot_id).assets.append(asset)
    return back(assets_url(slug, shot_id), msg=f"Attached {asset.name}")


@router.post("/p/{slug}/shots/{shot_id}/assets/{asset_id}")
def update_asset(request: Request, ws: WS, slug: str, shot_id: str, asset_id: str, role: Annotated[AssetRole, Form()],
                 name: Annotated[str, Form()], note: Annotated[str, Form()] = ""):
    _, shot = code_shot(ws, slug, shot_id)
    asset = next((a for a in shot.assets if a.id == asset_id), None)
    if asset is None:
        raise HTTPException(404, "asset not found")
    if not fits(role, asset.file):
        return back(assets_url(slug, shot_id), err=f"{asset.file} cannot be used as {ASSET_ROLE_LABELS[role]}")
    new_name = clean_name(name) or asset.name
    if any(a.name == new_name for a in shot.assets if a.id != asset_id):
        return back(assets_url(slug, shot_id), err=f"Another asset is already named {new_name}")
    with ws.edit(slug) as project:
        shot = shot_or_404(project, shot_id)
        asset = next(a for a in shot.assets if a.id == asset_id)
        if role != asset.role:
            asset.info = inspect(ws.asset_path(slug, asset.file), role)
        asset.role, asset.name, asset.note = role, new_name, note.strip()
    return back(assets_url(slug, shot_id), msg=f"Saved {asset.name}")


@router.post("/p/{slug}/shots/{shot_id}/assets/{asset_id}/delete")
def delete_asset(request: Request, ws: WS, slug: str, shot_id: str, asset_id: str):
    with ws.edit(slug) as project:
        shot = shot_or_404(project, shot_id)
        shot.assets = [a for a in shot.assets if a.id != asset_id]
    return back(assets_url(slug, shot_id), msg="Asset removed from the shot (the file stays in assets/)")
