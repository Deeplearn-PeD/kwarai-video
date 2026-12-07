"""Background job runner.

Seedance shots are submitted to ModelArk, polled and downloaded. Code-driven shots (Blender / Three.js) get their
scene code from the LLM when they have none, are rendered locally, and on a failed render the error is sent back
to the LLM for a fix (up to `max_repairs` rounds).

Every status change is also published as a `RunEvent`, which the web UI streams to the page (SSE) so it updates
when something happens instead of polling blindly.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .codegen import CodeGenerator, CodegenError
from .models import AssetRole, Engine, Project, Run, RunStatus, Shot, utcnow
from .payload import build_payload, redact
from .renderers import Renderer, RenderError, add_soundtrack, finalize
from .seedance import SeedanceClient, SeedanceError
from .store import ProjectNotFound, Workspace
from .uploader import NullUploader, Uploader
from .validation import Issue, has_errors, validate_code_shot, validate_shot

log = logging.getLogger(__name__)

REMOTE_STATUS = {
    "queued": RunStatus.QUEUED,
    "running": RunStatus.RUNNING,
    "succeeded": RunStatus.SUCCEEDED,
    "failed": RunStatus.FAILED,
    "expired": RunStatus.EXPIRED,
    "cancelled": RunStatus.CANCELLED,
}


class ValidationFailed(Exception):
    def __init__(self, issues):
        super().__init__("; ".join(i.message for i in issues if i.is_error))
        self.issues = issues


class AlreadyActive(Exception):
    """The shot already has a run in progress; submitting it again would pay for it twice."""

    def __init__(self, run: Run):
        super().__init__(f"a run is already in progress ({run.status.value})")
        self.run = run


@dataclass(frozen=True)
class RunEvent:
    """A run changed status. `json()` is what the UI receives."""

    slug: str
    shot_id: str
    run_id: str
    status: str
    engine: str

    def json(self) -> str:
        return json.dumps(asdict(self))


def _merge_usage(total: dict[str, Any] | None, more: dict[str, Any] | None) -> dict[str, Any] | None:
    """Add `more` (what one LLM call used) to `total`."""
    if not more:
        return total
    out = dict(total or {})
    for key, value in more.items():
        out[key] = (out.get(key) or 0) + value if isinstance(value, (int, float)) else value
    return out


def _duration(path: Path) -> float | None:
    from .media import MediaKind, probe

    return probe(path, MediaKind.VIDEO).duration


class JobManager:
    def __init__(self, workspace: Workspace, client: SeedanceClient, uploader: Uploader | None = None,
                 max_concurrency: int = 3, poll_interval: float = 10.0, wait_interval: float = 5.0,
                 codegen: CodeGenerator | None = None, renderers: dict[Engine, Renderer] | None = None,
                 render_concurrency: int = 1, max_repairs: int = 2, download_retries: int = 3,
                 retry_delay: float = 2.0):
        self.ws = workspace
        self.client = client
        self.uploader = uploader or NullUploader()
        self.poll_interval = poll_interval
        self.wait_interval = wait_interval
        self.codegen = codegen
        self.renderers = renderers or {}
        self.max_repairs = max_repairs
        self.download_retries, self.retry_delay = download_retries, retry_delay
        self._sem = asyncio.Semaphore(max_concurrency)
        self._render_sem = asyncio.Semaphore(render_concurrency)
        self._tasks: dict[str, asyncio.Task] = {}
        self._contexts: dict[str, tuple[str, Run]] = {}
        self._subscribers: set[asyncio.Queue] = set()

    # ----- public API --------------------------------------------------------------------
    async def start(self) -> None:
        """Resume runs that were in flight when the app last stopped."""
        for slug, run in list(self.ws.iter_all_runs()):
            if run.status.terminal:
                continue
            if run.task_id:
                self._spawn(slug, run, resume=True)
            elif run.engine.is_code:
                self._finish(slug, run, RunStatus.FAILED,
                             f"interrupted by a restart while {run.status.value}; render the shot again")
            else:
                self._finish(slug, run, RunStatus.FAILED, "interrupted before submission; please re-run")

    async def stop(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()
        self._contexts.clear()
        self._subscribers.clear()

    @property
    def llm_ready(self) -> bool:
        return self.codegen is not None and self.codegen.ready

    def renderer_status(self, engine: Engine) -> tuple[bool, str]:
        renderer = self.renderers.get(engine)
        return renderer.status() if renderer else (False, "no renderer configured")

    def validate(self, project: Project, shot: Shot) -> list[Issue]:
        if shot.engine.is_code:
            return validate_code_shot(project, shot, self.ws.read_scene(project.slug, shot), self.llm_ready,
                                      self.renderer_status(shot.engine), self.ws.assets_dir(project.slug),
                                      vision=bool(self.codegen and self.codegen.vision))
        return validate_shot(project, shot, self.ws.assets_dir(project.slug), self.uploader.available)

    async def validate_async(self, project: Project, shot: Shot) -> list[Issue]:
        """`validate` off the event loop: it runs ffprobe on every local media file."""
        return await asyncio.to_thread(self.validate, project, shot)

    def active_run(self, slug: str, shot_id: str) -> Run | None:
        return next((r for r in self.ws.list_runs(slug, shot_id) if not r.status.terminal), None)

    def active_runs(self) -> list[tuple[str, Run]]:
        """(slug, run) of every run in progress, for the status bar."""
        return [(slug, run) for slug, run in self._contexts.values() if not run.status.terminal]

    def subscribe(self) -> asyncio.Queue:
        """A queue of `RunEvent`s; call `unsubscribe` when done listening."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def submit(self, slug: str, shot_id: str, issues: list[Issue] | None = None) -> Run:
        """Validate and enqueue a shot. Must be called from the running event loop.

        `issues` may carry the result of an earlier `validate` / `validate_async` of the same shot.
        """
        project = self.ws.load(slug)
        shot = project.shot(shot_id)
        active = self.active_run(slug, shot_id)
        if active is not None:
            raise AlreadyActive(active)
        issues = self.validate(project, shot) if issues is None else issues
        if has_errors(issues):
            raise ValidationFailed(issues)
        if shot.engine.is_code:
            run = Run(shot_id=shot.id, engine=shot.engine, render=shot.render.merged(project.default_render),
                      prompt=shot.prompt)
        else:
            run = Run(shot_id=shot.id, params=shot.params.merged(project.default_params), prompt=shot.prompt)
        self.ws.save_run(slug, run)
        self._spawn(slug, run)
        return run

    async def submit_async(self, slug: str, shot_id: str) -> Run:
        project = self.ws.load(slug)
        shot = project.shot(shot_id)
        issues = await self.validate_async(project, shot)
        if has_errors(issues):
            raise ValidationFailed(issues)
        return self.submit(slug, shot_id, issues)

    def submit_pending(self, slug: str) -> tuple[list[Run], list[tuple[Shot, str]]]:
        """Submit every shot that has no successful or active take, in script order."""
        project = self.ws.load(slug)
        started, skipped = [], []
        for shot in project.shots:
            runs = self.ws.list_runs(slug, shot.id)
            if any(r.status == RunStatus.SUCCEEDED or not r.status.terminal for r in runs):
                continue
            try:
                started.append(self.submit(slug, shot.id))
            except ValidationFailed as exc:
                skipped.append((shot, str(exc)))
        return started, skipped

    async def submit_pending_async(self, slug: str) -> tuple[list[Run], list[tuple[Shot, str]]]:
        """`submit_pending` without blocking the event loop on ffprobe."""
        project = self.ws.load(slug)
        started, skipped = [], []
        for shot in project.shots:
            if any(r.status == RunStatus.SUCCEEDED or not r.status.terminal for r in self.ws.list_runs(slug, shot.id)):
                continue
            issues = await self.validate_async(project, shot)
            if has_errors(issues):
                skipped.append((shot, str(ValidationFailed(issues))))
                continue
            started.append(self.submit(slug, shot.id, issues))
        return started, skipped

    def retry_download(self, slug: str, shot_id: str, run_id: str) -> Run:
        """Fetch the video of a take that was generated but could not be downloaded."""
        run = self.ws.load_run(slug, shot_id, run_id)
        if run.status != RunStatus.FAILED or not run.video_url:
            raise ValueError("this take has no generated video to download again")
        if run.id in self._tasks:
            raise AlreadyActive(run)
        self._update(slug, run, RunStatus.QUEUED, error=None)
        self._spawn(slug, run, resume=True)
        return run

    async def cancel(self, slug: str, shot_id: str, run_id: str) -> None:
        run = self.ws.load_run(slug, shot_id, run_id)
        if run.status.terminal:
            return
        if run.task_id and run.status == RunStatus.QUEUED:
            try:
                await self.client.cancel_task(run.task_id)
            except SeedanceError as exc:
                log.warning("cancel of %s failed: %s", run.task_id, exc)
        task = self._tasks.pop(run.id, None)
        if task:
            task.cancel()
        self._finish(slug, run, RunStatus.CANCELLED, "cancelled by user")

    # ----- internals ---------------------------------------------------------------------
    def _spawn(self, slug: str, run: Run, resume: bool = False) -> None:
        task = asyncio.create_task(self._process(slug, run, resume))
        self._tasks[run.id] = task
        self._contexts[run.id] = (slug, run)
        task.add_done_callback(lambda _t, rid=run.id: (self._tasks.pop(rid, None), self._contexts.pop(rid, None)))

    def _update(self, slug: str, run: Run, status: RunStatus, **fields) -> None:
        run.status = status
        for key, value in fields.items():
            setattr(run, key, value)
        run.updated_at = utcnow()
        self.ws.save_run(slug, run)
        self._publish(RunEvent(slug=slug, shot_id=run.shot_id, run_id=run.id, status=run.status.value,
                               engine=run.engine.value))

    def _publish(self, event: RunEvent) -> None:
        for queue in self._subscribers:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # a listener that fell behind misses an event; polling covers that
                pass

    def _finish(self, slug: str, run: Run, status: RunStatus, error: str | None = None) -> None:
        self._update(slug, run, status, error=error)

    def _select_if_none(self, slug: str, run: Run) -> None:
        """Make this the shot's selected take if the user has not chosen one yet."""
        try:
            with self.ws.edit(slug) as project:
                shot = next((s for s in project.shots if s.id == run.shot_id), None)
                if shot is not None and shot.selected_run is None:
                    shot.selected_run = run.id
        except ProjectNotFound:
            log.info("project %s was deleted while run %s was in flight", slug, run.id)

    async def _process(self, slug: str, run: Run, resume: bool) -> None:
        if run.engine.is_code:
            try:
                await self._process_code(slug, run)
            except asyncio.CancelledError:
                raise
            except RenderError as exc:
                log.warning("run %s failed: %s", run.id, exc)
                self._finish(slug, run, RunStatus.FAILED, f"{exc}\n\n{exc.log[-3000:]}".strip())
            except (CodegenError, ValueError, RuntimeError, OSError) as exc:
                log.warning("run %s failed: %s", run.id, exc)
                self._finish(slug, run, RunStatus.FAILED, str(exc))
            return
        frame = None
        try:
            if not resume:
                frame = await self._continuation_frame(slug, run.shot_id)
            async with self._sem:
                if not resume:
                    await self._create(slug, run, frame)
                try:
                    await self._poll(slug, run)
                except SeedanceError:
                    if not (resume and run.video_url):
                        raise
                    # The task record is gone (a retried download, or a restart after a long time): the stored
                    # URLs may still work, as ModelArk keeps the files for about 24 h.
                    await self._download(slug, run, {"content": {"video_url": run.video_url,
                                                                  "last_frame_url": run.last_frame_url}})
        except asyncio.CancelledError:
            raise
        except (SeedanceError, ValueError, RuntimeError, OSError) as exc:
            log.warning("run %s failed: %s", run.id, exc)
            self._finish(slug, run, RunStatus.FAILED, str(exc))

    async def _continuation_frame(self, slug: str, shot_id: str) -> Path | None:
        """For chained shots, wait for the previous shot's take and return its last frame."""
        project = self.ws.load(slug)
        shot = project.shot(shot_id)
        if not shot.continue_from_previous:
            return None
        prev = project.previous_shot(shot_id)
        if prev is None:
            raise ValueError("first shot cannot continue from a previous one")
        while True:
            project = self.ws.load(slug)
            prev = project.shot(prev.id)
            runs = self.ws.list_runs(slug, prev.id)
            chosen = _chosen_run(prev, runs)
            if chosen and chosen.last_frame_file:
                return self.ws.run_dir(slug, prev.id, chosen.id) / chosen.last_frame_file
            if chosen and chosen.status == RunStatus.SUCCEEDED:
                raise ValueError(f"take {chosen.id} of '{prev.title}' has no last frame; "
                                 "re-render it with return_last_frame enabled")
            if not any(not r.status.terminal for r in runs):
                raise ValueError(f"previous shot '{prev.title}' has no successful take to continue from")
            await asyncio.sleep(self.wait_interval)

    async def _create(self, slug: str, run: Run, frame: Path | None) -> None:
        project: Project = self.ws.load(slug)
        shot = project.shot(run.shot_id)
        self._update(slug, run, RunStatus.SUBMITTING)
        body = await asyncio.to_thread(
            build_payload, project, shot, self.ws.assets_dir(slug), self.uploader, frame, run.params
        )
        run.request = redact(body)
        task_id = await self.client.create_task(body)
        self._update(slug, run, RunStatus.QUEUED, task_id=task_id)

    async def _poll(self, slug: str, run: Run) -> None:
        assert run.task_id
        while True:
            data = await self.client.get_task(run.task_id)
            status = REMOTE_STATUS.get(data.get("status", ""), RunStatus.RUNNING)
            if status == RunStatus.SUCCEEDED:
                await self._download(slug, run, data)
                return
            if status.terminal:
                err = data.get("error") or {}
                msg = err.get("message") or ("task expired" if status == RunStatus.EXPIRED else "task failed")
                if err.get("code"):
                    msg = f"[{err['code']}] {msg}"
                self._finish(slug, run, status, msg)
                return
            if status != run.status:
                self._update(slug, run, status)
            await asyncio.sleep(self.poll_interval)

    async def _download(self, slug: str, run: Run, data: dict) -> None:
        content = data.get("content") or {}
        video_url, last_url = content.get("video_url"), content.get("last_frame_url")
        if not video_url:
            raise SeedanceError("task succeeded but no video_url was returned")
        self._update(slug, run, RunStatus.DOWNLOADING, seed=data.get("seed"), video_url=video_url,
                     last_frame_url=last_url, usage=data.get("usage"))
        directory = self.ws.run_dir(slug, run.shot_id, run.id)
        await self._fetch(slug, run, video_url, directory / "video.mp4")
        last_frame = None
        if last_url:
            await self._fetch(slug, run, last_url, directory / "last_frame.jpg")
            last_frame = "last_frame.jpg"
        duration = await asyncio.to_thread(_duration, directory / "video.mp4")
        self._update(slug, run, RunStatus.SUCCEEDED, video_file="video.mp4", last_frame_file=last_frame,
                     error=None, duration=duration)
        self._select_if_none(slug, run)

    async def _fetch(self, slug: str, run: Run, url: str, dest: Path) -> None:
        """Download with retries: the take has been paid for, so a transient error must not lose it."""
        for attempt in range(self.download_retries + 1):
            try:
                await self.client.download(url, dest)
                return
            except SeedanceError as exc:
                if attempt >= self.download_retries:
                    raise SeedanceError(
                        f"{exc}. ModelArk keeps the file for about 24 h: use Retry download on the take."
                    ) from exc
                delay = self.retry_delay * 2 ** attempt
                log.info("download of run %s failed (%s); retrying in %.0f s", run.id, exc, delay)
                await asyncio.sleep(delay)

    # ----- code-driven engines ------------------------------------------------------------
    async def _process_code(self, slug: str, run: Run) -> None:
        assert run.render is not None
        project = self.ws.load(slug)
        shot = project.shot(run.shot_id)
        renderer = self.renderers.get(run.engine)
        if renderer is None:
            raise RuntimeError(f"no renderer for engine {run.engine}")
        run_dir = self.ws.run_dir(slug, run.shot_id, run.id)
        code = self.ws.read_scene(slug, shot, run.engine)
        if not code.strip():
            if self.codegen is None or not self.llm_ready:
                raise CodegenError("the shot has no scene code and the LLM is not configured")
            self._update(slug, run, RunStatus.GENERATING)
            result = await self.codegen.generate(project, shot, run.render, self.ws.assets_dir(slug))
            code = result.code
            self._save_code(slug, shot.id, code, run.engine)
            self._update(slug, run, run.status, usage=_merge_usage(run.usage, result.usage))

        assets_dir = self.ws.assets_dir(slug)
        scene_assets = {a.name: assets_dir / a.file for a in shot.assets if a.role.in_scene}
        soundtrack = next((assets_dir / a.file for a in shot.assets if a.role == AssetRole.SOUNDTRACK), None)
        background = next((assets_dir / a.file for a in shot.assets if a.role == AssetRole.BACKGROUND), None)
        extra = {"background": background} if background is not None and run.engine == Engine.BLENDER else {}
        self._update(slug, run, run.status, assets={a.name: a.file for a in shot.assets})

        while True:
            code_file = "scene" + run.engine.code_ext
            (run_dir / code_file).write_text(code, encoding="utf-8")
            self._update(slug, run, RunStatus.QUEUED, code_file=code_file)
            try:
                async with self._render_sem:
                    self._update(slug, run, RunStatus.RENDERING, log_file="render.log")
                    frames = renderer.render_frames(code, run.render, run_dir, scene_assets, **extra)
                    output = await finalize(frames, run.render, run_dir)
                    if soundtrack is not None:
                        await add_soundtrack(run_dir, soundtrack, run.render)
                break
            except RenderError as exc:
                project = self.ws.load(slug)
                shot = project.shot(run.shot_id)
                if (self.codegen is None
                        or not (shot.auto_repair and self.llm_ready and run.attempts < self.max_repairs)):
                    raise
                self._update(slug, run, RunStatus.REPAIRING, attempts=run.attempts + 1,
                             error=f"render failed, asking the LLM for a fix: {exc}")
                with open(run_dir / "render.log", "a", encoding="utf-8") as fh:
                    fh.write(f"\n===== repair round {run.attempts}: {exc} =====\n")
                result = await self.codegen.repair(project, shot, run.render, code, exc.log)
                code = result.code
                self._save_code(slug, shot.id, code, run.engine)
                self._update(slug, run, run.status, usage=_merge_usage(run.usage, result.usage))

        self._update(slug, run, RunStatus.SUCCEEDED, video_file=output.video_file,
                     last_frame_file=output.last_frame_file, log_file=output.log_file, error=None,
                     seed=run.render.seed, duration=run.render.duration)
        self._select_if_none(slug, run)

    def _save_code(self, slug: str, shot_id: str, code: str, engine: Engine) -> None:
        shot = self.ws.load(slug).shot(shot_id)
        self.ws.write_scene(slug, shot, code, engine)


def _chosen_run(shot: Shot, runs: list[Run]) -> Run | None:
    """The shot's selected take, or else its most recent successful one."""
    if shot.selected_run:
        for r in runs:
            if r.id == shot.selected_run and r.status == RunStatus.SUCCEEDED:
                return r
    for r in runs:  # runs are newest first
        if r.status == RunStatus.SUCCEEDED:
            return r
    return None


chosen_run = _chosen_run
