"""Local renderers for code-driven shots.

Every renderer yields PNG frames (an async iterator of PNG bytes); `finalize` streams them to ffmpeg, which
encodes them into `video.mp4`, and saves the last frame as `last_frame.jpg`. Code-driven takes therefore look
exactly like Seedance takes to the rest of the app (stitching, take selection, continue-from-previous), and no
frames pile up on disk while a long shot renders.
"""

from __future__ import annotations

import asyncio
import io
import re
import shutil
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PIL import Image

from ..models import Engine, RenderSettings

FRAME_PATTERN = "frame_%04d.png"
LOG_FILE = "render.log"
PROGRESS_LINE = re.compile(r"KWARAI: frame (\d+)/(\d+)")
# Lines a renderer prints many times per frame; dropped when the log is shown to the user or the LLM.
NOISY_LINE = re.compile(r"^(Fra:\d+|\s*Time:|\s*Sample \d+/\d+|Saved:|KWARAI: frame )")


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

    # A renderer is an async generator function (or returns a folder of PNG files); see FrameSource.

    def status(self) -> tuple[bool, str]:
        """(available, human-readable detail)."""
        ...

    def render_frames(self, code: str, settings: RenderSettings, run_dir: Path,
                      assets: dict[str, Path] | None = None) -> FrameSource:
        """Yield every frame as PNG bytes, in order. Raise RenderError on failure.

        `assets` maps asset names to files the scene code may load (models, textures, HDRIs, fonts). A renderer
        may also return a folder of PNG files instead (`finalize` accepts both).
        """
        ...


FrameSource = AsyncGenerator[bytes, None] | Path


async def start_logged(cmd: list[str], log_path: Path, cwd: Path | None = None) -> asyncio.subprocess.Process:
    """Start a subprocess with its combined output appended to log_path."""
    log = open(log_path, "ab")
    try:
        return await asyncio.create_subprocess_exec(*cmd, stdout=log, stderr=asyncio.subprocess.STDOUT,
                                                    stdin=asyncio.subprocess.DEVNULL, cwd=cwd)
    finally:
        log.close()


async def wait_logged(proc: asyncio.subprocess.Process, log_path: Path, timeout: float) -> int:
    """Wait for the process; kill it on timeout or cancellation."""
    try:
        return await asyncio.wait_for(proc.wait(), timeout)
    except TimeoutError:
        await kill(proc)
        raise RenderError(f"render timed out after {timeout:.0f} s", tail(log_path)) from None
    except asyncio.CancelledError:
        await kill(proc)
        raise


async def kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await asyncio.wait_for(proc.wait(), 30)


async def run_logged(cmd: list[str], log_path: Path, timeout: float, cwd: Path | None = None) -> int:
    """Run a subprocess, appending its combined output to log_path; kill it on timeout or cancellation."""
    return await wait_logged(await start_logged(cmd, log_path, cwd), log_path, timeout)


def tail(path: Path, chars: int = 8000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-chars:]
    except FileNotFoundError:
        return ""


def relevant(log: str, chars: int = 6000) -> str:
    """Drop per-frame progress lines, so the error is what the LLM and the user see."""
    lines = [ln for ln in log.splitlines() if not NOISY_LINE.match(ln)]
    return "\n".join(lines)[-chars:]


def progress(log: str) -> tuple[int, int] | None:
    """(frame, total) of the last progress line a renderer wrote, if any."""
    matches = list(PROGRESS_LINE.finditer(log))
    if not matches:
        return None
    last = matches[-1]
    return int(last[1]), int(last[2])


class FrameEncoder:
    """Feeds PNG frames to ffmpeg over stdin and gets `video.mp4` and `last_frame.jpg` from it.

    Progress is noted in the log as `KWARAI: frame i/n` lines, which the UI reads while the render runs.
    """

    def __init__(self, settings: RenderSettings, run_dir: Path, timeout: float = 1800.0):
        self.settings, self.run_dir, self.timeout = settings, run_dir, timeout
        self.log_file = run_dir / LOG_FILE
        self.total = settings.frame_count
        self.count = 0
        self.proc: asyncio.subprocess.Process | None = None
        self._log = None
        self._last = b""

    async def start(self) -> FrameEncoder:
        if shutil.which("ffmpeg") is None:
            raise RenderError("ffmpeg is not installed; it is needed to encode rendered frames")
        cmd = ["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-vcodec", "png",
               "-framerate", str(self.settings.fps), "-i", "pipe:0",
               "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-movflags", "+faststart", str(self.run_dir / "video.mp4")]
        self._log = open(self.log_file, "ab")
        self.proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                         stdout=asyncio.subprocess.DEVNULL, stderr=self._log)
        return self

    @property
    def _stdin(self) -> asyncio.StreamWriter:
        assert self.proc is not None and self.proc.stdin is not None  # started with stdin=PIPE
        return self.proc.stdin

    async def write(self, png: bytes) -> None:
        self.count += 1
        self._last = png
        self._note(f"KWARAI: frame {self.count}/{self.total}")
        self._stdin.write(png)
        try:
            await self._stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            await self.finish_process()
            raise RenderError("ffmpeg stopped encoding the frames", tail(self.log_file)) from None

    def _note(self, line: str) -> None:
        if self._log is not None:
            self._log.write((line + "\n").encode())
            self._log.flush()

    async def finish_process(self) -> int:
        assert self.proc is not None
        try:
            return await asyncio.wait_for(self.proc.wait(), self.timeout)
        except TimeoutError:
            await kill(self.proc)
            raise RenderError(f"ffmpeg timed out after {self.timeout:.0f} s", tail(self.log_file)) from None
        finally:
            if self._log is not None:
                self._log.close()
                self._log = None

    async def finish(self) -> RenderOutput:
        assert self.proc is not None
        self._stdin.close()  # EOF: ffmpeg writes the file trailer and exits
        code = await self.finish_process()
        if self.count == 0:
            raise RenderError("the renderer produced no frames", tail(self.log_file))
        if code != 0:
            raise RenderError(f"ffmpeg failed to encode frames (exit {code})", tail(self.log_file))
        with Image.open(io.BytesIO(self._last)) as im:
            im.convert("RGB").save(self.run_dir / "last_frame.jpg", quality=92)
        return RenderOutput(video_file="video.mp4", last_frame_file="last_frame.jpg", log_file=LOG_FILE)

    async def abort(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            await kill(self.proc)
        if self._log is not None:
            self._log.close()
            self._log = None


async def finalize(source: FrameSource, settings: RenderSettings, run_dir: Path,
                   keep_frames: bool = False) -> RenderOutput:
    """Encode frames to video.mp4 and extract last_frame.jpg.

    `source` is an async iterator of PNG bytes (frames are streamed) or a folder of `frame_*.png` files
    (deleted afterwards unless `keep_frames`).
    """
    encoder = await FrameEncoder(settings, run_dir).start()
    try:
        if isinstance(source, Path):
            frames = sorted(source.glob("frame_*.png"))
            if not frames:
                raise RenderError("the renderer produced no frames", tail(run_dir / LOG_FILE))
            for frame in frames:
                await encoder.write(frame.read_bytes())
        elif isinstance(source, AsyncGenerator):
            try:
                async for png in source:
                    await encoder.write(png)
            finally:
                await source.aclose()
            if encoder.count == 0:
                raise RenderError("the renderer produced no frames", tail(run_dir / LOG_FILE))
        output = await encoder.finish()
    except BaseException:
        await encoder.abort()
        raise
    if not keep_frames and isinstance(source, Path):
        shutil.rmtree(source, ignore_errors=True)
    return output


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
