"""Scene code of code-driven shots: the editor's save endpoint, LLM generation as a background job that
streams its reply, the live Three.js preview and the Blender still-frame preview."""

from __future__ import annotations

import re
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from ...models import Engine, RenderSettings, new_id
from ...renderers import RenderError
from ...renderers.blender import BlenderTools
from ..deps import WS, CodeGen, CodeJobs, Jobs, ThreeJS, load_project, shot_or_404, shot_url
from ..flash import back
from ..forms import safe_render
from ..templating import render

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def code_shot(ws, slug: str, shot_id: str):
    project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    if not shot.engine.is_code:
        raise HTTPException(400, "this shot uses Seedance, not generated code")
    return project, shot


def job_or_404(code_jobs, slug: str, shot_id: str, job_id: str):
    job = code_jobs.get(job_id)
    if job is None or job.slug != slug or job.shot_id != shot_id:
        raise HTTPException(404, "no such job (the app may have been restarted since)")
    return job


# ----- LLM code generation as a background job ------------------------------------------
@router.post("/p/{slug}/shots/{shot_id}/code/generate")
async def generate_code(request: Request, slug: str, shot_id: str, ws: WS, codegen: CodeGen,
                        code_jobs: CodeJobs, feedback: Annotated[str, Form()] = ""):
    """Start the LLM on the shot's code and return at once; the reply streams into the Code tab.

    With code on disk, the text revises it; without code (or with an empty box) the code is written from
    scratch, and any text is passed along as extra instructions.
    """
    project, shot = code_shot(ws, slug, shot_id)
    url = shot_url(slug, shot_id) + "#code"
    settings_ = safe_render(shot, project)
    if settings_ is None:
        return back(url, err="Fix the render settings first")
    if not codegen.ready:
        return back(url, err="The LLM is not configured; set LLM_API_KEY in .env")
    current = ws.read_scene(slug, shot)
    revising = bool(feedback.strip() and current.strip())
    if not (shot.prompt.strip() or shot.script_text.strip() or feedback.strip()):
        return back(url, err="Write a prompt for the shot first")
    if code_jobs.active(slug, shot.id) is not None:
        message = "The LLM is already writing code for this shot; wait for it or cancel it"
        if request.headers.get("x-fetch"):
            return JSONResponse({"error": message}, status_code=409)
        return back(url, err=message)
    job = await code_jobs.start(project, shot, settings_, feedback)
    if request.headers.get("x-fetch"):
        return JSONResponse({"job": job.snapshot()}, status_code=202)
    return back(url, msg=f"{'Code revision' if revising else 'Code generation'} started: "
                         "the reply streams into the Code tab")


