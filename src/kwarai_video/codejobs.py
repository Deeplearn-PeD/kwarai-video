"""LLM code generation as a background job, so the Code tab is not blocked for the minutes a reply can take.

A job streams the LLM's reply to listeners while it arrives (the editor shows it), writes the scene file when it
is done and can be cancelled. Jobs live in memory: a job that was in flight when the app stopped is simply gone,
which the editor reports instead of waiting for it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .codegen import CodeGenerator, CodegenError
from .models import Engine, Project, RenderSettings, Shot, new_id, utcnow
from .store import Workspace

log = logging.getLogger(__name__)

MAX_JOBS = 100  # remembered per process, so a page can re-attach to the last job of a shot


@dataclass
class CodeJob:
    id: str
    slug: str
    shot_id: str
    engine: Engine
    feedback: str = ""
    started_at: datetime = field(default_factory=utcnow)
    state: str = "running"  # running | succeeded | failed | cancelled
    text: str = ""  # the reply as it streams in (text blocks only; reasoning is not streamed)
    explanation: str = ""
    version: str | None = None  # scene version written by the job
    error: str | None = None
    usage: dict[str, Any] | None = None
    finished_at: datetime | None = None
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def finished(self) -> bool:
        return self.state != "running"

    def snapshot(self) -> dict[str, Any]:
        """What the UI is told about the job (JSON-safe)."""
        return {"id": self.id, "state": self.state, "text": self.text, "explanation": self.explanation,
                "version": self.version, "error": self.error, "usage": self.usage, "engine": self.engine.value,
                "startedAt": self.started_at.isoformat(),
                "finishedAt": self.finished_at.isoformat() if self.finished_at else None}


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class CodeJobRunner:
    def __init__(self, ws: Workspace, codegen: CodeGenerator):
        self.ws, self.codegen = ws, codegen
        self.jobs: OrderedDict[str, CodeJob] = OrderedDict()

    def get(self, job_id: str) -> CodeJob | None:
        return self.jobs.get(job_id)

    def latest(self, slug: str, shot_id: str) -> CodeJob | None:
        """The most recent job of a shot, finished or not."""
        for job in reversed(self.jobs.values()):
            if job.slug == slug and job.shot_id == shot_id:
                return job
        return None

    def active(self, slug: str, shot_id: str) -> CodeJob | None:
        job = self.latest(slug, shot_id)
        return job if job is not None and not job.finished else None

    async def start(self, project: Project, shot: Shot, settings: RenderSettings, feedback: str = "") -> CodeJob:
        """Ask the LLM for the shot's code. With code on disk, `feedback` revises it; without, it is written
        from scratch and `feedback` is passed as extra instructions."""
        current = self.ws.read_scene(project.slug, shot)
        revising = bool(feedback.strip() and current.strip())
        job = CodeJob(id=new_id(), slug=project.slug, shot_id=shot.id, engine=shot.engine, feedback=feedback)
        self.jobs[job.id] = job
        while len(self.jobs) > MAX_JOBS:
            oldest = next(iter(self.jobs.values()))
            if not oldest.finished:
                break
            self.jobs.pop(oldest.id)
        job.task = asyncio.create_task(self._run(job, project, shot, settings, current, revising))
        return job

    async def _run(self, job: CodeJob, project: Project, shot: Shot, settings: RenderSettings, current: str,
                   revising: bool) -> None:
        def receive(delta: str) -> None:
            job.text += delta

        def restart() -> None:
            job.text = ""

        try:
            if revising:
                result = await self.codegen.revise(project, shot, settings, current, job.feedback,
                                                   self.ws.assets_dir(project.slug), on_text=receive,
                                                   on_restart=restart)
            else:
                result = await self.codegen.generate(project, shot, settings, self.ws.assets_dir(project.slug),
                                                     instructions=job.feedback, on_text=receive, on_restart=restart)
            self.ws.write_scene(project.slug, shot, result.code)
            job.state, job.explanation, job.usage = "succeeded", result.explanation, result.usage
            job.version = self.ws.scene_version(project.slug, shot)
        except asyncio.CancelledError:
            job.state = "cancelled"
            raise
        except CodegenError as exc:
            log.warning("code job %s failed: %s", job.id, exc)
            job.state, job.error = "failed", str(exc)
        except Exception as exc:
            log.exception("code job %s crashed", job.id)
            job.state, job.error = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            job.finished_at = utcnow()

    async def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.finished or job.task is None:
            return False
        job.task.cancel()
        return True

    async def stop(self) -> None:
        tasks = [job.task for job in self.jobs.values() if job.task is not None and not job.task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def events(self, job: CodeJob) -> AsyncIterator[bytes]:
        """Server-sent events for one job: its `state`, then `delta` chunks of the reply, then `done` or `error`."""
        yield _sse("state", job.snapshot())
        sent = 0
        while True:
            if len(job.text) < sent:  # the request was retried and the reply started over
                sent = 0
                yield _sse("restart", {})
            if len(job.text) > sent:
                yield _sse("delta", {"text": job.text[sent:]})
                sent = len(job.text)
            if job.finished:
                if job.state == "succeeded":
                    yield _sse("done", {"version": job.version, "explanation": job.explanation, "usage": job.usage})
                else:
                    yield _sse("error", {"message": job.error or f"the job was {job.state}", "state": job.state})
                return
            await asyncio.sleep(0.2)
