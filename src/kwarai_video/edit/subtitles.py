"""Subtitles: cues chunked from the transcript's word timestamps, written as SRT, WebVTT and ASS.

The ASS file carries its own style header (fonts, colours, outline), so ffmpeg's `ass` filter burns in
exactly the look the EDL asks for; the SRT and VTT are the sidecars for platforms that take them. All times
handed to the writers are already in edited film time.
"""

from __future__ import annotations

from .models import Cue, SubtitleStyle, Transcript

SENTENCE_END = ".!?。？！…"
PAUSE = 0.6  # a gap between words longer than this ends a cue
CueLine = tuple[float, float, str]


def _pack(words: list, max_chars: int, max_lines: int, max_cue: float) -> list[list]:
    """Group words into cues: at most `max_chars` per line and `max_lines` lines, at most `max_cue` seconds,
    and never across a sentence end or a long pause."""
    groups: list[list] = []
    current: list = []
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        candidate = [*current, w]
        too_long = sum(len(x.text) for x in candidate) > max_chars * max_lines or w.end - candidate[0].start > max_cue
        if current and too_long:
            groups.append(current)
            current = [w]
        else:
            current = candidate
        ends = not w.text.rstrip() or w.text.rstrip().endswith(tuple(SENTENCE_END))
        if nxt is None or ends or nxt.start - w.end > PAUSE:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return [g for g in groups if g]


def build_cues(transcript: Transcript, max_chars: int = 42, max_lines: int = 2, max_cue: float = 6.0,
               min_cue: float = 1.0, gap: float = 0.08) -> list[Cue]:
    """Subtitle cues from a transcript, shortest rules first: lines that fit, a pause or sentence ends a cue,
    and every cue stays long enough to be read."""
    lines: list[CueLine] = []
    for seg in transcript.segments:
        text = " ".join(seg.text.split())
        if not text:
            continue
        if not seg.words:
            lines.append((seg.start, seg.end, text))
            continue
        for group in _pack(seg.words, max_chars, max_lines, max_cue):
            words = [w.text.strip() for w in group if w.text.strip()]
            if words:
                lines.append((group[0].start, group[-1].end, " ".join(words)))
    # Readability: a cue lasts at least `min_cue`, when the next one leaves room; neighbours never overlap.
    cues: list[Cue] = []
    for i, (start, end, text) in enumerate(lines):
        nxt = lines[i + 1][0] if i + 1 < len(lines) else float("inf")
        end = min(max(end, start + min_cue), nxt - gap)
        if end - start < 0.2:
            continue
        if cues and start < cues[-1].end + gap:
            start = min(cues[-1].end + gap, end - 0.2)
        cues.append(Cue(start=max(0.0, start), end=end, text=text))
    return cues


def _hms(t: float, sep: str) -> str:
    t = max(0.0, t)
    hours, rest = divmod(t, 3600)
    mins, secs = divmod(rest, 60)
    whole = int(secs)
    frac = secs - whole
    if sep == ",":  # SRT: milliseconds
        return f"{int(hours):02d}:{int(mins):02d}:{whole:02d},{round(frac * 1000):03d}"
    return f"{int(hours):02d}:{int(mins):02d}:{whole:02d}.{round(frac * 1000):03d}"


def to_srt(cues: list[CueLine]) -> str:
    out = []
    for n, (start, end, text) in enumerate(cues, start=1):
        out += [str(n), f"{_hms(start, ',')} --> {_hms(end, ',')}", text, ""]
    return "\n".join(out)


def to_vtt(cues: list[CueLine]) -> str:
    out = ["WEBVTT", ""]
    for start, end, text in cues:
        out += [f"{_hms(start, '.')} --> {_hms(end, '.')}", text, ""]
    return "\n".join(out)


def ass_color(hex_color: str) -> str:
    """#RRGGBB -> &H00BBGGRR, the ASS way."""
    r, g, b = hex_color[1:3], hex_color[3:5], hex_color[5:7]
    return f"&H00{b}{g}{r}".upper()


def ass_time(t: float) -> str:
    t = max(0.0, t)
    mins, secs = divmod(t, 60)
    hours, mins = divmod(mins, 60)
    return f"{int(hours)}:{int(mins):02d}:{int(secs):02d}.{round((secs - int(secs)) * 100):02d}"


def ass_escape(text: str) -> str:
    text = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return text.replace("\n", "\\N")


def to_ass(cues: list[CueLine], style: SubtitleStyle, width: int, height: int) -> str:
    """An ASS subtitle file whose style header matches `style`; the render size is the film's, so the font
    size is in film pixels."""
    header = (
        "[Script Info]\n"
        "; Written by kwarai-video\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{style.font},{style.size},{ass_color(style.color)},&H000000FF,"
        f"{ass_color(style.outline_color)},&H00000000,{-1 if style.bold else 0},0,0,0,100,100,0,0,1,"
        f"{style.outline},{style.shadow},{style.align},40,40,{style.margin_v},1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = [f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Default,,0,0,0,,{ass_escape(text)}" for a, b, text in cues]
    return header + "\n".join(lines) + "\n"


def cues_as_lines(cues: list[Cue]) -> list[CueLine]:
    return [(c.start, c.end, c.text) for c in cues if c.text.strip() and c.enabled]
