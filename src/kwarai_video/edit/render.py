"""Rendering the EDL into an edited film with one pass of ffmpeg.

The filter graph does, in order: cut (the kept ranges of picture and sound, joined again), overlay the
inserted images, burn in the subtitles, normalise the audio. Everything is compiled from the EDL at render
time and the source film is never touched. Progress comes from ffmpeg's `-progress` output; cancelling the
job kills the process.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from ..media import MediaInfo, MediaKind, probe
from ..renderers import RenderError, tail, wait_logged
from ..store import content_version, file_stamp
from .models import EditDoc, EditSettings, Quality, RenderRecord
from .silence import TimeMap
from .subtitles import CueLine, to_ass, to_srt, to_vtt

ZOOM = 0.08  # how far a Ken Burns insert zooms in over its duration
PRESETS = {"preview": ("veryfast", "28"), "final": ("medium", "18")}  # x264 preset and crf
LOG_NAME = "render.log"  # in the work dir (ffmpeg runs there)
LOG_FILE = "render/" + LOG_NAME  # as the EDL records it: relative to the project's edit/ folder
SUBS_NAME = "subs.ass"  # burned in; written to the work dir
SOFT_NAME = "subs.srt"  # muxed as a track
OUT_TIME = re.compile(r"^out_time=(\d+):(\d+):(\d+\.?\d*)")
Progress = Callable[[float], None]


@dataclass
class Overlay:
    """An accepted insertion, in edited time, with the file to show."""

    at: float
    duration: float
    mode: str
    position: str
    path: Path
    fade: bool
    ken_burns: bool


@dataclass
class Subtitles:
    """The cues of the edited film (edited time), and the files they went into."""

    lines: list[CueLine]
    burned: bool
    soft: bool


def _n(x: float) -> str:
    """A number for a filter graph: short, no exponent, always a digit."""
    s = f"{x:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _even(v: float) -> int:
    return max(2, round(v / 2) * 2)


def overlays_of(doc: EditDoc, tmap: TimeMap, assets_dir: Path) -> list[Overlay]:
    """Accepted insertions whose moment survives the cuts, in edited time. The image must exist and be a
    readable picture: an unreadable one would not make ffmpeg fail, but hang (it loops a still it cannot
    decode), so it is refused here, by name."""
    out: list[Overlay] = []
    for ins in doc.accepted():
        if not ins.asset or ins.duration <= 0:
            continue
        path = assets_dir / ins.asset
        if not path.is_file():
            continue
        try:
            with Image.open(path) as im:
                im.verify()  # reads the header and checksums, not the pixels
        except OSError as exc:
            raise RenderError(f"{ins.asset} is not a readable image ({exc})", "") from exc
        parts = tmap.remap(ins.at, ins.end)
        if not parts:
            continue  # the whole insertion fell into a cut
        at, end = parts[0]
        duration = min(ins.duration, end - at)
        if duration >= 0.2:
            out.append(Overlay(at, duration, ins.mode, ins.position, path, ins.fade, doc.settings.ken_burns))
    return sorted(out, key=lambda o: o.at)


def settings_version(doc: EditDoc) -> str:
    """Identifies everything in the EDL that changes the rendered film (not the ids: re-detecting the same
    cuts must not make a render look outdated)."""
    data = {
        "settings": doc.settings.model_dump(mode="json"),
        "cuts": sorted((c.start, c.end) for c in doc.enabled_cuts()),
        "cues": [(c.start, c.end, c.text) for c in sorted(doc.cues, key=lambda c: c.start)
                 if c.text.strip() and c.enabled],
        "insertions": sorted((i.at, i.duration, i.mode, i.position, i.asset, i.fade) for i in doc.accepted()),
    }
    return content_version(repr(data).encode())


def filter_graph(info: MediaInfo, tmap: TimeMap, overlays: list[Overlay], settings: EditSettings,
                 quality: Quality, subs: Subtitles) -> str:
    """The whole edit as one filter graph. Cut points are on the frame grid (see plan_cuts), so trimming the
    picture by frames and the sound by samples removes exactly the same span, and they stay in step."""
    width, height = info.width or 1280, info.height or 720
    fps = info.fps or 25
    parts: list[str] = []

    # ----- the cut: trim every kept range of both streams and join them again -----------------
    if tmap.has_cuts:
        labels = []
        for n, (a, b) in enumerate(tmap.kept):
            parts.append(f"[0:v]trim={_n(a)}:{_n(b)},setpts=PTS-STARTPTS[v{n}]")
            parts.append(f"[0:a]atrim={_n(a)}:{_n(b)},asetpts=PTS-STARTPTS[a{n}]")
            labels.append(f"[v{n}][a{n}]")
        parts.append(f"{''.join(labels)}concat=n={len(tmap.kept)}:v=1:a=1[base][a0]")
    else:
        parts.append("[0:v]null[base]")
        parts.append("[0:a]anull[a0]")

    # ----- the inserted images: looped stills, faded in and out, overlaid on their moment ---------
    previous = "base"
    for k, o in enumerate(overlays, start=1):
        frames = max(1, round(o.duration * fps))
        if o.mode == "pip":
            w = _even(width * settings.pip_scale)
            m = settings.pip_margin
            chain = [f"scale={w}:-2", "drawbox=x=0:y=0:w=iw:h=ih:color=white@0.9:t=2"]
            x, y = {"br": (f"W-w-{m}", f"H-h-{m}"), "bl": (f"{m}", f"H-h-{m}"),
                    "tr": (f"W-w-{m}", f"{m}"), "tl": (f"{m}", f"{m}")}[o.position]
            position = f"{x}:{y}"
        else:
            # Work at twice the size so the zoom has something to resolve; the slow push-in keeps a still
            # from looking frozen.
            chain = [f"scale={2 * width}:{2 * height}:force_original_aspect_ratio=increase,"
                     f"crop={2 * width}:{2 * height}"]
            if o.ken_burns:
                chain.append(f"zoompan=z='1+{_n(ZOOM)}*on/{frames}':x='iw/2-(iw/zoom/2)':"
                             f"y='ih/2-(ih/zoom/2)':d=1:s={width}x{height}:fps={_n(fps)}")
            else:
                chain.append(f"scale={width}:{height}")
            position = "0:0"
        chain.append("format=rgba")
        fade = settings.image_fade
        if o.fade and fade > 0 and o.duration > 2 * fade:
            chain.append(f"fade=t=in:st=0:d={_n(fade)}:alpha=1,"
                         f"fade=t=out:st={_n(o.duration - fade)}:d={_n(fade)}:alpha=1")
        chain.append(f"setpts=PTS+{_n(o.at)}/TB[img{k}]")
        parts.append(f"[{k}:v]" + ",".join(chain))
        # The image stream only exists during its moment: before it starts the picture passes through, and
        # eof_action=pass lets it through again once the image ends.
        parts.append(f"[{previous}][img{k}]overlay={position}:eof_action=pass:"
                     f"enable='between(t,{_n(o.at)},{_n(o.at + o.duration)})'[v{k}]")
        previous = f"v{k}"

    if quality == "preview":
        parts.append(f"[{previous}]scale=640:-2[small]")
        previous = "small"
    # Subtitles last, so they are readable over an inserted image too. The file is named relative to the
    # working directory: a path with ':' or spaces would have to be escaped inside the graph.
    parts.append(f"[{previous}]ass={SUBS_NAME}[vout]" if subs.burned else f"[{previous}]null[vout]")

    audio = []
    if settings.highpass > 0:
        audio.append(f"highpass=f={_n(settings.highpass)}")
    if settings.loudnorm:
        audio.append("loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000")  # loudnorm works at 192 kHz
    parts.append("[a0]" + (",".join(audio) or "anull") + "[aout]")
    return ";".join(parts)


def command(film: Path, info: MediaInfo, graph: str, overlays: list[Overlay], subs: Subtitles, output: Path,
            quality: Quality) -> list[str]:
    fps = _n(info.fps or 25)
    cmd = ["ffmpeg", "-y", "-v", "error", "-nostats", "-progress", "pipe:1", "-i", str(film)]
    for o in overlays:
        cmd += ["-loop", "1", "-framerate", fps, "-t", _n(o.duration), "-i", str(o.path)]
    if subs.soft:
        cmd += ["-i", SOFT_NAME]
    cmd += ["-filter_complex", graph, "-map", "[vout]", "-map", "[aout]"]
    if subs.soft:
        cmd += ["-map", f"{len(overlays) + 1}:s", "-c:s", "mov_text"]
    preset, crf = PRESETS[quality]
    cmd += ["-c:v", "libx264", "-preset", preset, "-crf", crf, "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)]
    return cmd


def subtitles_for(doc: EditDoc, tmap: TimeMap) -> Subtitles:
    """The cues of the edited film: each cue is clipped to what survives of it (one cue may fall entirely in
    a cut, which is what one wants: no speech, no subtitle)."""
    lines: list[CueLine] = []
    for cue in sorted(doc.cues, key=lambda c: c.start):
        if not cue.text.strip() or not cue.enabled:
            continue
        for a, b in tmap.remap(cue.start, cue.end):
            if b - a >= 0.2:
                lines.append((a, b, cue.text))
    mode = doc.settings.subtitle_mode
    return Subtitles(lines, burned=doc.settings.subtitles and mode == "burn", soft=mode == "soft")


def write_subtitle_files(work_dir: Path, subs: Subtitles, doc: EditDoc, info: MediaInfo) -> None:
    """The ASS to burn in, the SRT to mux as a track, into the render folder (ffmpeg runs there)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    if subs.burned:
        (work_dir / SUBS_NAME).write_text(
            to_ass(subs.lines, doc.settings.style, info.width or 1280, info.height or 720), encoding="utf-8")
    if subs.soft:
        (work_dir / SOFT_NAME).write_text(to_srt(subs.lines), encoding="utf-8")


