"""Render LLM-written bpy scripts with Blender in background mode."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from ..models import Engine, RenderSettings
from . import LOG_FILE, RenderError, run_logged, tail

HARNESS = Path(__file__).with_name("blender_harness.py")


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

    async def render_frames(self, code: str, settings: RenderSettings, run_dir: Path,
                            assets: dict[str, Path] | None = None) -> Path:
        ok, detail = self.status()
        if not ok:
            raise RenderError(f"Blender is not available: {detail}")
        frames = run_dir / "frames"
        shutil.rmtree(frames, ignore_errors=True)
        frames.mkdir(parents=True)
        script = run_dir / "scene.py"
        script.write_text(code, encoding="utf-8")
        width, height = settings.size
        job = {
            "script": str(script),
            "frames_dir": str(frames),
            "kw": {"width": width, "height": height, "fps": settings.fps, "frame_start": 1,
                   "frame_end": settings.frame_count, "duration": settings.duration, "seed": settings.seed,
                   "engine": settings.blender_engine.value, "samples": settings.samples,
                   "assets": {name: str(path.resolve()) for name, path in (assets or {}).items()}},
        }
        job_file = run_dir / "job.json"
        job_file.write_text(json.dumps(job, indent=2), encoding="utf-8")
        log = run_dir / LOG_FILE
        cmd = [shutil.which(self.binary) or self.binary, "-b", "--factory-startup", "-noaudio",
               "--python-exit-code", "1", "-P", str(HARNESS), "--", str(job_file)]
        code_ = await run_logged(cmd, log, self.timeout, cwd=run_dir)
        if code_ != 0:
            raise RenderError(f"Blender exited with code {code_}", _relevant(tail(log)))
        if not any(frames.glob("frame_*.png")):
            raise RenderError("Blender finished without writing frames", _relevant(tail(log)))
        return frames


def _relevant(log: str) -> str:
    """Drop Blender's per-tile progress lines so the error is what the LLM and the user see."""
    lines = [ln for ln in log.splitlines() if not re.match(r"^(Fra:\d+|\s*Time:|Saved:)", ln)]
    return "\n".join(lines)[-6000:]
