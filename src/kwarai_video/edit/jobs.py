"""The editing steps as background jobs: transcribing, detecting silence, suggesting images, generating an
image, rendering.

Like code jobs they live in memory, stream their progress over server-sent events and can be cancelled. One
job runs per project at a time, so two steps never write the EDL at once; each step works on its own copy
and only touches the EDL at the end, through `Workspace.editing`, so a change made in a form meanwhile is
not overwritten.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..media import MediaInfo, MediaKind, probe
from ..models import Project, new_id, utcnow
from ..renderers import RenderError
from ..store import Workspace, file_stamp
from .images import ImageError, ImageMaker, aspect_for, asset_name_for, project_images
from .models import Cut, EditDoc, Quality, SilenceReport, Transcript
from .render import render_edit
from .silence import SilenceError, detect_silence, intersect, plan_cuts, voice_gaps
from .subtitles import build_cues
from .suggest import Suggester, SuggestError
from .transcribe import TranscribeError, Transcriber, extract_audio

log = logging.getLogger(__name__)

MAX_JOBS = 50  # remembered per process, so a page can re-attach to the last job of a project
FILM = "final.mp4"
TRANSCRIPT_FILE = "transcript.json"
SILENCE_FILE = "silence.json"
AUDIO_FILE = "audio.wav"


class EditBusy(Exception):
    """A step is already running for this project."""


@dataclass
class EditJob:
    id: str
    slug: str
    kind: str
    started_at: datetime = field(default_factory=utcnow)
    state: str = "running"  # running | succeeded | failed | cancelled
    progress: float | None = None  # 0..1 when the step can tell, else None
    message: str = ""
    error: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    finished_at: datetime | None = None
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def finished(self) -> bool:
        return self.state != "running"

    def snapshot(self) -> dict[str, Any]:
        """What the UI is told about the job (JSON-safe)."""
        return {"id": self.id, "kind": self.kind, "state": self.state, "progress": self.progress,
                "message": self.message, "error": self.error, "result": self.result,
                "startedAt": self.started_at.isoformat(),
                "finishedAt": self.finished_at.isoformat() if self.finished_at else None}


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class EditJobRunner:
    def __init__(self, ws: Workspace, transcriber: Transcriber, suggester: Suggester, image_maker: ImageMaker,
                 timeout: float = 3600.0):
        self.ws, self.transcriber, self.suggester, self.image_maker = ws, transcriber, suggester, image_maker
        self.timeout = timeout
        self.jobs: OrderedDict[str, EditJob] = OrderedDict()

    # ----- job bookkeeping ----------------------------------------------------------------
    def get(self, job_id: str) -> EditJob | None:
        return self.jobs.get(job_id)

    def latest(self, slug: str, kind: str | None = None) -> EditJob | None:
        """The most recent job of a project (of a kind, when given), finished or not."""
        for job in reversed(self.jobs.values()):
            if job.slug == slug and (kind is None or job.kind == kind):
                return job
        return None

    def active(self, slug: str) -> EditJob | None:
        job = self.latest(slug)
        return job if job is not None and not job.finished else None

    async def start(self, slug: str, kind: str, work: Callable[[EditJob], Awaitable[None]]) -> EditJob:
        running = self.active(slug)
        if running is not None:
            raise EditBusy(f"a {running.kind} job is already running for this project; wait for it or cancel it")
        job = EditJob(id=new_id(), slug=slug, kind=kind)
        self.jobs[job.id] = job
        while len(self.jobs) > MAX_JOBS:
            oldest = next(iter(self.jobs.values()))
            if not oldest.finished:
                break
            self.jobs.pop(oldest.id)
        job.task = asyncio.create_task(self._run(job, work))
        return job

    async def _run(self, job: EditJob, work: Callable[[EditJob], Awaitable[None]]) -> None:
        try:
            await work(job)
            if job.state == "running":
                job.state, job.progress = "succeeded", 1.0
        except asyncio.CancelledError:
            job.state = "cancelled"
            raise
        except (TranscribeError, SilenceError, SuggestError, ImageError, RenderError) as exc:
            log.warning("edit job %s (%s) failed: %s", job.id, job.kind, exc)
            job.state, job.error = "failed", str(exc)
        except Exception as exc:
            log.exception("edit job %s (%s) crashed", job.id, job.kind)
            job.state, job.error = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            job.finished_at = utcnow()

    async def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if job is None or job.finished or job.task is None:
            return False
        job.cancel.set()  # for steps that poll it (the model in its thread)
        job.task.cancel()
        await asyncio.sleep(0)  # let the task take the cancellation, so its state is settled
        if job.state == "running":  # it had not even started: it never will
            job.state, job.finished_at = "cancelled", utcnow()
        return True

    async def stop(self) -> None:
        tasks = [job.task for job in self.jobs.values() if job.task is not None and not job.task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def events(self, job: EditJob) -> AsyncIterator[bytes]:
        """Server-sent events for one job: its `state`, then `progress` as it changes, then `done` or `failed`.
        (`failed` rather than `error`: EventSource already has an `error` event of its own.)"""
        yield _sse("state", job.snapshot())
        sent = (None, None)
        while True:
            current = (job.progress, job.message)
            if current != sent:
                yield _sse("progress", {"progress": job.progress, "message": job.message})
                sent = current
            if job.finished:
                if job.state == "succeeded":
                    yield _sse("done", job.result)
                else:
                    yield _sse("failed", {"message": job.error or f"the job was {job.state}", "state": job.state})
                return
            await asyncio.sleep(0.2)

    # ----- shared helpers -----------------------------------------------------------------
    def film(self, slug: str) -> Path:
        film = self.ws.exports_file(slug, FILM)
        if not film.is_file():
            raise RenderError(f"{FILM} does not exist yet: stitch the film first")
        return film

    def film_info(self, slug: str) -> MediaInfo:
        info = probe(self.film(slug), MediaKind.VIDEO)
        if info.error or not info.duration:
            raise RenderError(f"the film could not be read: {info.error or 'no duration'}")
        return info

    def transcript(self, slug: str) -> Transcript | None:
        return self.ws.load_edit_json(slug, TRANSCRIPT_FILE, Transcript)

    def project(self, slug: str) -> Project:
        """The project as it is now (the one the request started with may be stale by the time a job reads it)."""
        return self.ws.load(slug)

    def plan(self, doc: EditDoc, duration: float, fps: float, transcript: Transcript | None,
             report: SilenceReport | None) -> list[Cut]:
        """The automatic cuts for the EDL's settings, behind the manual ones."""
        s = doc.settings
        candidates: list[tuple[float, float]] = []
        if s.silence_source in ("ffmpeg", "both") and report is not None:
            candidates = [(x.start, x.end) for x in report.silences]
        if s.silence_source in ("voice", "both"):
            gaps = ([(x.start, x.end) for x in voice_gaps(transcript, duration, s.min_silence)]
                    if transcript is not None else [])
            candidates = intersect(candidates, gaps) if s.silence_source == "both" else gaps
        planned = plan_cuts(candidates, doc.cues, s.padding, s.min_silence, fps, duration)
        return [c for c in doc.cuts if c.manual] + planned

    # ----- the steps ------------------------------------------------------------------------
    async def transcribe(self, project: Project, language: str | None) -> EditJob:
        return await self.start(project.slug, "transcribe", lambda job: self._transcribe(job, project, language))

    async def _transcribe(self, job: EditJob, project: Project, language: str | None) -> None:
        slug = project.slug
        film = self.film(slug)
        stamp = file_stamp(film)
        info = self.film_info(slug)
        job.message = "Extracting the audio"
        wav = self.ws.edit_path(slug, AUDIO_FILE)
        await asyncio.to_thread(extract_audio, film, wav)
        available, detail = self.transcriber.status()
        if not available:
            raise TranscribeError(f"no speech-to-text engine is available: {detail}")
        job.message = f"Transcribing: {detail}"
        job.progress = 0.0
        # The script helps the model with the names and terms of this film.
        transcript = await self.transcriber.transcribe(
            wav, info.duration or 0.0, language, self.project(slug).script.strip()[:500] or None,
            on_progress=lambda p: setattr(job, "progress", p), cancel=job.cancel)
        if not transcript.segments:
            raise TranscribeError("no speech was found in the film's audio track")
        with self.ws.editing(slug) as doc:
            self.ws.save_edit_json(slug, TRANSCRIPT_FILE, transcript)
            doc.source_version, doc.language = stamp, transcript.language
            s = doc.settings
            doc.cues = sorted([*(c for c in doc.cues if c.manual), *build_cues(
                transcript, s.max_chars, s.max_lines, s.max_cue, s.min_cue, s.cue_gap)], key=lambda c: c.start)
            doc.cuts = self.plan(doc, info.duration or 0.0, info.fps or 25, transcript, None)
        job.result = {"language": transcript.language, "segments": len(transcript.segments),
                      "words": transcript.word_count}

    async def detect(self, project: Project) -> EditJob:
        return await self.start(project.slug, "silence", lambda job: self._detect(job, project))

    async def _detect(self, job: EditJob, project: Project) -> None:
        slug = project.slug
        info = self.film_info(slug)
        doc = self.ws.load_edit(slug)
        report = None
        if doc.settings.silence_source in ("ffmpeg", "both"):
            job.message = "Detecting silence with ffmpeg"
            wav = self.ws.edit_path(slug, AUDIO_FILE)
            silences = await asyncio.to_thread(
                detect_silence, wav if wav.is_file() else self.film(slug), doc.settings.silence_db,
                doc.settings.min_silence, info.duration or 0.0)
            report = SilenceReport(threshold_db=doc.settings.silence_db, min_duration=doc.settings.min_silence,
                                   duration=info.duration or 0.0, silences=silences)
            self.ws.save_edit_json(slug, SILENCE_FILE, report)
        with self.ws.editing(slug) as doc:
            doc.cuts = self.plan(doc, info.duration or 0.0, info.fps or 25, self.transcript(slug), report)
            cuts = doc.enabled_cuts()
        job.result = {"cuts": len(cuts), "silences": len(report.silences) if report else 0}

    async def suggest(self, project: Project, instructions: str) -> EditJob:
        return await self.start(project.slug, "suggest", lambda job: self._suggest(job, project, instructions))

    async def _suggest(self, job: EditJob, project: Project, instructions: str) -> None:
        slug = project.slug
        doc = self.ws.load_edit(slug)
        if not any(c.text.strip() for c in doc.cues):
            raise SuggestError("transcribe the film first: the suggestions come from what is said")
        info = self.film_info(slug)
        assets_dir = self.ws.assets_dir(slug)
        images = project_images(assets_dir)
        job.message = "The LLM is reading the transcript"
        suggestions, usage = await self.suggester.suggest(
            self.project(slug), sorted(doc.cues, key=lambda c: c.start), info.duration or 0.0, images, assets_dir,
            instructions, doc.settings.image_duration, on_text=None)
        if not suggestions:
            raise SuggestError("the LLM suggested no images; try extra instructions (e.g. the style you want)")
        with self.ws.editing(slug) as doc:
            doc.insertions = [*(i for i in doc.insertions if i.status != "suggested"), *suggestions]
        job.result = {"suggestions": len(suggestions), "usage": usage}

    async def generate(self, project: Project, insertion_id: str, prompt: str) -> EditJob:
        return await self.start(project.slug, "generate",
                                lambda job: self._generate(job, project, insertion_id, prompt))

    async def _generate(self, job: EditJob, project: Project, insertion_id: str, prompt: str) -> None:
        slug = project.slug
        available, detail = self.image_maker.status()
        if not available:
            raise ImageError(f"images cannot be generated: {detail}")
        insertion = next((i for i in self.ws.load_edit(slug).insertions if i.id == insertion_id), None)
        if insertion is None:
            raise ImageError("that insertion no longer exists")
        if not prompt.strip():
            raise ImageError("write a prompt for the image first")
        info = self.film_info(slug)
        job.message = f"Generating the image with {self.image_maker.provider}"
        data, ext = await self.image_maker.generate(prompt.strip(), aspect_for(info.width or 1280, info.height or 720))
        name = self.ws.import_asset(slug, asset_name_for(prompt, ext), data)
        with self.ws.editing(slug) as doc:
            current = next((i for i in doc.insertions if i.id == insertion_id), None)
            if current is not None:
                current.asset, current.prompt, current.status = name, prompt.strip(), "accepted"
        job.result = {"asset": name, "insertion": insertion_id}

    async def render(self, project: Project, quality: Quality) -> EditJob:
        return await self.start(project.slug, "render", lambda job: self._render(job, project, quality))

    async def _render(self, job: EditJob, project: Project, quality: Quality) -> None:
        slug = project.slug
        film = self.film(slug)
        info = self.film_info(slug)
        doc = self.ws.load_edit(slug)
        output = self.ws.exports_file(slug, "final_edited.mp4" if quality == "final" else "edit_preview.mp4")
        job.message, job.progress = "Rendering the edited film", 0.0
        record = await render_edit(
            film, info, doc, self.ws.assets_dir(slug), self.ws.edit_path(slug, "render"), output, quality,
            on_progress=lambda p: setattr(job, "progress", p), timeout=self.timeout)
        with self.ws.editing(slug) as doc:
            doc.render = record
        job.result = {"output": record.output, "duration": record.duration, "quality": quality}