async def _follow(proc: asyncio.subprocess.Process, duration: float, on_progress: Progress | None) -> None:
    """Read ffmpeg's progress report until it ends."""
    assert proc.stdout is not None
    while line := await proc.stdout.readline():
        found = OUT_TIME.match(line.decode(errors="replace"))
        if found and on_progress is not None and duration:
            hours, mins, secs = (float(g) for g in found.groups())
            on_progress(min(1.0, (hours * 3600 + mins * 60 + secs) / duration))


async def render_edit(film: Path, info: MediaInfo, doc: EditDoc, assets_dir: Path, work_dir: Path, output: Path,
                      quality: Quality, on_progress: Progress | None = None, timeout: float = 3600.0) -> RenderRecord:
    """Render the EDL into `output`, plus `.srt` and `.vtt` sidecars next to it.

    ffmpeg runs in `work_dir` (where the subtitle files are) and its log goes to `render/render.log` there.
    Raises RenderError, with the log's tail, when ffmpeg fails or times out; a cancelled task kills ffmpeg.
    """
    if shutil.which("ffmpeg") is None:
        raise RenderError("ffmpeg is not installed")
    work_dir.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    log_path = work_dir / LOG_NAME
    tmap = TimeMap(doc.enabled_cuts(), info.duration or 0.0)
    subs = subtitles_for(doc, tmap)
    write_subtitle_files(work_dir, subs, doc, info)
    overlays = overlays_of(doc, tmap, assets_dir)
    graph = filter_graph(info, tmap, overlays, doc.settings, quality, subs)
    cmd = command(film, info, graph, overlays, subs, output, quality)
    expected = tmap.edited_duration or info.duration or 0.0

    log = open(log_path, "ab")
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=log,
                                                    stdin=asyncio.subprocess.DEVNULL, cwd=work_dir)
    finally:
        log.close()
    follower = asyncio.create_task(_follow(proc, expected, on_progress))
    try:
        code = await wait_logged(proc, log_path, timeout)  # kills ffmpeg on a timeout or on cancellation
    except BaseException:
        output.unlink(missing_ok=True)  # ffmpeg had already opened the file
        raise
    finally:
        follower.cancel()
        await asyncio.gather(follower, return_exceptions=True)
    if code != 0:
        output.unlink(missing_ok=True)
        raise RenderError(f"ffmpeg failed to render the edit (exit {code})", tail(log_path))

    measured = probe(output, MediaKind.VIDEO)
    if doc.settings.subtitles:
        output.with_suffix(".srt").write_text(to_srt(subs.lines), encoding="utf-8")
        output.with_suffix(".vtt").write_text(to_vtt(subs.lines), encoding="utf-8")
    if on_progress is not None:
        on_progress(1.0)
    return RenderRecord(
        output=output.name, quality=quality, settings_version=settings_version(doc), source_version=file_stamp(film),
        duration=measured.duration, cuts=len(doc.enabled_cuts()),
        cues=sum(1 for c in doc.cues if c.enabled and c.text.strip()), insertions=len(overlays), log_file=LOG_FILE)
