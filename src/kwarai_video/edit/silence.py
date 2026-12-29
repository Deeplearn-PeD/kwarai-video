"""Finding the parts of the film without speech, and turning them into cuts.

Two detectors feed the cut list: the transcript (a gap no segment covers is "no voice", even over music) and
ffmpeg's `silencedetect` (no sound at all). `plan_cuts` then keeps a padding around every speech region,
never cuts through a cue and snaps the boundaries to the frame grid, so audio and video stay in step after
the cut. `TimeMap` translates original film time into edited film time for everything else (subtitles,
images).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Iterable

from .models import Cue, Cut, Silence, Transcript

SILENCE_LINE = re.compile(r"silence_(start|end):\s*(-?[\d.]+)")
Interval = tuple[float, float]


class SilenceError(RuntimeError):
    pass


def parse_silence(stderr: str, duration: float) -> list[Silence]:
    """The silences ffmpeg reported, from its `silencedetect` lines. A silence that runs to the end of the
    file has no `silence_end` line: it ends at `duration`."""
    silences: list[Silence] = []
    start = None
    for kind, value in SILENCE_LINE.findall(stderr):
        t = max(0.0, float(value))
        if kind == "start":
            start = t
        elif start is not None:
            silences.append(Silence(start=start, end=min(t, duration)))
            start = None
    if start is not None and duration > start:
        silences.append(Silence(start=start, end=duration))
    return silences


def detect_silence(media, noise_db: float, min_duration: float, duration: float) -> list[Silence]:
    """Silences of at least `min_duration` seconds, found by ffmpeg in a film or audio file."""
    if shutil.which("ffmpeg") is None:
        raise SilenceError("ffmpeg is not installed")
    cmd = ["ffmpeg", "-nostats", "-i", str(media), "-af",
           f"silencedetect=noise={noise_db:g}dB:d={min_duration:g}", "-f", "null", "-"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise SilenceError(f"ffmpeg could not detect silence: {result.stderr.strip()[-1500:]}")
    return parse_silence(result.stderr, duration)


def voice_gaps(transcript: Transcript, duration: float, min_duration: float) -> list[Silence]:
    """Parts of the film no transcript segment covers, at least `min_duration` long."""
    gaps: list[Silence] = []
    cursor = 0.0
    for seg in sorted(transcript.segments, key=lambda s: s.start):
        if seg.start - cursor >= min_duration:
            gaps.append(Silence(start=cursor, end=seg.start))
        cursor = max(cursor, seg.end)
    if duration - cursor >= min_duration:
        gaps.append(Silence(start=cursor, end=duration))
    return gaps


def subtract(intervals: list[Interval], holes: list[Interval]) -> list[Interval]:
    """The parts of `intervals` that no hole covers."""
    out: list[Interval] = []
    for interval in intervals:
        pieces = [interval]
        for hole in holes:
            pieces = [piece for p in pieces for piece in subtract_one(p, hole) if piece[1] > piece[0]]
        out += pieces
    return out


def subtract_one(interval: Interval, hole: Interval) -> list[Interval]:
    a, b = interval
    ha, hb = hole
    if hb <= a or ha >= b:
        return [interval]
    out = []
    if ha > a:
        out.append((a, ha))
    if hb < b:
        out.append((hb, b))
    return out


def intersect(a: list[Interval], b: list[Interval]) -> list[Interval]:
    """Where the ranges of `a` and `b` overlap."""
    out: list[Interval] = []
    for x, y in a:
        for u, v in b:
            if max(x, u) < min(y, v):
                out.append((max(x, u), min(y, v)))
    return sorted(out)


def merge(intervals: list[Interval], min_gap: float = 0.0) -> list[Interval]:
    """Sorted ranges, joined where they overlap or lie closer than `min_gap`."""
    out: list[Interval] = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1] + min_gap:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def plan_cuts(candidates: Iterable[Silence | Interval], cues: Iterable[Cue], padding: float, min_cut: float,
              fps: float, duration: float) -> list[Cut]:
    """Turn silences into cuts.

    Each candidate loses `padding` on both sides (so a word's onset is never clipped), then any cue it
    overlaps (a cue marks speech, whoever put it there), then its ends are moved to the frame grid. What is
    left must still be at least `min_cut` long to be worth cutting.
    """
    frame = 1.0 / fps

    def snap(t: float) -> float:
        return max(0.0, min(duration, round(t / frame) * frame))

    holes = [(c.start, c.end) for c in cues]
    pieces: list[Interval] = []
    for s in candidates:
        start, end = (s.start, s.end) if isinstance(s, Silence) else s
        for a, b in subtract([(start + padding, end - padding)], holes):
            a, b = snap(a), snap(b)
            if b - a >= min_cut - 1e-6:
                pieces.append((a, b))
    return [Cut(start=a, end=b) for a, b in merge(pieces, min_gap=frame / 2)]


class TimeMap:
    """How original film time becomes edited film time once the enabled cuts are removed."""

    def __init__(self, cuts: Iterable[Cut], duration: float):
        self.duration = duration
        self.cut_ranges = merge([(c.start, min(c.end, duration)) for c in cuts if c.enabled and c.end > c.start])
        self.kept = self._complement()
        self.offsets = [sum(b - a for a, b in self.kept[:i]) for i in range(len(self.kept))]

    def _complement(self) -> list[Interval]:
        kept: list[Interval] = []
        cursor = 0.0
        for a, b in self.cut_ranges:
            if a > cursor:
                kept.append((cursor, a))
            cursor = max(cursor, b)
        if self.duration > cursor:
            kept.append((cursor, self.duration))
        return kept

    @property
    def has_cuts(self) -> bool:
        return bool(self.cut_ranges)

    @property
    def edited_duration(self) -> float:
        return sum(b - a for a, b in self.kept)

    @property
    def cut_duration(self) -> float:
        return self.duration - self.edited_duration

    def to_edited(self, t: float) -> float:
        offset = 0.0
        for a, b in self.kept:
            if t < a:
                return offset  # inside a cut: where the cut closes
            if t <= b:
                return offset + (t - a)
            offset += b - a
        return offset

    def to_original(self, t: float) -> float:
        for (a, b), offset in zip(self.kept, self.offsets, strict=True):
            if t <= offset + (b - a):
                return a + (t - offset)
        return self.duration

    def remap(self, start: float, end: float) -> list[Interval]:
        """The parts of `[start, end]` that survive, in edited time."""
        out: list[Interval] = []
        for (a, b), offset in zip(self.kept, self.offsets, strict=True):
            lo, hi = max(a, start), min(b, end)
            if lo < hi:
                out.append((offset + (lo - a), offset + (hi - a)))
        return out
