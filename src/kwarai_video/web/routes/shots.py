"""Shots: creating, reordering, duplicating, deleting, the shot editor and its live validation preview."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from ...assets import ALL_EXTS
from ...models import ENGINE_LABELS, AssetRole, Engine, Project, Shot, new_id, unknown_keys
from ...payload import PayloadError, build_payload, prompt_labels, redact
from ..deps import WS, CodeJobs, ThreeJS, load_project, shot_or_404, shot_url
from ..flash import back
from ..forms import (
    STALE_SHOT,
    StaleForm,
    apply_shot_form,
    check_rev,
    safe_merge,
    safe_render,
    shot_form_sent,
    shot_rev,
)
from ..templating import render

router = APIRouter()


class _PreviewUploader:
    """Stand-in uploader for previews: shows where an upload would happen, uploads nothing."""

    available = True

    def upload(self, path: Path) -> str:
        return f"<uploaded: {path.name}>"


@router.post("/p/{slug}/shots")
def add_shot(request: Request, ws: WS, slug: str):
    with ws.edit(slug) as project:
        shot = Shot(title=f"Shot {len(project.shots) + 1}", engine=project.default_engine)
        project.shots.append(shot)
    return back(shot_url(slug, shot.id))


@router.post("/p/{slug}/shots/{shot_id}/move")
def move_shot(request: Request, ws: WS, slug: str, shot_id: str, direction: Annotated[str, Form()]):
    with ws.edit(slug) as project:
        shot_or_404(project, shot_id)
        i = project.shot_index(shot_id)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(project.shots):
            project.shots[i], project.shots[j] = project.shots[j], project.shots[i]
    return back(f"/p/{slug}#shots")


@router.post("/p/{slug}/shots/{shot_id}/duplicate")
def duplicate_shot(request: Request, ws: WS, slug: str, shot_id: str):
    with ws.edit(slug) as project:
        shot = shot_or_404(project, shot_id)
        copy = shot.model_copy(deep=True, update={"id": new_id(), "title": shot.title + " (copy)",
                                                  "selected_run": None})
        for m in copy.media:
            m.id = new_id()
        for a in copy.assets:
            a.id = new_id()
        project.shots.insert(project.shot_index(shot_id) + 1, copy)
    ws.copy_scenes(slug, shot_id, copy.id)
    return back(shot_url(slug, copy.id), msg="Shot duplicated")


@router.post("/p/{slug}/shots/{shot_id}/delete")
def delete_shot(request: Request, ws: WS, slug: str, shot_id: str):
    project = load_project(ws, slug)
    title = shot_or_404(project, shot_id).title
    entry = ws.trash_shot(slug, shot_id)
    return back(f"/p/{slug}#shots", msg=f"Deleted shot {title}",
                action={"label": "Undo", "url": f"/p/{slug}/trash/{entry.id}/restore"})


@router.get("/p/{slug}/shots/{shot_id}", response_class=HTMLResponse)
def shot_page(request: Request, slug: str, shot_id: str, ws: WS, code_jobs: CodeJobs, threejs: ThreeJS):
    project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    idx = project.shot_index(shot_id)
    code = ws.read_scene(slug, shot) if shot.engine.is_code else ""
    attached = {a.file for a in shot.assets}
    project_files = sorted(f.name for f in ws.assets_dir(slug).glob("*")
                           if f.suffix.lower() in ALL_EXTS and f.name not in attached) if shot.engine.is_code else []
    editor_config = None
    job = code_jobs.latest(slug, shot.id) if shot.engine.is_code else None
    if shot.engine.is_code:
        settings_ = request.app.state.settings
        editor_config = {
            "language": "python" if shot.engine == Engine.BLENDER else "javascript",
            "engine": shot.engine.value,
            "saveUrl": f"{shot_url(slug, shot_id)}/code",
            "sceneFile": f"scenes/{shot.id}{shot.engine.code_ext}",
            "version": ws.scene_version(slug, shot),
            "monacoBase": f"{settings_.monaco_cdn.rstrip('/')}/monaco-editor@{settings_.monaco_version}/min",
            "threeUrl": threejs.import_map()["imports"]["three"],
            "assets": [{"name": a.name, "role": a.role.value, "file": a.file} for a in shot.assets if a.role.in_scene],
        }
    return render(request, "shot.html", project=project, shot=shot, idx=idx, code=code,
                  project_files=project_files, editor_config=editor_config,
                  job=job.snapshot() if job is not None else None, unknown=unknown_keys(shot),
                  labels=prompt_labels(shot), effective=safe_merge(shot, project),
                  effective_render=safe_render(shot, project), rev=shot_rev(shot))


@router.post("/p/{slug}/shots/{shot_id}")
async def save_shot(request: Request, ws: WS, slug: str, shot_id: str):
    form = await request.form()
    try:
        with ws.edit(slug) as project:
            shot = shot_or_404(project, shot_id)
            check_rev(form, shot_rev(shot), STALE_SHOT)
            result = apply_shot_form(project, shot, form)
            engine = shot.engine
    except StaleForm as exc:
        return back(shot_url(slug, shot_id), err=str(exc))
    if result.engine_switched:
        return back(shot_url(slug, shot_id), msg=f"Shot saved; engine switched to {ENGINE_LABELS[engine]}")
    return back(shot_url(slug, shot_id), msg=None if result.error else "Shot saved", err=result.error)


@router.get("/p/{slug}/shots/{shot_id}/preview", response_class=HTMLResponse)
def shot_preview(request: Request, slug: str, shot_id: str, ws: WS):
    """The validation result for what the shot form currently holds: the form travels with the request (when the
    page sends it), is applied to a copy of the shot, and the copy is checked. Nothing is saved."""
    project: Project = load_project(ws, slug)
    shot = shot_or_404(project, shot_id)
    form = request.query_params
    if shot_form_sent(form):
        draft = shot.model_copy(deep=True)
        apply_shot_form(project, draft, form)
        shot = draft
    issues = request.app.state.jobs.validate(project, shot)
    if shot.engine.is_code:
        settings_ = safe_render(shot, project)
        prompt = None
        if settings_:
            codegen = request.app.state.codegen
            prompt = f"SYSTEM:\n{codegen.system(shot.engine, shot)}\n\nUSER:\n{codegen.brief(project, shot, settings_)}"
            refs = sum(a.role == AssetRole.REFERENCE for a in shot.assets)
            if refs and codegen.vision:
                prompt += f"\n\n(+ {refs} reference image(s) attached)"
        return render(request, "_preview.html", issues=issues, payload=prompt, payload_error=None,
                      payload_label="LLM prompt")
    payload, payload_error = None, None
    try:
        frame = "<previous shot's last frame>" if shot.continue_from_previous else None
        body = build_payload(project, shot, ws.assets_dir(slug), _PreviewUploader(), frame)
        payload = json.dumps(redact(body), indent=2, ensure_ascii=False)
    except (PayloadError, ValueError) as exc:
        payload_error = str(exc)
    return render(request, "_preview.html", issues=issues, payload=payload, payload_error=payload_error)
