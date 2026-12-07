"""Takes (runs): generating, selecting, cancelling, deleting, re-downloading; live progress and status events."""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from ...assets import asset_name as make_asset_name
from ...assets import describe_saved, write_meta
from ...jobs import AlreadyActive, ValidationFailed, chosen_run
from ...models import Engine, RunStatus
from ...renderers import LOG_FILE, NOISY_LINE, RenderError, progress, tail
from ...renderers.blender import OBJECTS_FILE, BlenderTools
from ..deps import WS, Jobs, load_project, run_or_404, shot_or_404
from ..flash import Toast
from ..flash import header as toast_header
from ..forms import STALE_SHOT, ShotForm, StaleForm, apply_shot_form, check_rev, shot_form_sent, shot_rev
from ..templating import render

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
LOG_TAIL_LINES = 30


# ----- the takes panel --------------------------------------------------------------------
def runs_partial(request: Request, ws, slug: str, shot_id: str, err: str | None = None, open_save: str | None = None,
                 toasts: Toast | Sequence[Toast] = (), events: dict[str, Any] | None = None):
    """The takes panel. `err` stays in the panel next to the Generate button; `toasts` pop up once and `events`
    are other browser events to fire (e.g. the shot's new `rev` after its form was saved)."""
    toasts = (toasts,) if isinstance(toasts, Toast) else tuple(toasts)
    project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    runs = ws.list_runs(slug, shot_id)
    take = chosen_run(shot, runs)
    manifests = {}  # saveable objects of successful Blender takes (None = not scanned yet)
    for r in runs:
        if r.engine == Engine.BLENDER and r.status == RunStatus.SUCCEEDED and r.code_file:
            path = ws.run_dir(slug, shot_id, r.id) / OBJECTS_FILE
            manifests[r.id] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    response = render(request, "_runs.html", project=project, shot=shot, runs=runs, take=take, err=err,
                      manifests=manifests, open_save=open_save)
    if toasts or events:
        response.headers.update(toast_header(*toasts, **(events or {})))
    return response


@router.get("/p/{slug}/shots/{shot_id}/runs", response_class=HTMLResponse)
def list_runs(request: Request, slug: str, shot_id: str, ws: WS):
    return runs_partial(request, ws, slug, shot_id)


@router.post("/p/{slug}/shots/{shot_id}/generate", response_class=HTMLResponse)
async def generate(request: Request, slug: str, shot_id: str, ws: WS, jobs: Jobs):
    """Save the shot form when it was sent along (the Generate button includes it), then start the run."""
    form = await request.form()
    result = ShotForm(None, False)
    saved = shot_form_sent(form)
    try:
        with ws.edit(slug) as project:
            shot = shot_or_404(project, shot_id)
            if saved:
                check_rev(form, shot_rev(shot), STALE_SHOT)
                result = apply_shot_form(project, shot, form)
    except StaleForm as exc:
        return runs_partial(request, ws, slug, shot_id, err=str(exc))
    if result.error:
        return runs_partial(request, ws, slug, shot_id, err=result.error)
    try:
        issues = await jobs.validate_async(project, shot)  # ffprobe runs off the event loop
        jobs.submit(slug, shot_id, issues)
    except AlreadyActive:
        return runs_partial(request, ws, slug, shot_id,
                            toasts=Toast("A run is already in progress for this shot", "warn"))
    except ValidationFailed as exc:
        return runs_partial(request, ws, slug, shot_id, err=f"Cannot generate: {exc}")
    what = "Rendering" if shot.engine.is_code else "Generating"
    # Having saved the form here, the page's copy of the shot is the current one: hand it the new `rev`, or its
    # next save would be refused as stale.
    return runs_partial(request, ws, slug, shot_id, toasts=Toast("Shot saved. " + what + " started" if saved
                                                                 else what + " started"),
                        events={"kw-rev": {"rev": shot_rev(shot)}} if saved else None)


