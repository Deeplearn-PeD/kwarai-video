"""Background job runner: submits shots to Seedance, polls tasks and downloads results."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from .models import Project, Run, RunStatus, Shot, utcnow
from .payload import build_payload, redact
from .seedance import SeedanceClient, SeedanceError
from .store import Workspace
from .uploader import NullUploader, Uploader
from .validation import has_errors, validate_shot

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


class JobManager:
    def __init__(self, workspace: Workspace, client: SeedanceClient, uploader: Uploader | None = None,
                 max_concurrency: int = 3, poll_interval: float = 10.0, wait_interval: float = 5.0):
        self.ws = workspace
        self.client = client
        self.uploader = uploader or NullUploader()
        self.poll_interval = poll_interval
        self.wait_interval = wait_interval
        self._sem = asyncio.Semaphore(max_concurrency)
        self._tasks: dict[str, asyncio.Task] = {}

    # ----- public API --------------------------------------------------------------------
    async def start(self) -> None:
        """Resume runs that were in flight when the app last stopped."""
        for slug, run in list(self.ws.iter_all_runs()):
            if run.status.terminal:
                continue
            if run.task_id:
                self._spawn(slug, run, resume=True)
            else:
                self._finish(slug, run, RunStatus.FAILED, "interrupted before submission; please re-run")

    async def stop(self) -> None:
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)
        self._tasks.clear()

    def submit(self, slug: str, shot_id: str) -> Run:
        """Validate and enqueue a shot. Must be called from the running event loop."""
        project = self.ws.load(slug)
        shot = project.shot(shot_id)
        issues = validate_shot(project, shot, self.ws.assets_dir(slug), self.uploader.available)
        if has_errors(issues):
            raise ValidationFailed(issues)
        run = Run(shot_id=shot.id, params=shot.params.merged(project.default_params), prompt=shot.prompt)
        self.ws.save_run(slug, run)
        self._spawn(slug, run)
        return run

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

    def is_active(self, run_id: str) -> bool:
        return run_id in self._tasks

    # ----- internals ---------------------------------------------------------------------
    def _spawn(self, slug: str, run: Run, resume: bool = False) -> None:
        task = asyncio.create_task(self._process(slug, run, resume))
        self._tasks[run.id] = task
        task.add_done_callback(lambda _t, rid=run.id: self._tasks.pop(rid, None))

    def _update(self, slug: str, run: Run, status: RunStatus, **fields) -> None:
        run.status = status
        for key, value in fields.items():
            setattr(run, key, value)
        run.updated_at = utcnow()
        self.ws.save_run(slug, run)

    def _finish(self, slug: str, run: Run, status: RunStatus, error: str | None = None) -> None:
        self._update(slug, run, status, error=error)

    async def _process(self, slug: str, run: Run, resume: bool) -> None:
        frame = None
        try:
            if not resume:
                frame = await self._continuation_frame(slug, run.shot_id)
            async with self._sem:
                if not resume:
                    await self._create(slug, run, frame)
                await self._poll(slug, run)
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
        video_url = content.get("video_url")
        if not video_url:
            raise SeedanceError("task succeeded but no video_url was returned")
        self._update(slug, run, RunStatus.DOWNLOADING, seed=data.get("seed"))
        directory = self.ws.run_dir(slug, run.shot_id, run.id)
        await self.client.download(video_url, directory / "video.mp4")
        last_frame = None
        if content.get("last_frame_url"):
            await self.client.download(content["last_frame_url"], directory / "last_frame.jpg")
            last_frame = "last_frame.jpg"
        self._update(slug, run, RunStatus.SUCCEEDED, video_file="video.mp4", last_frame_file=last_frame, error=None)

        project = self.ws.load(slug)
        shot = project.shot(run.shot_id)
        if shot.selected_run is None:
            shot.selected_run = run.id
            self.ws.save(project)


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
