"""FastAPI dependencies: the app's services, and the project / shot / run a request is about."""

from __future__ import annotations

import re
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from ..codegen import CodeGenerator
from ..codejobs import CodeJobRunner
from ..config import Settings
from ..edit.jobs import EditJobRunner
from ..jobs import JobManager
from ..models import Engine, Project, Run, Shot
from ..renderers import Renderer
from ..renderers.threejs import ThreeJSRenderer
from ..store import ProjectBroken, ProjectNotFound, Workspace

ID_PATTERN = re.compile(r"[\w-]+")
ID_PARAMS = ("shot_id", "run_id", "media_id", "asset_id", "job_id", "entry_id", "cue_id", "cut_id", "insertion_id")


def get_ws(request: Request) -> Workspace:
    return request.app.state.ws


def get_jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_codegen(request: Request) -> CodeGenerator:
    return request.app.state.codegen


def get_code_jobs(request: Request) -> CodeJobRunner:
    return request.app.state.code_jobs


def get_edit_jobs(request: Request) -> EditJobRunner:
    return request.app.state.edit_jobs


def get_renderers(request: Request) -> dict[Engine, Renderer]:
    return request.app.state.jobs.renderers


def get_threejs(request: Request) -> ThreeJSRenderer:
    return request.app.state.threejs


def get_project(request: Request, slug: str) -> Project:
    """The project named in the path; 404 when missing, 409 with the reason when its file cannot be read."""
    return load_project(request.app.state.ws, slug)


def valid_ids(request: Request) -> None:
    """Path ids are plain identifiers: anything else (e.g. `..`) is not something that can exist."""
    for key in ID_PARAMS:
        value = request.path_params.get(key)
        if value is not None and not ID_PATTERN.fullmatch(value):
            raise HTTPException(404, f"{key.replace('_', ' ')} not found")


def load_project(ws: Workspace, slug: str) -> Project:
    try:
        return ws.load(slug)
    except ProjectNotFound:
        raise HTTPException(404, "project not found") from None
    except ProjectBroken as exc:
        raise HTTPException(409, f"project.yaml of '{exc.slug}' cannot be read: {exc.error}. "
                                 f"Fix the file ({exc.path}) and reload.") from None


def shot_or_404(project: Project, shot_id: str) -> Shot:
    try:
        return project.shot(shot_id)
    except KeyError:
        raise HTTPException(404, "shot not found") from None


def run_or_404(ws: Workspace, slug: str, shot_id: str, run_id: str) -> Run:
    try:
        return ws.load_run(slug, shot_id, run_id)
    except FileNotFoundError:
        raise HTTPException(404, "take not found") from None


def shot_url(slug: str, shot_id: str) -> str:
    return f"/p/{slug}/shots/{shot_id}"


WS = Annotated[Workspace, Depends(get_ws)]
Jobs = Annotated[JobManager, Depends(get_jobs)]
Settings_ = Annotated[Settings, Depends(get_settings)]
CodeGen = Annotated[CodeGenerator, Depends(get_codegen)]
CodeJobs = Annotated[CodeJobRunner, Depends(get_code_jobs)]
EditJobs = Annotated[EditJobRunner, Depends(get_edit_jobs)]
Renderers = Annotated[dict[Engine, Renderer], Depends(get_renderers)]
ThreeJS = Annotated[ThreeJSRenderer, Depends(get_threejs)]
ProjectOf = Annotated[Project, Depends(get_project)]