@router.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/select", response_class=HTMLResponse)
def select_run(request: Request, slug: str, shot_id: str, run_id: str, ws: WS):
    with ws.edit(slug) as project:
        shot_or_404(project, shot_id).selected_run = run_id
    return runs_partial(request, ws, slug, shot_id)


@router.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/cancel", response_class=HTMLResponse)
async def cancel_run(request: Request, slug: str, shot_id: str, run_id: str, ws: WS, jobs: Jobs):
    shot_or_404(load_project(ws, slug), shot_id)
    run_or_404(ws, slug, shot_id, run_id)
    await jobs.cancel(slug, shot_id, run_id)
    return runs_partial(request, ws, slug, shot_id, toasts=Toast("Cancelled the run"))


@router.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/delete", response_class=HTMLResponse)
def delete_run(request: Request, slug: str, shot_id: str, run_id: str, ws: WS):
    project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    run = run_or_404(ws, slug, shot_id, run_id)
    toasts: Toast | Sequence[Toast] = ()
    if run.status.terminal:
        entry = ws.trash_run(slug, shot_id, run_id, selected=shot.selected_run == run_id)
        if shot.selected_run == run_id:
            with ws.edit(slug) as project:
                shot_or_404(project, shot_id).selected_run = None
        toasts = (Toast(f"Deleted take {run.id}", action={"label": "Undo",
                                                           "url": f"/p/{slug}/trash/{entry.id}/restore"}),)
    return runs_partial(request, ws, slug, shot_id, toasts=toasts)


@router.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/retry-download", response_class=HTMLResponse)
async def retry_download(request: Request, slug: str, shot_id: str, run_id: str, ws: WS, jobs: Jobs):
    run_or_404(ws, slug, shot_id, run_id)
    try:
        jobs.retry_download(slug, shot_id, run_id)
    except (ValueError, AlreadyActive) as exc:
        return runs_partial(request, ws, slug, shot_id, err=str(exc))
    return runs_partial(request, ws, slug, shot_id, toasts=Toast("Downloading the take again"))


@router.get("/p/{slug}/shots/{shot_id}/runs/{run_id}/log", response_class=HTMLResponse)
def run_log(request: Request, slug: str, shot_id: str, run_id: str, ws: WS):
    """Progress and the tail of the render log of a running take; polled while it runs."""
    project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    run = run_or_404(ws, slug, shot_id, run_id)
    text = tail(ws.run_dir(slug, shot_id, run_id) / (run.log_file or LOG_FILE), chars=40000)
    prog = progress(text)
    lines = [ln for ln in text.splitlines() if ln.strip() and not NOISY_LINE.match(ln)]
    return render(request, "_log.html", project=project, shot=shot, run=run, prog=prog,
                  pct=round(prog[0] / prog[1] * 100) if prog and prog[1] else None,
                  lines="\n".join(lines[-LOG_TAIL_LINES:]))


# ----- status events for the UI (server-sent events) --------------------------------------
async def _events(request: Request, jobs, keep: Callable):
    queue = jobs.subscribe()
    try:
        yield b": connected\n\n"
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15)
            except TimeoutError:
                if await request.is_disconnected():
                    return
                yield b": keep-alive\n\n"
                continue
            if keep(event):
                yield f"event: runs\ndata: {event.json()}\n\n".encode()
    finally:
        jobs.unsubscribe(queue)


