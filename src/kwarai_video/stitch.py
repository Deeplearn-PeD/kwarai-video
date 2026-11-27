"""Join each shot's selected take into one final video with ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .jobs import chosen_run
from .media import probe
from .models import MediaKind
from .store import Workspace


class StitchError(RuntimeError):
    pass


def collect_clips(ws: Workspace, slug: str) -> tuple[list[Path], list[str]]:
    """Return clip paths in script order, plus titles of shots without a usable take."""
    project = ws.load(slug)
    clips, missing = [], []
    for shot in project.shots:
        run = chosen_run(shot, ws.list_runs(slug, shot.id))
        if run and run.video_file:
            clips.append(ws.run_dir(slug, shot.id, run.id) / run.video_file)
        else:
            missing.append(shot.title)
    return clips, missing


def _has_audio(path: Path) -> bool:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
         str(path)], capture_output=True, text=True)
    return bool(out.stdout.strip())


def stitch(clips: list[Path], output: Path) -> Path:
    if shutil.which("ffmpeg") is None:
        raise StitchError("ffmpeg is not installed")
    if not clips:
        raise StitchError("no clips to stitch")
    output.parent.mkdir(parents=True, exist_ok=True)

    infos = [probe(c, MediaKind.VIDEO) for c in clips]
    width = max(i.width or 0 for i in infos) or 1280
    height = max(i.height or 0 for i in infos) or 720
    fps = round(max(i.fps or 24 for i in infos))

    # Normalise every clip to the same size/fps, add silent audio where missing, then concat.
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for c in clips:
        cmd += ["-i", str(c)]
    filters, labels = [], []
    for n, c in enumerate(clips):
        filters.append(
            f"[{n}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[v{n}]")
        if _has_audio(c):
            filters.append(f"[{n}:a]aresample=48000,aformat=channel_layouts=stereo[a{n}]")
        else:
            dur = infos[n].duration or 5
            filters.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={dur:.3f}[a{n}]")
        labels.append(f"[v{n}][a{n}]")
    filters.append(f"{''.join(labels)}concat=n={len(clips)}:v=1:a=1[v][a]")
    cmd += ["-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", str(output)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise StitchError(result.stderr.strip()[-2000:])
    return output


def stitch_project(ws: Workspace, slug: str) -> tuple[Path, list[str]]:
    clips, missing = collect_clips(ws, slug)
    out = stitch(clips, ws.exports_dir(slug) / "final.mp4")
    return out, missing
