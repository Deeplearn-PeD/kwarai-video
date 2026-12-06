"""Local renderers for code-driven shots.

Every renderer turns scene code into numbered PNG frames in `<run>/frames/`; `finalize` then encodes them into
`video.mp4` with ffmpeg and saves the last frame as `last_frame.jpg`, so code-driven takes look exactly like
Seedance takes to the rest of the app (stitching, take selection, continue-from-previous).
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PIL import Image

from ..models import Engine, RenderSettings

FRAME_PATTERN = "frame_%04d.png"
LOG_FILE = "render.log"


class RenderError(RuntimeError):
    """A render failed. `log` holds the renderer output that is shown to the user and sent to the LLM."""

    def __init__(self, message: str, log: str = ""):
        super().__init__(message)
        self.log = log or message


@dataclass
class RenderOutput:
    video_file: str
    last_frame_file: str
    log_file: str


class Renderer(Protocol):
    engine: Engine

    def status(self) -> tuple[bool, str]:
        """(available, human-readable detail)."""
        ...

    async def render_frames(self, code: str, settings: RenderSettings, run_dir: Path,
                            assets: dict[str, Path] | None = None) -> Path:
        """Render every frame into run_dir/frames and return that directory. Raise RenderError on failure.

        `assets` maps asset names to files the scene code may load (models, textures, HDRIs, fonts).
        """
        ...


async def run_logged(cmd: list[str], log_path: Path, timeout: float, cwd: Path | None = None) -> int:
    """Run a subprocess, appending its combined output to log_path; kill it on timeout or cancellation."""
    with open(log_path, "ab") as log:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=log, stderr=asyncio.subprocess.STDOUT,
                                                    stdin=asyncio.subprocess.DEVNULL, cwd=cwd)
        try:
            return await asyncio.wait_for(proc.wait(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RenderError(f"render timed out after {timeout:.0f} s", tail(log_path))
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            raise


def tail(path: Path, chars: int = 8000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-chars:]
    except FileNotFoundError:
        return ""


async def finalize(frames_dir: Path, settings: RenderSettings, run_dir: Path, keep_frames: bool = False) -> RenderOutput:
    """Encode rendered frames to video.mp4 and extract last_frame.jpg."""
    frames = sorted(frames_dir.glob("frame_*.png"))
    if not frames:
        raise RenderError("the renderer produced no frames", tail(run_dir / LOG_FILE))
    if shutil.which("ffmpeg") is None:
        raise RenderError("ffmpeg is not installed; it is needed to encode rendered frames")
    start = int(frames[0].stem.split("_")[-1])
    cmd = ["ffmpeg", "-y", "-v", "error", "-framerate", str(settings.fps), "-start_number", str(start),
           "-i", str(frames_dir / FRAME_PATTERN), "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-pix_fmt", "yuv420p", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-movflags", "+faststart",
           str(run_dir / "video.mp4")]
    code = await run_logged(cmd, run_dir / LOG_FILE, timeout=1800)
    if code != 0:
        raise RenderError(f"ffmpeg failed to encode frames (exit {code})", tail(run_dir / LOG_FILE))
    with Image.open(frames[-1]) as im:
        im.convert("RGB").save(run_dir / "last_frame.jpg", quality=92)
    if not keep_frames:
        shutil.rmtree(frames_dir, ignore_errors=True)
    return RenderOutput(video_file="video.mp4", last_frame_file="last_frame.jpg", log_file=LOG_FILE)


async def add_soundtrack(run_dir: Path, audio: Path, settings: RenderSettings) -> None:
    """Mux an audio file onto run_dir/video.mp4, trimmed (or padded with silence) to the video's length."""
    video = run_dir / "video.mp4"
    tmp = run_dir / "video.audio.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0",
           "-c:v", "copy", "-af", f"apad,atrim=0:{settings.frame_count / settings.fps:.3f}", "-c:a", "aac",
           "-b:a", "192k", "-movflags", "+faststart", str(tmp)]
    code = await run_logged(cmd, run_dir / LOG_FILE, timeout=600)
    if code != 0:
        raise RenderError(f"ffmpeg failed to add the soundtrack (exit {code})", tail(run_dir / LOG_FILE))
    tmp.replace(video)
