"""FastAPI web UI for editing projects and driving Seedance generations."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from ..config import Settings, get_settings
from ..jobs import JobManager, ValidationFailed, chosen_run
from ..media import kind_for_path
from ..models import (
    MODE_LABELS, MODEL_LABELS, RATIOS, RESOLUTIONS, MediaKind, MediaRef, MediaSource, ModelVariant, OutputParams,
    ParamOverrides, Role, RunStatus, Shot, ShotMode, new_id,
)
from ..payload import PayloadError, build_payload, prompt_labels, redact
from ..seedance import SeedanceClient
from ..stitch import StitchError, stitch_project
from ..store import Workspace
from ..uploader import NullUploader, make_uploader
from ..validation import default_role, normalize_roles, validate_shot

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(
    MODE_LABELS=MODE_LABELS, MODEL_LABELS=MODEL_LABELS, RATIOS=RATIOS, RESOLUTIONS=RESOLUTIONS,
    ModelVariant=ModelVariant, ShotMode=ShotMode, Role=Role, MediaKind=MediaKind, MediaSource=MediaSource,
    RunStatus=RunStatus, quote=quote,
)

ROLE_LABELS = {
    Role.FIRST_FRAME: "First frame", Role.LAST_FRAME: "Last frame", Role.REFERENCE_IMAGE: "Reference image",
    Role.REFERENCE_VIDEO: "Reference video", Role.REFERENCE_AUDIO: "Reference audio",
}
templates.env.globals["ROLE_LABELS"] = ROLE_LABELS


def create_app(settings: Settings | None = None, client: SeedanceClient | None = None) -> FastAPI:
    settings = settings or get_settings()
    ws = Workspace(settings.workspace)
    try:
        uploader = make_uploader(settings)
        uploader_error = None
    except RuntimeError as exc:
        uploader, uploader_error = NullUploader(), str(exc)
    client = client or SeedanceClient(settings.ark_api_key, settings.ark_base_url)
    jobs = JobManager(ws, client, uploader, settings.max_concurrency, settings.poll_interval)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await jobs.start()
        yield
        await jobs.stop()
        await client.aclose()

    app = FastAPI(title="kwarai-video", lifespan=lifespan)
    app.state.ws, app.state.jobs, app.state.settings = ws, jobs, settings
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    status = {
        "api_key": bool(settings.ark_api_key),
        "uploader": uploader.available,
        "uploader_error": uploader_error,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "workspace": str(ws.root),
    }

    def render(request: Request, name: str, **ctx):
        ctx.setdefault("msg", request.query_params.get("msg"))
        ctx.setdefault("err", request.query_params.get("err"))
        return templates.TemplateResponse(request, name, {"status": status, **ctx})

    def back(url: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
        if msg:
            url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
        if err:
            url += ("&" if "?" in url else "?") + "err=" + quote(err)
        return RedirectResponse(url, status_code=303)

    def load(slug: str):
        try:
            return ws.load(slug)
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "project not found")

    def get_shot(project, shot_id: str) -> Shot:
        try:
            return project.shot(shot_id)
        except KeyError:
            raise HTTPException(404, "shot not found")

    def shot_url(slug: str, shot_id: str) -> str:
        return f"/p/{slug}/shots/{shot_id}"

    def shot_summary(slug: str, shot: Shot) -> dict:
        runs = ws.list_runs(slug, shot.id)
        take = chosen_run(shot, runs)
        active = [r for r in runs if not r.status.terminal]
        return {"runs": len(runs), "take": take, "active": active, "last": runs[0] if runs else None}

    # ----- projects ----------------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return render(request, "index.html", projects=ws.list_projects())

    @app.post("/projects")
    def create_project(name: Annotated[str, Form()], description: Annotated[str, Form()] = ""):
        if not name.strip():
            return back("/", err="Project name is required")
        project = ws.create_project(name.strip(), description.strip())
        return back(f"/p/{project.slug}")

    @app.post("/p/{slug}/delete")
    def delete_project(slug: str):
        load(slug)
        ws.delete(slug)
        return back("/", msg=f"Deleted project {slug}")

    @app.get("/p/{slug}", response_class=HTMLResponse)
    def project_page(request: Request, slug: str):
        project = load(slug)
        summaries = {s.id: shot_summary(slug, s) for s in project.shots}
        final = ws.exports_dir(slug) / "final.mp4"
        return render(request, "project.html", project=project, summaries=summaries,
                      final_exists=final.exists())

    @app.post("/p/{slug}/meta")
    def save_meta(slug: str, name: Annotated[str, Form()], description: Annotated[str, Form()] = "",
                  script: Annotated[str, Form()] = ""):
        project = load(slug)
        project.name, project.description, project.script = name.strip() or project.name, description, script
        ws.save(project)
        return back(f"/p/{slug}", msg="Project saved")

    @app.post("/p/{slug}/defaults")
    async def save_defaults(request: Request, slug: str):
        project = load(slug)
        form = await request.form()
        try:
            project.default_params = OutputParams.model_validate(_params_from_form(form, inherit=False))
        except ValidationError as exc:
            return back(f"/p/{slug}", err=_first_error(exc))
        ws.save(project)
        return back(f"/p/{slug}", msg="Default output parameters saved")

    @app.post("/p/{slug}/split")
    def split_script(slug: str, script: Annotated[str | None, Form()] = None):
        project = load(slug)
        if script is not None:
            project.script = script
        parts = split_into_shots(project.script)
        if not parts:
            return back(f"/p/{slug}", err="The script is empty")
        for title, text in parts:
            project.shots.append(Shot(title=title, script_text=text, prompt=text))
        ws.save(project)
        return back(f"/p/{slug}", msg=f"Added {len(parts)} shots from the script")

    @app.post("/p/{slug}/generate-all")
    async def generate_all(slug: str):
        load(slug)
        started, skipped = jobs.submit_pending(slug)
        err = "; ".join(f"{s.title}: {m}" for s, m in skipped) or None
        return back(f"/p/{slug}", msg=f"Started {len(started)} generation(s)", err=err)

    @app.post("/p/{slug}/stitch")
    async def stitch(slug: str):
        load(slug)
        try:
            _, missing = await asyncio.to_thread(stitch_project, ws, slug)
        except StitchError as exc:
            return back(f"/p/{slug}", err=f"Stitch failed: {exc}")
        msg = "Final video exported" + (f" (skipped shots without a take: {', '.join(missing)})" if missing else "")
        return back(f"/p/{slug}#export", msg=msg)

    # ----- shots -------------------------------------------------------------------------
    @app.post("/p/{slug}/shots")
    def add_shot(slug: str):
        project = load(slug)
        shot = Shot(title=f"Shot {len(project.shots) + 1}")
        project.shots.append(shot)
        ws.save(project)
        return back(shot_url(slug, shot.id))

    @app.post("/p/{slug}/shots/{shot_id}/move")
    def move_shot(slug: str, shot_id: str, direction: Annotated[str, Form()]):
        project = load(slug)
        i = project.shot_index(shot_id)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(project.shots):
            project.shots[i], project.shots[j] = project.shots[j], project.shots[i]
            ws.save(project)
        return back(f"/p/{slug}#shots")

    @app.post("/p/{slug}/shots/{shot_id}/duplicate")
    def duplicate_shot(slug: str, shot_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        copy = shot.model_copy(deep=True, update={"id": new_id(), "title": shot.title + " (copy)",
                                                   "selected_run": None})
        for m in copy.media:
            m.id = new_id()
        project.shots.insert(project.shot_index(shot_id) + 1, copy)
        ws.save(project)
        return back(shot_url(slug, copy.id), msg="Shot duplicated")

    @app.post("/p/{slug}/shots/{shot_id}/delete")
    def delete_shot(slug: str, shot_id: str):
        project = load(slug)
        project.shots = [s for s in project.shots if s.id != shot_id]
        ws.save(project)
        shutil.rmtree(ws.renders_dir(slug) / shot_id, ignore_errors=True)
        return back(f"/p/{slug}#shots", msg="Shot deleted")

    @app.get("/p/{slug}/shots/{shot_id}", response_class=HTMLResponse)
    def shot_page(request: Request, slug: str, shot_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        idx = project.shot_index(shot_id)
        return render(request, "shot.html", project=project, shot=shot, idx=idx,
                      labels=prompt_labels(shot), effective=_safe_merge(shot, project))

    @app.post("/p/{slug}/shots/{shot_id}")
    async def save_shot(request: Request, slug: str, shot_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        form = await request.form()
        shot.title = str(form.get("title", shot.title)).strip() or shot.title
        shot.script_text = str(form.get("script_text", ""))
        shot.prompt = str(form.get("prompt", ""))
        shot.notes = str(form.get("notes", ""))
        shot.continue_from_previous = form.get("continue_from_previous") == "on"
        new_mode = ShotMode(str(form.get("mode", shot.mode)))
        if new_mode != shot.mode:
            shot.mode = new_mode
            normalize_roles(shot)
        try:
            overrides = ParamOverrides.model_validate(_params_from_form(form, inherit=True))
            overrides.merged(project.default_params)
        except (ValidationError, ValueError) as exc:
            ws.save(project)
            return back(shot_url(slug, shot_id), err=_first_error(exc))
        shot.params = overrides
        ws.save(project)
        return back(shot_url(slug, shot_id), msg="Shot saved")

    @app.get("/p/{slug}/shots/{shot_id}/preview", response_class=HTMLResponse)
    def shot_preview(request: Request, slug: str, shot_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        issues = validate_shot(project, shot, ws.assets_dir(slug), uploader.available)
        payload, payload_error = None, None
        try:
            frame = "<previous shot's last frame>" if shot.continue_from_previous else None
            body = build_payload(project, shot, ws.assets_dir(slug), _PreviewUploader(), frame)
            payload = json.dumps(redact(body), indent=2, ensure_ascii=False)
        except (PayloadError, ValueError) as exc:
            payload_error = str(exc)
        return render(request, "_preview.html", issues=issues, payload=payload, payload_error=payload_error)

    # ----- media -------------------------------------------------------------------------
    @app.post("/p/{slug}/shots/{shot_id}/media/upload")
    def upload_media(slug: str, shot_id: str, files: Annotated[list[UploadFile], File()]):
        project = load(slug)
        shot = get_shot(project, shot_id)
        added, rejected = 0, []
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
        ws.save(project)
        err = f"Unsupported file type: {', '.join(rejected)}" if rejected else None
        return back(shot_url(slug, shot_id) + "#media", msg=f"Added {added} file(s)" if added else None, err=err)

    @app.post("/p/{slug}/shots/{shot_id}/media/link")
    def link_media(slug: str, shot_id: str, kind: Annotated[MediaKind, Form()],
                   source: Annotated[MediaSource, Form()], value: Annotated[str, Form()],
                   label: Annotated[str, Form()] = ""):
        project = load(slug)
        shot = get_shot(project, shot_id)
        value = value.strip()
        if not value:
            return back(shot_url(slug, shot_id) + "#media", err="A URL or asset id is required")
        shot.media.append(MediaRef(kind=kind, source=source, value=value, label=label.strip(),
                                   role=default_role(shot.mode, kind, shot.media)))
        _auto_mode(shot)
        ws.save(project)
        return back(shot_url(slug, shot_id) + "#media")

    @app.post("/p/{slug}/shots/{shot_id}/media/{media_id}/role")
    def set_role(slug: str, shot_id: str, media_id: str, role: Annotated[Role, Form()]):
        project = load(slug)
        shot = get_shot(project, shot_id)
        for m in shot.media:
            if m.id == media_id:
                m.role = role
        ws.save(project)
        return back(shot_url(slug, shot_id) + "#media")

    @app.post("/p/{slug}/shots/{shot_id}/media/{media_id}/move")
    def move_media(slug: str, shot_id: str, media_id: str, direction: Annotated[str, Form()]):
        project = load(slug)
        shot = get_shot(project, shot_id)
        i = next((k for k, m in enumerate(shot.media) if m.id == media_id), None)
        if i is not None:
            j = i - 1 if direction == "up" else i + 1
            if 0 <= j < len(shot.media):
                shot.media[i], shot.media[j] = shot.media[j], shot.media[i]
                ws.save(project)
        return back(shot_url(slug, shot_id) + "#media")

    @app.post("/p/{slug}/shots/{shot_id}/media/{media_id}/delete")
    def delete_media(slug: str, shot_id: str, media_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        shot.media = [m for m in shot.media if m.id != media_id]
        ws.save(project)
        return back(shot_url(slug, shot_id) + "#media")

    # ----- runs --------------------------------------------------------------------------
    def runs_partial(request: Request, slug: str, shot_id: str, err: str | None = None):
        project = load(slug)
        shot = get_shot(project, shot_id)
        runs = ws.list_runs(slug, shot_id)
        take = chosen_run(shot, runs)
        polling = any(not r.status.terminal for r in runs)
        return render(request, "_runs.html", project=project, shot=shot, runs=runs, take=take,
                      polling=polling, err=err)

    @app.get("/p/{slug}/shots/{shot_id}/runs", response_class=HTMLResponse)
    def list_runs(request: Request, slug: str, shot_id: str):
        return runs_partial(request, slug, shot_id)

    @app.post("/p/{slug}/shots/{shot_id}/generate", response_class=HTMLResponse)
    async def generate(request: Request, slug: str, shot_id: str):
        load(slug)
        err = None
        try:
            jobs.submit(slug, shot_id)
        except ValidationFailed as exc:
            err = f"Cannot generate: {exc}"
        return runs_partial(request, slug, shot_id, err=err)

    @app.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/select", response_class=HTMLResponse)
    def select_run(request: Request, slug: str, shot_id: str, run_id: str):
        project = load(slug)
        get_shot(project, shot_id).selected_run = run_id
        ws.save(project)
        return runs_partial(request, slug, shot_id)

    @app.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/cancel", response_class=HTMLResponse)
    async def cancel_run(request: Request, slug: str, shot_id: str, run_id: str):
        await jobs.cancel(slug, shot_id, run_id)
        return runs_partial(request, slug, shot_id)

    @app.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/delete", response_class=HTMLResponse)
    def delete_run(request: Request, slug: str, shot_id: str, run_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        run = ws.load_run(slug, shot_id, run_id)
        if run.status.terminal:
            shutil.rmtree(ws.run_dir(slug, shot_id, run_id), ignore_errors=True)
            if shot.selected_run == run_id:
                shot.selected_run = None
                ws.save(project)
        return runs_partial(request, slug, shot_id)

    # ----- files -------------------------------------------------------------------------
    @app.get("/files/{slug}/assets/{name}")
    def asset_file(slug: str, name: str):
        return _file(ws.asset_path(slug, name))

    @app.get("/files/{slug}/renders/{shot_id}/{run_id}/{name}")
    def render_file(slug: str, shot_id: str, run_id: str, name: str):
        return _file(ws.run_file(slug, shot_id, run_id, name))

    @app.get("/files/{slug}/final.mp4")
    def final_file(slug: str):
        return _file(ws.exports_dir(slug) / "final.mp4", download=f"{slug}.mp4")

    return app


# ----- helpers -----------------------------------------------------------------------------
class _PreviewUploader:
    """Stand-in uploader for previews: shows where an upload would happen, uploads nothing."""

    available = True

    def upload(self, path: Path) -> str:
        return f"<uploaded: {path.name}>"


PARAM_FIELDS = ["model", "resolution", "ratio", "duration", "seed"]
BOOL_FIELDS = ["generate_audio", "watermark", "return_last_frame"]


def _params_from_form(form, inherit: bool) -> dict:
    data: dict = {}
    for f in PARAM_FIELDS:
        v = str(form.get(f, "")).strip()
        if v == "" and inherit:
            continue
        if v != "":
            data[f] = v
    for f in BOOL_FIELDS:
        v = str(form.get(f, "")).strip()
        if inherit:
            if v in ("true", "false"):
                data[f] = v == "true"
        else:
            data[f] = v in ("on", "true")
    return data


def _first_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        e = exc.errors()[0]
        return str(e.get("msg", exc)).removeprefix("Value error, ")
    return str(exc)


def _safe_merge(shot: Shot, project):
    try:
        return shot.params.merged(project.default_params)
    except ValueError:
        return None


def _auto_mode(shot: Shot) -> None:
    """Switch a text-only shot to a sensible mode once media is attached."""
    if shot.mode == ShotMode.TEXT and shot.media:
        shot.mode = ShotMode.REFERENCE
        normalize_roles(shot)


def _file(path: Path, download: str | None = None):
    if not path.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(path, filename=download) if download else FileResponse(path)


def split_into_shots(script: str) -> list[tuple[str, str]]:
    """Split a script into (title, text) chunks on markdown headings, or on blank lines."""
    script = script.strip()
    if not script:
        return []
    if re.search(r"^#{1,3}\s+\S", script, flags=re.M):
        parts = []
        for block in re.split(r"^(?=#{1,3}\s+)", script, flags=re.M):
            block = block.strip()
            if not block:
                continue
            first, _, rest = block.partition("\n")
            if first.startswith("#"):
                parts.append((first.lstrip("#").strip(), rest.strip()))
            else:
                parts.append(("Intro", block))
        return parts
    blocks = [b.strip() for b in re.split(r"\n\s*\n", script) if b.strip()]
    return [(f"Shot {i}", b) for i, b in enumerate(blocks, 1)]
