"""Render LLM-written bpy scripts with Blender in background mode."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import AsyncGenerator
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ..models import Engine, RenderSettings
from . import LOG_FILE, RenderError, kill, relevant, run_logged, start_logged, tail, wait_logged

HARNESS = Path(__file__).with_name("blender_harness.py")
OBJECTS_FILE = "objects.json"  # saveable collections / objects of a take
BACKGROUND_FILE = "background.mp4"  # the background video, conformed to the render's size, fps and length
PREVIEW_FILE = "preview.png"  # a single still frame rendered for the Code tab
FRAME_POLL = 0.1  # seconds between checks for the next frame Blender writes


@lru_cache
def blender_version(binary: str) -> str | None:
    path = shutil.which(binary)
    if not path:
        return None
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"Blender\s+(\d+\.\d+(?:\.\d+)?)", out)
    return m.group(1) if m else None


def _png_complete(path: Path) -> bool:
    """Whether a PNG is fully written (ends with its IEND chunk)."""
    try:
        with open(path, "rb") as fh:
            if fh.seek(0, 2) < 12:
                return False
            fh.seek(-12, 2)
            return fh.read(12).endswith(b"IEND\xaeB`\x82")
    except OSError:
        return False


class Exited(Protocol):
    """What `_next_frame` needs from a process: whether it has ended."""

    @property
    def returncode(self) -> int | None: ...


@runtime_checkable
class BlenderTools(Protocol):
    """What the Blender-only routes need from the Blender renderer beyond rendering a take."""

    async def scan_objects(self, code: str, settings: RenderSettings, run_dir: Path,
                           assets: dict[str, Path] | None = None) -> list[dict]: ...

    async def export_asset(self, code: str, settings: RenderSettings, assets: dict[str, Path] | None,
                           kind: str, name: str, asset_name: str, formats: set[str], keep_animation: bool,
                           out_dir: Path, recenter: bool = True) -> tuple[dict[str, Path], dict[str, Any]]: ...

    async def preview_frame(self, code: str, settings: RenderSettings, run_dir: Path,
                            assets: dict[str, Path] | None = None, frame: int = 1, scale: int = 50) -> Path: ...


async def _next_frame(path: Path, proc: Exited) -> bytes | None:
    """Wait for Blender to finish writing `path`; return its bytes and delete it. None once Blender has exited."""
    while True:
        if _png_complete(path):
            data = path.read_bytes()
            path.unlink(missing_ok=True)
            return data
        if proc.returncode is not None:
            return None
        await asyncio.sleep(FRAME_POLL)


class BlenderRenderer:
    engine = Engine.BLENDER

    def __init__(self, binary: str = "blender", timeout: float = 3600.0):
        self.binary = binary
        self.timeout = timeout

    def status(self) -> tuple[bool, str]:
        version = blender_version(self.binary)
        return (True, f"Blender {version}") if version else (False, f"'{self.binary}' not found on PATH")

    async def _start(self, code: str, settings: RenderSettings, work_dir: Path, assets: dict[str, Path] | None,
                     log: Path, **job_extra) -> asyncio.subprocess.Process:
        """Start the harness on `code` in `work_dir`.

        `job_extra` selects the mode: render, scan, export or preview.
        """
        ok, detail = self.status()
        if not ok:
            raise RenderError(f"Blender is not available: {detail}")
        script = work_dir / "scene.py"
        script.write_text(code, encoding="utf-8")
        width, height = settings.size
        job = {
            "script": str(script),
            "frames_dir": str(work_dir / "frames"),
            "kw": {"width": width, "height": height, "fps": settings.fps, "frame_start": 1,
                   "frame_end": settings.frame_count, "duration": settings.duration, "seed": settings.seed,
                   "engine": settings.blender_engine.value, "samples": settings.samples,
                   "assets": {name: str(path.resolve()) for name, path in (assets or {}).items()}},
            **job_extra,
        }
        job_file = work_dir / "job.json"
        job_file.write_text(json.dumps(job, indent=2), encoding="utf-8")
        cmd = [shutil.which(self.binary) or self.binary, "-b", "--factory-startup", "-noaudio",
               "--python-exit-code", "1", "-P", str(HARNESS), "--", str(job_file)]
        return await start_logged(cmd, log, cwd=work_dir)

    async def _run(self, code: str, settings: RenderSettings, work_dir: Path, assets: dict[str, Path] | None,
                   log: Path, **job_extra) -> None:
        proc = await self._start(code, settings, work_dir, assets, log, **job_extra)
        code_ = await wait_logged(proc, log, self.timeout)
        if code_ != 0:
            raise RenderError(f"Blender exited with code {code_}", relevant(tail(log)))

    async def render_frames(self, code: str, settings: RenderSettings, run_dir: Path,
                            assets: dict[str, Path] | None = None,
                            background: Path | None = None) -> AsyncGenerator[bytes, None]:
        """Yield each frame as Blender writes it (the file is removed once handed over), so nothing piles up on
        disk. With `background`, composite the render over that video in Blender's compositor."""
        frames = run_dir / "frames"
        shutil.rmtree(frames, ignore_errors=True)
        frames.mkdir(parents=True)
        extra = {}
        if background is not None:
            conformed = await conform_background(background, settings, run_dir)
            extra["background"] = {"path": str(conformed.resolve()), "frames": settings.frame_count}
        proc = None
        try:
            proc = await self._start(code, settings, run_dir, assets, run_dir / LOG_FILE,
                                     manifest=str(run_dir / OBJECTS_FILE), **extra)
            produced = 0
            for i in range(1, settings.frame_count + 1):
                png = await _next_frame(frames / f"frame_{i:04d}.png", proc)
                if png is None:
                    break
                produced += 1
                yield png
            exit_code = await wait_logged(proc, run_dir / LOG_FILE, self.timeout)
            if exit_code != 0:
                raise RenderError(f"Blender exited with code {exit_code}", relevant(tail(run_dir / LOG_FILE)))
            if produced < settings.frame_count:
                raise RenderError(f"Blender wrote {produced} of {settings.frame_count} frames",
                                  relevant(tail(run_dir / LOG_FILE)))
        finally:
            if proc is not None and proc.returncode is None:
                await kill(proc)
            (run_dir / BACKGROUND_FILE).unlink(missing_ok=True)
            shutil.rmtree(frames, ignore_errors=True)

    async def preview_frame(self, code: str, settings: RenderSettings, run_dir: Path,
                            assets: dict[str, Path] | None = None, frame: int = 1, scale: int = 50) -> Path:
        """Render one frame at a reduced size for a quick look in the Code tab; returns the PNG path."""
        out = run_dir / PREVIEW_FILE
        out.unlink(missing_ok=True)
        log = run_dir / "preview.log"
        await self._run(code, settings, run_dir, assets, log,
                        preview={"frame": max(1, min(frame, settings.frame_count)), "path": str(out), "scale": scale,
                                 "samples": min(settings.samples, 16)})
        if not out.is_file():
            raise RenderError("Blender wrote no preview image", relevant(tail(log)))
        return out

    async def scan_objects(self, code: str, settings: RenderSettings, run_dir: Path,
                           assets: dict[str, Path] | None = None) -> list[dict]:
        """List the saveable collections / root objects a take's code creates (writes run_dir/objects.json)."""
        with tempfile.TemporaryDirectory(prefix="kwarai-scan-") as tmp:
            work = Path(tmp)
            await self._run(code, settings, work, assets, work / LOG_FILE, scan_only=True,
                            manifest=str(run_dir / OBJECTS_FILE))
        return json.loads((run_dir / OBJECTS_FILE).read_text(encoding="utf-8"))

    async def export_asset(self, code: str, settings: RenderSettings, assets: dict[str, Path] | None,
                           kind: str, name: str, asset_name: str, formats: set[str], keep_animation: bool,
                           out_dir: Path, recenter: bool = True) -> tuple[dict[str, Path], dict[str, Any]]:
        """Re-run `code` and save one collection / object family as .blend and/or .glb into out_dir.

        Returns ({format: path}, summary of what was saved).
        """
        out_dir.mkdir(parents=True, exist_ok=True)
        outputs = {fmt: out_dir / f"{asset_name}.{fmt}" for fmt in formats}
        with tempfile.TemporaryDirectory(prefix="kwarai-export-") as tmp:
            work = Path(tmp)
            spec = {"kind": kind, "name": name, "asset_name": asset_name, "keep_animation": keep_animation,
                    "recenter": recenter,
                    "summary": str(work / "summary.json"), **{fmt: str(path) for fmt, path in outputs.items()}}
            await self._run(code, settings, work, assets, work / LOG_FILE, export=spec)
            summary = json.loads((work / "summary.json").read_text(encoding="utf-8"))
        missing = [str(p) for p in outputs.values() if not p.is_file()]
        if missing:
            raise RenderError(f"Blender did not write {', '.join(missing)}")
        return outputs, summary


async def conform_background(video: Path, settings: RenderSettings, run_dir: Path) -> Path:
    """Re-encode `video` at the render's fps, scaled and centre-cropped to fill its frame, and exactly as many
    frames long (the last frame is held if the video is shorter), so frame N of the video is frame N of the render.
    """
    if shutil.which("ffmpeg") is None:
        raise RenderError("ffmpeg is not installed; it is needed to prepare the background video")
    width, height = settings.size
    out = run_dir / BACKGROUND_FILE
    vf = (f"fps={settings.fps},scale={width}:{height}:force_original_aspect_ratio=increase,"
          f"crop={width}:{height},setsar=1,tpad=stop_mode=clone:stop_duration={settings.duration + 1:g}")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(video), "-an", "-vf", vf, "-frames:v", str(settings.frame_count),
           "-c:v", "libx264", "-preset", "fast", "-crf", "12", "-pix_fmt", "yuv420p", str(out)]
    code = await run_logged(cmd, run_dir / LOG_FILE, timeout=1800)
    if code != 0 or not out.is_file():
        raise RenderError(f"ffmpeg could not prepare the background video {video.name} (exit {code})",
                          tail(run_dir / LOG_FILE))
    return out
