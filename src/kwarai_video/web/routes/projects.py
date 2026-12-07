"""Whole projects: the index, details and defaults, the script, generating everything, the export, the trash."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from ...jobs import chosen_run
from ...models import Engine, OutputParams, Project, RenderSettings, Shot, unknown_keys
from ...stitch import StitchError, stitch_project
from ...store import ProjectBroken, ProjectNotFound, TrashEntry, Workspace
from ..deps import WS, Jobs, load_project
from ..flash import back
from ..forms import (
    STALE_PROJECT,
    StaleForm,
    check_rev,
    first_error,
    has_params,
    has_render,
    merge_media_order,
    params_from_form,
    project_rev,
    render_from_form,
)
from ..script import split_into_shots
from ..templating import render

router = APIRouter()


class Reject(Exception):
    """Stops an edit with a message for the user; nothing is saved."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def shot_summary(ws: Workspace, slug: str, shot: Shot) -> dict:
    runs = ws.list_runs(slug, shot.id)
    take = chosen_run(shot, runs)
    return {"runs": len(runs), "take": take, "active": [r for r in runs if not r.status.terminal],
            "last": runs[0] if runs else None}


def summaries_of(ws: Workspace, project: Project) -> dict:
    return {s.id: shot_summary(ws, project.slug, s) for s in project.shots}


def entry_or_404(ws: Workspace, slug: str | None, entry_id: str) -> TrashEntry:
    try:
        return ws.trash_entry(slug, entry_id)
    except FileNotFoundError:
        raise HTTPException(404, "that is no longer in the trash") from None


# ----- projects ----------------------------------------------------------------------
@router.get("/", response_class=HTMLResponse)
def index(request: Request, ws: WS):
    return render(request, "index.html", projects=ws.list_projects(), broken=ws.broken_projects(),
                  trash=ws.list_trash())


@router.post("/projects")
def create_project(request: Request, ws: WS, name: Annotated[str, Form()],
                   description: Annotated[str, Form()] = ""):
    if not name.strip():
        return back("/", err="Project name is required")
    project = ws.create_project(name.strip(), description.strip())
    return back(f"/p/{project.slug}", msg=f"Created project {project.name}")


@router.post("/p/{slug}/delete")
def delete_project(request: Request, ws: WS, slug: str):
    try:
        name = ws.load(slug).name
    except ProjectBroken:
        name = slug  # a project whose file cannot be read can still be cleaned out of the way
    except ProjectNotFound:
        raise HTTPException(404, "project not found") from None
    try:
        entry = ws.trash("project", slug, ws.project_dir(slug), name)
    except ValueError:
        raise HTTPException(404, "project not found") from None
    return back("/", msg=f"Deleted project {name}",
                action={"label": "Undo", "url": f"/trash/{entry.id}/restore"})


@router.get("/p/{slug}", response_class=HTMLResponse)
def project_page(request: Request, ws: WS, slug: str):
    project = load_project(ws, slug)
    summaries = summaries_of(ws, project)
    total = sum(s["take"].length or 0 for s in summaries.values() if s["take"])
    unknown = list(unknown_keys(project))
    unknown += [f"shot '{s.title}': {k}" for s in project.shots for k in unknown_keys(s)]
    return render(request, "project.html", project=project, summaries=summaries, total=total, prev=project_rev(project),
                  final_exists=(ws.exports_dir(slug) / "final.mp4").exists(), trash=ws.list_trash(slug),
                  unknown=unknown)


@router.post("/p/{slug}/meta")
def save_meta(request: Request, ws: WS, slug: str, name: Annotated[str, Form()],
              description: Annotated[str, Form()] = "", script: Annotated[str, Form()] = "",
              rev: Annotated[str, Form()] = ""):
    try:
        with ws.edit(slug) as project:
            check_rev({"rev": rev}, project_rev(project), STALE_PROJECT)
            project.name, project.description, project.script = name.strip() or project.name, description, script
    except StaleForm as exc:
        return back(f"/p/{slug}", err=str(exc))
    return back(f"/p/{slug}", msg="Project saved")


@router.post("/p/{slug}/defaults")
async def save_defaults(request: Request, ws: WS, slug: str):
    form = await request.form()
    try:
        with ws.edit(slug) as project:
            check_rev(form, project_rev(project), STALE_PROJECT)
            if has_params(form):
                project.default_params = OutputParams.model_validate(params_from_form(form, inherit=False))
            if has_render(form):
                project.default_render = RenderSettings.model_validate(render_from_form(form))
            if "default_engine" in form:
                project.default_engine = Engine(str(form["default_engine"]))
            if "style" in form:
                project.style = str(form["style"])
    except (StaleForm, ValueError) as exc:
        return back(f"/p/{slug}", err=first_error(exc))
    return back(f"/p/{slug}", msg="Defaults saved")


