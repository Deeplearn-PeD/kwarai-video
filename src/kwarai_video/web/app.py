"""FastAPI app: wires the services together and mounts the routes. The routes live in `web/routes/`."""

from __future__ import annotations

import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from ..codegen import AnthropicCompatibleLLM, CodeGenerator
from ..codejobs import CodeJobRunner
from ..config import Settings, get_settings
from ..edit.images import ImageMaker, make_image_maker
from ..edit.jobs import EditJobRunner
from ..edit.suggest import Suggester
from ..edit.transcribe import Transcriber, pick_transcriber
from ..jobs import JobManager
from ..models import Engine
from ..renderers import Renderer
from ..renderers.blender import BlenderRenderer, blender_version
from ..renderers.threejs import ThreeJSRenderer
from ..seedance import SeedanceClient
from ..store import Workspace
from ..uploader import NullUploader, make_uploader
from .routes import api_router
from .script import split_into_shots  # noqa: F401 - part of this module's public names (tests import it)

HERE = Path(__file__).parent


def status_of(settings: Settings, ws: Workspace, jobs: JobManager, codegen: CodeGenerator, uploader, uploader_error,
              transcriber: Transcriber, image_maker: ImageMaker):
    """What the status bar shows. Computed per request: it is cheap, and tools may be installed while running."""
    return {
        "api_key": bool(settings.ark_api_key),
        "uploader": uploader.available,
        "uploader_error": uploader_error,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "workspace": str(ws.root),
        "llm": codegen.ready,
        "llm_model": settings.llm_model,
        "llm_vision": codegen.vision,
        "renderers": {e.value: jobs.renderer_status(e) for e in Engine if e.is_code},
        "stt": transcriber.status(),
        "images": image_maker.status(),
        "env_file": settings.env_file_used,
    }


def create_app(settings: Settings | None = None, client: SeedanceClient | None = None,
                codegen: CodeGenerator | None = None, renderers: dict[Engine, Renderer] | None = None,
                transcriber: Transcriber | None = None, image_maker: ImageMaker | None = None) -> FastAPI:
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
                      max_repairs=settings.max_repairs, download_retries=settings.download_retries,
                      retry_delay=settings.retry_delay)
    code_jobs = CodeJobRunner(ws, codegen)
    # The editing stage: speech to text, the LLM that suggests images, and image generation.
    transcriber = transcriber or pick_transcriber(settings)
    image_maker = image_maker or make_image_maker(settings)
    edit_jobs = EditJobRunner(ws, transcriber, Suggester(codegen.llm, vision=codegen.vision), image_maker,
                              timeout=settings.edit_timeout)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await jobs.start()
        yield
        await jobs.stop()
        await code_jobs.stop()
        await edit_jobs.stop()
        closer = getattr(image_maker, "aclose", None)
        if closer is not None:
            await closer()
        await client.aclose()
        await codegen.aclose()

    app = FastAPI(title="kwarai-video", lifespan=lifespan)
    app.state.ws, app.state.jobs, app.state.settings = ws, jobs, settings
    app.state.codegen, app.state.code_jobs, app.state.threejs = codegen, code_jobs, threejs
    app.state.edit_jobs = edit_jobs
    app.state.status = lambda: status_of(settings, ws, jobs, codegen, uploader, uploader_error,
                                         transcriber, image_maker)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.include_router(api_router)
    return app