@router.get("/p/{slug}/shots/{shot_id}/events")
async def shot_events(request: Request, slug: str, shot_id: str, ws: WS, jobs: Jobs):
    project = load_project(ws, slug)
    shot_or_404(project, shot_id)
    return StreamingResponse(_events(request, jobs, lambda e: e.slug == slug and e.shot_id == shot_id),
                             media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/p/{slug}/events")
async def project_events(request: Request, slug: str, ws: WS, jobs: Jobs):
    load_project(ws, slug)
    return StreamingResponse(_events(request, jobs, lambda e: e.slug == slug),
                             media_type="text/event-stream", headers=SSE_HEADERS)


# ----- saving objects of a Blender take as project assets ---------------------------------
def blender_take(ws, slug: str, shot_id: str, run_id: str, jobs: Jobs):
    """A successful Blender take: the run, its render settings, its code, the asset files it used, the renderer."""
    run = run_or_404(ws, slug, shot_id, run_id)
    if run.engine != Engine.BLENDER or run.status != RunStatus.SUCCEEDED or not run.code_file:
        raise HTTPException(400, "only successful Blender takes can be saved as assets")
    assert run.render is not None  # a Blender take always recorded its settings
    code = ws.run_file(slug, shot_id, run_id, run.code_file).read_text(encoding="utf-8")
    assets = {name: ws.assets_dir(slug) / file for name, file in run.assets.items()
              if (ws.assets_dir(slug) / file).is_file()}
    renderer = jobs.renderers.get(Engine.BLENDER)
    if not isinstance(renderer, BlenderTools):
        raise HTTPException(400, "the Blender renderer is not available")
    return run, run.render, code, assets, renderer


@router.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/scan-objects", response_class=HTMLResponse)
async def scan_objects(request: Request, slug: str, shot_id: str, run_id: str, ws: WS, jobs: Jobs):
    _, settings, code, assets, renderer = blender_take(ws, slug, shot_id, run_id, jobs)
    try:
        await renderer.scan_objects(code, settings, ws.run_dir(slug, shot_id, run_id), assets)
    except RenderError as exc:
        return runs_partial(request, ws, slug, shot_id, err=f"Could not list the objects: {exc}")
    return runs_partial(request, ws, slug, shot_id, open_save=run_id)


@router.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/save-asset", response_class=HTMLResponse)
async def save_asset(request: Request, slug: str, shot_id: str, run_id: str, ws: WS, jobs: Jobs):
    project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    _, settings, code, assets, renderer = blender_take(ws, slug, shot_id, run_id, jobs)
    form = await request.form()
    kind, _, name = str(form.get("target", "")).partition(":")
    formats = {str(f) for f in form.getlist("formats") if str(f) in ("blend", "glb")}
    if kind not in ("collection", "object") or not name:
        return runs_partial(request, ws, slug, shot_id, err="Choose an object to save", open_save=run_id)
    if not formats:
        return runs_partial(request, ws, slug, shot_id, err="Choose at least one format (.blend or .glb)",
                            open_save=run_id)
    stem = make_asset_name(str(form.get("asset_name", "")).strip() or name, set())
    keep_animation = form.get("keep_animation") == "on"
    note = str(form.get("note", "")).strip()
    note = note or f"{name}, saved from shot \u201c{shot.title}\u201d"
    with tempfile.TemporaryDirectory(prefix="kwarai-asset-") as tmp:
        try:
            outputs, summary = await renderer.export_asset(
                code, settings, assets, kind, name, stem, formats, keep_animation, Path(tmp),
                recenter=form.get("recenter") == "on")
        except RenderError as exc:
            return runs_partial(request, ws, slug, shot_id, err=f"Saving failed: {exc}\n{exc.log[-1500:]}")
        saved = []
        for fmt, path in sorted(outputs.items()):
            with open(path, "rb") as fh:
                filename = ws.import_asset(slug, path.name, fh)
            write_meta(ws.asset_path(slug, filename), describe_saved(summary, fmt, stem), note,
                       source={"shot": shot.id, "take": run_id, "kind": kind, "name": name})
            saved.append(filename)
    return runs_partial(request, ws, slug, shot_id, open_save=run_id,
                        toasts=Toast("Saved " + " and ".join(saved) + " to the project's assets. Attach it from the "
                                    "Scene assets panel of any shot (\u201cAttach a project file\u201d)."))