@router.get("/p/{slug}/shots/{shot_id}/code/jobs/{job_id}/events")
async def job_events(request: Request, slug: str, shot_id: str, job_id: str, ws: WS, code_jobs: CodeJobs):
    job = job_or_404(code_jobs, slug, shot_id, job_id)
    return StreamingResponse(code_jobs.events(job), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/p/{slug}/shots/{shot_id}/code/jobs/{job_id}/cancel")
async def cancel_job(request: Request, slug: str, shot_id: str, job_id: str, ws: WS, code_jobs: CodeJobs):
    job = job_or_404(code_jobs, slug, shot_id, job_id)
    cancelled = await code_jobs.cancel(job_id)
    if request.headers.get("x-fetch"):
        return JSONResponse({"ok": cancelled, "job": job.snapshot()})
    return back(shot_url(slug, shot_id) + "#code", msg="Cancelled the LLM" if cancelled else None,
                warn=None if cancelled else "Nothing to cancel: the job had already finished")


# ----- the editor's save endpoint ----------------------------------------------------------
@router.post("/p/{slug}/shots/{shot_id}/code")
def save_code(request: Request, slug: str, shot_id: str, ws: WS, code: Annotated[str, Form()] = "",
              version: Annotated[str, Form()] = "", force: Annotated[str, Form()] = ""):
    """Save the scene code from the Code tab: JSON for the editor's in-place save, a redirect otherwise.

    `version` is the scene version the editor loaded. If the file changed since (LLM generation, revision or
    auto-repair), the save is refused unless `force` is set, so a stale page cannot wipe newer code.
    """
    _, shot = code_shot(ws, slug, shot_id)
    fetch = bool(request.headers.get("x-fetch"))
    current = ws.scene_version(slug, shot)
    if version and version != current and not force:
        if fetch:
            return JSONResponse({"ok": False, "conflict": True, "version": current}, status_code=409)
        return back(shot_url(slug, shot_id) + "#code",
                    err="The code changed since you opened it (LLM or auto-repair); your edit was not saved")
    path = ws.write_scene(slug, shot, code.replace("\r\n", "\n"))
    if fetch:
        return {"ok": True, "bytes": path.stat().st_size, "lines": code.count("\n") + 1 if code else 0,
                "version": ws.scene_version(slug, shot)}
    return back(shot_url(slug, shot_id) + "#code", msg="Code saved")


@router.get("/p/{slug}/shots/{shot_id}/code/version")
def code_version(slug: str, shot_id: str, ws: WS):
    _, shot = code_shot(ws, slug, shot_id)
    return JSONResponse({"version": ws.scene_version(slug, shot)}, headers={"Cache-Control": "no-store"})


@router.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/restore-code")
def restore_code(request: Request, slug: str, shot_id: str, run_id: str, ws: WS):
    """Put the code a take was rendered with back into the shot's scene file."""
    _, shot = code_shot(ws, slug, shot_id)
    run = ws.load_run(slug, shot_id, run_id) if re.fullmatch(r"[\w-]+", run_id) else None
    if run is None or not run.code_file or run.engine != shot.engine:
        return back(shot_url(slug, shot_id) + "#code", err="That take has no code for this engine")
    source = ws.run_file(slug, shot_id, run_id, run.code_file)
    ws.write_scene(slug, shot, source.read_text(encoding="utf-8"))
    return back(shot_url(slug, shot_id) + "#code", msg=f"Restored the code of take {run_id}")


@router.get("/p/{slug}/shots/{shot_id}/code/raw")
def raw_code(slug: str, shot_id: str, ws: WS):
    _, shot = code_shot(ws, slug, shot_id)
    media = "text/javascript" if shot.engine == Engine.THREEJS else "text/x-python"
    return Response(ws.read_scene(slug, shot), media_type=media, headers={"Cache-Control": "no-store"})


# ----- previews --------------------------------------------------------------------------
@router.get("/p/{slug}/shots/{shot_id}/threejs/live", response_class=HTMLResponse)
def threejs_live(request: Request, slug: str, shot_id: str, ws: WS, threejs: ThreeJS, run: str | None = None):
    project, shot = code_shot(ws, slug, shot_id)
    if shot.engine != Engine.THREEJS:
        raise HTTPException(400, "not a Three.js shot")
    settings_ = safe_render(shot, project) or RenderSettings()
    src = f"{shot_url(slug, shot_id)}/code/raw"
    assets = {a.name: f"/files/{slug}/assets/{quote(a.file)}" for a in shot.assets if a.role.in_scene}
    if run:
        if not re.fullmatch(r"[\w-]+", run):
            raise HTTPException(400, "invalid run id")
        r = ws.load_run(slug, shot_id, run)
        src = f"/files/{slug}/renders/{shot_id}/{run}/{r.code_file or 'scene.js'}"
        settings_ = r.render or settings_
    return HTMLResponse(threejs.html(settings_, f"{src}?v={new_id()}", mode="live", assets=assets),
                        headers={"Cache-Control": "no-store"})


@router.post("/p/{slug}/shots/{shot_id}/code/preview-frame")
async def preview_frame(request: Request, slug: str, shot_id: str, ws: WS, jobs: Jobs,
                        frame: Annotated[int, Form()] = 1):
    """Render one low-resolution frame of the saved scene code with Blender (the Code tab shows it)."""
    project, shot = code_shot(ws, slug, shot_id)
    if shot.engine != Engine.BLENDER:
        raise HTTPException(400, "only Blender shots have a still preview")
    renderer = jobs.renderers.get(Engine.BLENDER)
    if not isinstance(renderer, BlenderTools):
        return render(request, "_preview_frame.html", error="The Blender renderer is not available")
    code = ws.read_scene(slug, shot)
    if not code.strip():
        return render(request, "_preview_frame.html", error="No code yet: generate or write some first")
    settings_ = safe_render(shot, project) or RenderSettings()
    assets = {a.name: ws.assets_dir(slug) / a.file for a in shot.assets if a.role.in_scene}
    shot_dir = ws.renders_dir(slug) / shot.id  # Blender does not create the folder for the image itself
    shot_dir.mkdir(parents=True, exist_ok=True)
    try:
        await renderer.preview_frame(code, settings_, shot_dir, assets, frame=frame)
    except RenderError as exc:
        return render(request, "_preview_frame.html", error=f"The preview failed: {exc}", log=exc.log[-1500:])
    return render(request, "_preview_frame.html", frame=frame,
                  image=f"/files/{slug}/renders/{shot_id}/preview.png?v={new_id()}")
