"""Render LLM-written bpy scripts with Blender in background mode."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from ..models import Engine, RenderSettings
from . import LOG_FILE, RenderError, run_logged, tail

HARNESS = Path(__file__).with_name("blender_harness.py")
OBJECTS_FILE = "objects.json"  # saveable collections / objects of a take
BACKGROUND_FILE = "background.mp4"  # the background video, conformed to the render's size, fps and length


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


class BlenderRenderer:
    engine = Engine.BLENDER

    def __init__(self, binary: str = "blender", timeout: float = 3600.0):
        self.binary = binary
        self.timeout = timeout

    def status(self) -> tuple[bool, str]:
        version = blender_version(self.binary)
        return (True, f"Blender {version}") if version else (False, f"'{self.binary}' not found on PATH")

    async def _run(self, code: str, settings: RenderSettings, work_dir: Path, assets: dict[str, Path] | None,
                   log: Path, **job_extra) -> None:
        """Run the harness on `code` in `work_dir`. `job_extra` selects the mode (render / scan / export)."""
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
        code_ = await run_logged(cmd, log, self.timeout, cwd=work_dir)
        if code_ != 0:
            raise RenderError(f"Blender exited with code {code_}", _relevant(tail(log)))

    async def render_frames(self, code: str, settings: RenderSettings, run_dir: Path,
                            assets: dict[str, Path] | None = None, background: Path | None = None) -> Path:
        """Render the scene; with `background`, composite it over that video in Blender's compositor."""
        frames = run_dir / "frames"
        shutil.rmtree(frames, ignore_errors=True)
        frames.mkdir(parents=True)
        extra = {}
        if background is not None:
            conformed = await conform_background(background, settings, run_dir)
            extra["background"] = {"path": str(conformed.resolve()), "frames": settings.frame_count}
        try:
            await self._run(code, settings, run_dir, assets, run_dir / LOG_FILE,
                            manifest=str(run_dir / OBJECTS_FILE), **extra)
        finally:
            (run_dir / BACKGROUND_FILE).unlink(missing_ok=True)
        if not any(frames.glob("frame_*.png")):
            raise RenderError("Blender finished without writing frames", _relevant(tail(run_dir / LOG_FILE)))
        return frames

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
                           out_dir: Path, recenter: bool = True) -> tuple[dict[str, Path], dict]:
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


def _relevant(log: str) -> str:
    """Drop Blender's per-tile progress lines so the error is what the LLM and the user see."""
    lines = [ln for ln in log.splitlines() if not re.match(r"^(Fra:\d+|\s*Time:|Saved:)", ln)]
    return "\n".join(lines)[-6000:]
