"""FastAPI web UI for editing projects and driving Seedance generations and code-driven 3D renders."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from ..assets import ALL_EXTS, clean_name, fits, inspect, make_asset
from ..assets import default_role as asset_role_for
from ..assets import asset_name as make_asset_name
from ..assets import describe_saved, write_meta
from ..codegen import AnthropicCompatibleLLM, CodeGenerator, CodegenError
from ..config import Settings, get_settings
from ..jobs import JobManager, ValidationFailed, chosen_run
from ..media import kind_for_path
from ..models import (
    ASSET_ROLE_LABELS, AssetRole, ENGINE_LABELS, MODE_LABELS, MODEL_LABELS, RATIOS, RENDER_RATIOS, RESOLUTIONS, SHORT_SIDE, BlenderEngine, Engine,
    MediaKind, MediaRef, MediaSource, ModelVariant, OutputParams, ParamOverrides, RenderOverrides, RenderSettings,
    Role, RunStatus, Shot, ShotMode, new_id,
)
from ..payload import PayloadError, build_payload, prompt_labels, redact
from ..renderers import Renderer, RenderError
from ..renderers.blender import OBJECTS_FILE
from ..renderers.blender import BlenderRenderer, blender_version
from ..renderers.threejs import ThreeJSRenderer
from ..seedance import SeedanceClient
from ..stitch import StitchError, stitch_project
from ..store import Workspace
from ..uploader import NullUploader, make_uploader
from ..validation import default_role, normalize_roles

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


def create_app(settings: Settings | None = None, client: SeedanceClient | None = None,
               codegen: CodeGenerator | None = None, renderers: dict[Engine, Renderer] | None = None) -> FastAPI:
    settings = settings or get_settings()
    ws = Workspace(settings.workspace)
    try:
        uploader = make_uploader(settings)
        uploader_error = None
    except RuntimeError as exc:
        uploader, uploader_error = NullUploader(), str(exc)
    client = client or SeedanceClient(settings.ark_api_key, settings.ark_base_url)
    threejs = ThreeJSRenderer(settings.threejs_version, settings.threejs_cdn, settings.render_timeout)
    renderers = renderers or {
        Engine.BLENDER: BlenderRenderer(settings.blender_bin, settings.render_timeout),
        Engine.THREEJS: threejs,
    }
    codegen = codegen or CodeGenerator(
        AnthropicCompatibleLLM(settings.llm_api_key, settings.llm_base_url, settings.llm_model,
                               settings.llm_max_tokens, settings.llm_effort, settings.llm_timeout),
        threejs_version=settings.threejs_version,
        blender_version=blender_version(settings.blender_bin) or "4.2+",
        vision=settings.vision,
    )
    jobs = JobManager(ws, client, uploader, settings.max_concurrency, settings.poll_interval,
                      codegen=codegen, renderers=renderers, render_concurrency=settings.render_concurrency,
                      max_repairs=settings.max_repairs)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await jobs.start()
        yield
        await jobs.stop()
        await client.aclose()
        await codegen.aclose()

    app = FastAPI(title="kwarai-video", lifespan=lifespan)
    app.state.ws, app.state.jobs, app.state.settings = ws, jobs, settings
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    status = {
        "api_key": bool(settings.ark_api_key),
        "uploader": uploader.available,
        "uploader_error": uploader_error,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "workspace": str(ws.root),
        "llm": codegen.ready,
        "llm_model": settings.llm_model,
        "llm_vision": codegen.vision,
        "renderers": {e.value: jobs.renderer_status(e) for e in Engine if e.is_code},
    }

    def render(request: Request, name: str, **ctx):
        ctx.setdefault("msg", request.query_params.get("msg"))
        ctx.setdefault("err", request.query_params.get("err"))
        return templates.TemplateResponse(request, name, {"status": status, **ctx})

    def back(url: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
        url, hash_, fragment = url.partition("#")  # the query string must come before the #fragment
        if msg:
            url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
        if err:
            url += ("&" if "?" in url else "?") + "err=" + quote(err)
        return RedirectResponse(url + hash_ + fragment, status_code=303)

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
            if _has_params(form):
                project.default_params = OutputParams.model_validate(_params_from_form(form, inherit=False))
            if _has_render(form):
                project.default_render = RenderSettings.model_validate(_render_from_form(form))
            if "default_engine" in form:
                project.default_engine = Engine(str(form["default_engine"]))
            if "style" in form:
                project.style = str(form["style"])
        except (ValidationError, ValueError) as exc:
            return back(f"/p/{slug}", err=_first_error(exc))
        ws.save(project)
        return back(f"/p/{slug}", msg="Defaults saved")

    @app.post("/p/{slug}/split")
    def split_script(slug: str, script: Annotated[str | None, Form()] = None):
        project = load(slug)
        if script is not None:
            project.script = script
        parts = split_into_shots(project.script)
        if not parts:
            return back(f"/p/{slug}", err="The script is empty")
        for title, text in parts:
            project.shots.append(Shot(title=title, script_text=text, prompt=text, engine=project.default_engine))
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
        shot = Shot(title=f"Shot {len(project.shots) + 1}", engine=project.default_engine)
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
        for a in copy.assets:
            a.id = new_id()
        project.shots.insert(project.shot_index(shot_id) + 1, copy)
        ws.save(project)
        ws.copy_scenes(slug, shot_id, copy.id)
        return back(shot_url(slug, copy.id), msg="Shot duplicated")

    @app.post("/p/{slug}/shots/{shot_id}/delete")
    def delete_shot(slug: str, shot_id: str):
        project = load(slug)
        project.shots = [s for s in project.shots if s.id != shot_id]
        ws.save(project)
        shutil.rmtree(ws.renders_dir(slug) / shot_id, ignore_errors=True)
        ws.delete_scenes(slug, shot_id)
        return back(f"/p/{slug}#shots", msg="Shot deleted")

    @app.get("/p/{slug}/shots/{shot_id}", response_class=HTMLResponse)
    def shot_page(request: Request, slug: str, shot_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        idx = project.shot_index(shot_id)
        code = ws.read_scene(slug, shot) if shot.engine.is_code else ""
        attached = {a.file for a in shot.assets}
        project_files = sorted(f.name for f in ws.assets_dir(slug).glob("*")
                               if f.suffix.lower() in ALL_EXTS and f.name not in attached) if shot.engine.is_code else []
        editor_config = None
        if shot.engine.is_code:
            editor_config = {
                "language": "python" if shot.engine == Engine.BLENDER else "javascript",
                "engine": shot.engine.value,
                "saveUrl": f"{shot_url(slug, shot_id)}/code",
                "version": ws.scene_version(slug, shot),
                "monacoBase": f"{settings.monaco_cdn.rstrip('/')}/monaco-editor@{settings.monaco_version}/min",
                "threeUrl": threejs.import_map()["imports"]["three"],
                "assets": [{"name": a.name, "role": a.role.value, "file": a.file} for a in shot.assets if a.role.in_scene],
            }
        return render(request, "shot.html", project=project, shot=shot, idx=idx, code=code,
                      project_files=project_files, editor_config=editor_config,
                      labels=prompt_labels(shot), effective=_safe_merge(shot, project),
                      effective_render=_safe_render(shot, project))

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
        if "auto_repair_present" in form:
            shot.auto_repair = form.get("auto_repair") == "on"
        new_mode = ShotMode(str(form.get("mode", shot.mode)))
        if new_mode != shot.mode:
            shot.mode = new_mode
            normalize_roles(shot)
        try:
            # Only the sections shown for the shot's engine are in the form; leave the others untouched.
            if _has_params(form):
                overrides = ParamOverrides.model_validate(_params_from_form(form, inherit=True))
                overrides.merged(project.default_params)
                shot.params = overrides
            if _has_render(form):
                render_overrides = RenderOverrides.model_validate(_render_from_form(form))
                render_overrides.merged(project.default_render)
                shot.render = render_overrides
        except (ValidationError, ValueError) as exc:
            ws.save(project)
            return back(shot_url(slug, shot_id), err=_first_error(exc))
        new_engine = Engine(str(form.get("engine", shot.engine)))
        if new_engine != shot.engine:
            shot.engine = new_engine
            ws.save(project)
            return back(shot_url(slug, shot_id), msg=f"Shot saved; engine switched to {ENGINE_LABELS[new_engine]}")
        ws.save(project)
        return back(shot_url(slug, shot_id), msg="Shot saved")

    @app.get("/p/{slug}/shots/{shot_id}/preview", response_class=HTMLResponse)
    def shot_preview(request: Request, slug: str, shot_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        issues = jobs.validate(project, shot)
        if shot.engine.is_code:
            settings_ = _safe_render(shot, project)
            prompt = None
            if settings_:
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

    # ----- scene code (code-driven engines) -----------------------------------------------
    def code_shot(slug: str, shot_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        if not shot.engine.is_code:
            raise HTTPException(400, "this shot uses Seedance, not generated code")
        return project, shot

    @app.post("/p/{slug}/shots/{shot_id}/code/generate")
    async def generate_code(slug: str, shot_id: str, feedback: Annotated[str, Form()] = ""):
        project, shot = code_shot(slug, shot_id)
        settings_ = _safe_render(shot, project)
        if settings_ is None:
            return back(shot_url(slug, shot_id) + "#code", err="Fix the render settings first")
        if not codegen.ready:
            return back(shot_url(slug, shot_id) + "#code", err="The LLM is not configured; set LLM_API_KEY in .env")
        current = ws.read_scene(slug, shot)
        # With code, the text revises it; without code (or with an empty box) the code is written from scratch,
        # and any text is passed along as extra instructions.
        revising = bool(feedback.strip() and current.strip())
        if not (shot.prompt.strip() or shot.script_text.strip() or feedback.strip()):
            return back(shot_url(slug, shot_id) + "#code", err="Write a prompt for the shot first")
        try:
            if revising:
                result = await codegen.revise(project, shot, settings_, current, feedback, ws.assets_dir(slug))
            else:
                result = await codegen.generate(project, shot, settings_, ws.assets_dir(slug), instructions=feedback)
        except CodegenError as exc:
            return back(shot_url(slug, shot_id) + "#code", err=f"Code generation failed: {exc}")
        ws.write_scene(slug, shot, result.code)
        note = result.explanation.splitlines()[0][:200] if result.explanation else ""
        msg = ("Code revised" if revising else "Code generated") + (f": {note}" if note else "")
        return back(shot_url(slug, shot_id) + "#code", msg=msg)

    @app.post("/p/{slug}/shots/{shot_id}/code")
    def save_code(request: Request, slug: str, shot_id: str, code: Annotated[str, Form()] = "",
                  version: Annotated[str, Form()] = "", force: Annotated[str, Form()] = ""):
        """Save the scene code from the Code tab: JSON for the editor's in-place save, a redirect otherwise.

        `version` is the scene version the editor loaded. If the file changed since (LLM generation, revision or
        auto-repair), the save is refused unless `force` is set, so a stale page cannot wipe newer code.
        """
        _, shot = code_shot(slug, shot_id)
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

    @app.get("/p/{slug}/shots/{shot_id}/code/version")
    def code_version(slug: str, shot_id: str):
        _, shot = code_shot(slug, shot_id)
        return JSONResponse({"version": ws.scene_version(slug, shot)}, headers={"Cache-Control": "no-store"})

    @app.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/restore-code")
    def restore_code(slug: str, shot_id: str, run_id: str):
        """Put the code a take was rendered with back into the shot's scene file."""
        _, shot = code_shot(slug, shot_id)
        if not re.fullmatch(r"[\w-]+", run_id):
            raise HTTPException(400, "invalid run id")
        run = ws.load_run(slug, shot_id, run_id)
        if not run.code_file or run.engine != shot.engine:
            return back(shot_url(slug, shot_id) + "#code", err="That take has no code for this engine")
        source = ws.run_file(slug, shot_id, run_id, run.code_file)
        ws.write_scene(slug, shot, source.read_text(encoding="utf-8"))
        return back(shot_url(slug, shot_id) + "#code", msg=f"Restored the code of take {run_id}")

    @app.get("/p/{slug}/shots/{shot_id}/code/raw")
    def raw_code(slug: str, shot_id: str):
        _, shot = code_shot(slug, shot_id)
        media = "text/javascript" if shot.engine == Engine.THREEJS else "text/x-python"
        return Response(ws.read_scene(slug, shot), media_type=media, headers={"Cache-Control": "no-store"})

    @app.get("/p/{slug}/shots/{shot_id}/threejs/live", response_class=HTMLResponse)
    def threejs_live(slug: str, shot_id: str, run: str | None = None):
        project, shot = code_shot(slug, shot_id)
        if shot.engine != Engine.THREEJS:
            raise HTTPException(400, "not a Three.js shot")
        settings_ = _safe_render(shot, project) or RenderSettings()
        src = f"/p/{slug}/shots/{shot_id}/code/raw"
        assets = {a.name: f"/files/{slug}/assets/{quote(a.file)}" for a in shot.assets if a.role.in_scene}
        if run:
            if not re.fullmatch(r"[\w-]+", run):
                raise HTTPException(400, "invalid run id")
            r = ws.load_run(slug, shot_id, run)
            src = f"/files/{slug}/renders/{shot_id}/{run}/{r.code_file or 'scene.js'}"
            settings_ = r.render or settings_
        return HTMLResponse(threejs.html(settings_, f"{src}?v={new_id()}", mode="live", assets=assets),
                            headers={"Cache-Control": "no-store"})

    # ----- scene assets (code-driven engines) -----------------------------------------------
    def assets_url(slug: str, shot_id: str) -> str:
        return shot_url(slug, shot_id) + "#assets"

    @app.post("/p/{slug}/shots/{shot_id}/assets/upload")
    def upload_assets(slug: str, shot_id: str, files: Annotated[list[UploadFile], File()],
                      role: Annotated[str, Form()] = ""):
        project, shot = code_shot(slug, shot_id)
        wanted = AssetRole(role) if role else None
        added, rejected = [], []
        for f in files:
            if not f.filename:
                continue
            if (wanted and not fits(wanted, f.filename)) or (not wanted and asset_role_for(f.filename) is None):
                rejected.append(f.filename)
                continue
            name = ws.import_asset(slug, f.filename, f.file)
            asset = make_asset(name, ws.asset_path(slug, name), shot.assets, wanted, label=f.filename)
            shot.assets.append(asset)
            added.append(asset.name)
        ws.save(project)
        msg = (f"Added {', '.join(added)}. Regenerate or revise the code so it uses them." if added else None)
        err = f"Unsupported for this role: {', '.join(rejected)}" if rejected else None
        return back(assets_url(slug, shot_id), msg=msg, err=err)

    @app.post("/p/{slug}/shots/{shot_id}/assets/attach")
    def attach_asset(slug: str, shot_id: str, file: Annotated[str, Form()]):
        project, shot = code_shot(slug, shot_id)
        try:
            path = ws.asset_path(slug, file)
        except ValueError:
            raise HTTPException(400, "invalid file")
        if not path.is_file():
            return back(assets_url(slug, shot_id), err=f"{file} is not in the project's assets")
        asset = make_asset(file, path, shot.assets)
        if asset is None:
            return back(assets_url(slug, shot_id), err=f"{file} is not a supported asset type")
        shot.assets.append(asset)
        ws.save(project)
        return back(assets_url(slug, shot_id), msg=f"Attached {asset.name}")

    @app.post("/p/{slug}/shots/{shot_id}/assets/{asset_id}")
    def update_asset(slug: str, shot_id: str, asset_id: str, role: Annotated[AssetRole, Form()],
                     name: Annotated[str, Form()], note: Annotated[str, Form()] = ""):
        project, shot = code_shot(slug, shot_id)
        asset = next((a for a in shot.assets if a.id == asset_id), None)
        if asset is None:
            raise HTTPException(404, "asset not found")
        if not fits(role, asset.file):
            return back(assets_url(slug, shot_id), err=f"{asset.file} cannot be used as {ASSET_ROLE_LABELS[role]}")
        new_name = clean_name(name) or asset.name
        if any(a.name == new_name for a in shot.assets if a.id != asset_id):
            return back(assets_url(slug, shot_id), err=f"Another asset is already named {new_name}")
        if role != asset.role:
            asset.info = inspect(ws.asset_path(slug, asset.file), role)
        asset.role, asset.name, asset.note = role, new_name, note.strip()
        ws.save(project)
        return back(assets_url(slug, shot_id), msg=f"Saved {asset.name}")

    @app.post("/p/{slug}/shots/{shot_id}/assets/{asset_id}/delete")
    def delete_asset(slug: str, shot_id: str, asset_id: str):
        project, shot = code_shot(slug, shot_id)
        shot.assets = [a for a in shot.assets if a.id != asset_id]
        ws.save(project)
        return back(assets_url(slug, shot_id), msg="Asset removed from the shot (the file stays in assets/)")

    # ----- runs --------------------------------------------------------------------------
    def runs_partial(request: Request, slug: str, shot_id: str, err: str | None = None, msg: str | None = None,
                     open_save: str | None = None):
        project = load(slug)
        shot = get_shot(project, shot_id)
        runs = ws.list_runs(slug, shot_id)
        take = chosen_run(shot, runs)
        polling = any(not r.status.terminal for r in runs)
        manifests = {}  # saveable objects of successful Blender takes (None = not scanned yet)
        for r in runs:
            if r.engine == Engine.BLENDER and r.status == RunStatus.SUCCEEDED and r.code_file:
                path = ws.run_dir(slug, shot_id, r.id) / OBJECTS_FILE
                manifests[r.id] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        return render(request, "_runs.html", project=project, shot=shot, runs=runs, take=take,
                      polling=polling, err=err, msg=msg, manifests=manifests, open_save=open_save)

    def blender_take(slug: str, shot_id: str, run_id: str):
        """A successful Blender take, its code, and the asset files it used."""
        if not re.fullmatch(r"[\w-]+", run_id):
            raise HTTPException(400, "invalid run id")
        run = ws.load_run(slug, shot_id, run_id)
        if run.engine != Engine.BLENDER or run.status != RunStatus.SUCCEEDED or not run.code_file:
            raise HTTPException(400, "only successful Blender takes can be saved as assets")
        code = ws.run_file(slug, shot_id, run_id, run.code_file).read_text(encoding="utf-8")
        assets = {name: ws.assets_dir(slug) / file for name, file in run.assets.items()
                  if (ws.assets_dir(slug) / file).is_file()}
        renderer = jobs.renderers.get(Engine.BLENDER)
        if renderer is None or not hasattr(renderer, "export_asset"):
            raise HTTPException(400, "the Blender renderer is not available")
        return run, code, assets, renderer

    @app.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/scan-objects", response_class=HTMLResponse)
    async def scan_objects(request: Request, slug: str, shot_id: str, run_id: str):
        run, code, assets, renderer = blender_take(slug, shot_id, run_id)
        try:
            await renderer.scan_objects(code, run.render, ws.run_dir(slug, shot_id, run_id), assets)
        except RenderError as exc:
            return runs_partial(request, slug, shot_id, err=f"Could not list the objects: {exc}")
        return runs_partial(request, slug, shot_id, open_save=run_id)

    @app.post("/p/{slug}/shots/{shot_id}/runs/{run_id}/save-asset", response_class=HTMLResponse)
    async def save_asset(request: Request, slug: str, shot_id: str, run_id: str):
        project = load(slug)
        shot = get_shot(project, shot_id)
        run, code, assets, renderer = blender_take(slug, shot_id, run_id)
        form = await request.form()
        kind, _, name = str(form.get("target", "")).partition(":")
        formats = {f for f in form.getlist("formats") if f in ("blend", "glb")}
        if kind not in ("collection", "object") or not name:
            return runs_partial(request, slug, shot_id, err="Choose an object to save", open_save=run_id)
        if not formats:
            return runs_partial(request, slug, shot_id, err="Choose at least one format (.blend or .glb)",
                                open_save=run_id)
        stem = make_asset_name(str(form.get("asset_name", "")).strip() or name, set())
        keep_animation = form.get("keep_animation") == "on"
        note = str(form.get("note", "")).strip()
        note = note or f"{name}, saved from shot \u201c{shot.title}\u201d"
        with tempfile.TemporaryDirectory(prefix="kwarai-asset-") as tmp:
            try:
                outputs, summary = await renderer.export_asset(
                    code, run.render, assets, kind, name, stem, formats, keep_animation, Path(tmp),
                    recenter=form.get("recenter") == "on")
            except RenderError as exc:
                return runs_partial(request, slug, shot_id, err=f"Saving failed: {exc}\n{exc.log[-1500:]}")
            saved = []
            for fmt, path in sorted(outputs.items()):
                with open(path, "rb") as fh:
                    filename = ws.import_asset(slug, path.name, fh)
                write_meta(ws.asset_path(slug, filename), describe_saved(summary, fmt, stem), note,
                           source={"shot": shot.id, "take": run_id, "kind": kind, "name": name})
                saved.append(filename)
        return runs_partial(request, slug, shot_id, msg=(
            f"Saved {' and '.join(saved)} to the project's assets. Attach it from the Scene assets panel "
            "of any shot (\u201cAttach a project file\u201d)."))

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


RENDER_FIELDS = ["resolution", "ratio", "duration", "fps", "seed", "blender_engine", "samples"]


def _has_params(form) -> bool:
    return any(f in form for f in PARAM_FIELDS + BOOL_FIELDS)


def _has_render(form) -> bool:
    return any(f"render_{f}" in form for f in RENDER_FIELDS)


def _render_from_form(form) -> dict:
    """Render settings use `render_`-prefixed form fields so they can share a form with Seedance params."""
    data: dict = {}
    for f in RENDER_FIELDS:
        v = str(form.get(f"render_{f}", "")).strip()
        if v != "":
            data[f] = v
    return data


def _safe_render(shot: Shot, project) -> RenderSettings | None:
    try:
        return shot.render.merged(project.default_render)
    except ValueError:
        return None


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