@router.post("/p/{slug}/split")
def split_script(request: Request, ws: WS, slug: str, script: Annotated[str | None, Form()] = None,
                 rev: Annotated[str, Form()] = ""):
    try:
        with ws.edit(slug) as project:
            check_rev({"rev": rev}, project_rev(project), STALE_PROJECT)
            if script is not None:
                project.script = script
            parts = split_into_shots(project.script)
            if not parts:
                raise Reject("The script is empty")
            for title, text in parts:
                project.shots.append(Shot(title=title, script_text=text, prompt=text,
                                          engine=project.default_engine))
    except StaleForm as exc:
        return back(f"/p/{slug}", err=str(exc))
    except Reject as exc:
        return back(f"/p/{slug}", err=exc.message)
    return back(f"/p/{slug}", msg=f"Added {len(parts)} shots from the script")


@router.post("/p/{slug}/generate-all")
async def generate_all(request: Request, ws: WS, jobs: Jobs, slug: str):
    load_project(ws, slug)
    started, skipped = await jobs.submit_pending_async(slug)
    err = "; ".join(f"{s.title}: {m}" for s, m in skipped) or None
    return back(f"/p/{slug}", msg=f"Started {len(started)} generation(s)", err=err)


@router.post("/p/{slug}/stitch")
async def stitch(request: Request, ws: WS, slug: str):
    load_project(ws, slug)
    try:
        _, missing = await asyncio.to_thread(stitch_project, ws, slug)
    except StitchError as exc:
        return back(f"/p/{slug}", err=f"Stitch failed: {exc}")
    msg = "Final video exported" + (f" (skipped shots without a take: {', '.join(missing)})" if missing else "")
    return back(f"/p/{slug}#export", msg=msg)


# ----- the shot list of a project page (refreshed while runs are in progress) -----------
@router.get("/p/{slug}/shots", response_class=HTMLResponse)
def shots_list(request: Request, ws: WS, slug: str):
    project = load_project(ws, slug)
    return render(request, "_shots.html", project=project, summaries=summaries_of(ws, project))


@router.post("/p/{slug}/shots/order")
def order_shots(request: Request, ws: WS, slug: str, order: Annotated[str, Form()]):
    """A new order of the shots (ids, comma-separated), as sent by drag and drop on the project page."""
    try:
        with ws.edit(slug) as project:
            project.shots = merge_media_order(project.shots, order)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if request.headers.get("x-fetch"):
        return {"ok": True}
    return back(f"/p/{slug}#shots")


# ----- trash --------------------------------------------------------------------------
@router.post("/trash/empty")
def empty_project_trash(request: Request, ws: WS):
    return back("/", msg=f"Emptied the trash ({ws.empty_trash()} item(s))")


@router.post("/trash/{entry_id}/restore")
def restore_project(request: Request, ws: WS, entry_id: str):
    entry = entry_or_404(ws, None, entry_id)
    try:
        restored = ws.restore(None, entry_id)
    except OSError as exc:
        return back("/", err=f"Could not restore {entry.title}: {exc}")
    return back(f"/p/{Path(restored.original).name}", msg=f"Restored project {entry.title}")


@router.post("/trash/{entry_id}/purge")
def purge_project(request: Request, ws: WS, entry_id: str):
    entry = entry_or_404(ws, None, entry_id)
    ws.purge(None, entry_id)
    return back("/", msg=f"Deleted {entry.title} for good")


@router.post("/p/{slug}/trash/empty")
def empty_trash(request: Request, ws: WS, slug: str):
    load_project(ws, slug)
    return back(f"/p/{slug}#trash", msg=f"Emptied the trash ({ws.empty_trash(slug)} item(s))")


@router.post("/p/{slug}/trash/{entry_id}/restore")
def restore_item(request: Request, ws: WS, slug: str, entry_id: str):
    load_project(ws, slug)
    entry = entry_or_404(ws, slug, entry_id)
    try:
        if entry.kind == "shot":
            ws.restore_shot(slug, entry_id)
            return back(f"/p/{slug}#shots", msg=f"Restored shot {entry.title}")
        ws.restore_run(slug, entry_id)
    except OSError as exc:
        return back(f"/p/{slug}#trash", err=f"Could not restore {entry.title}: {exc}")
    return back(f"/p/{slug}/shots/{entry.meta['shot_id']}", msg=f"Restored take {entry.title}")


@router.post("/p/{slug}/trash/{entry_id}/purge")
def purge_item(request: Request, ws: WS, slug: str, entry_id: str):
    load_project(ws, slug)
    entry = entry_or_404(ws, slug, entry_id)
    ws.purge(slug, entry_id)
    return back(f"/p/{slug}#trash", msg=f"Deleted {entry.title} for good")
