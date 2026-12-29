"""The editing stage: a non-destructive edit decision list (EDL) rendered into an edited film with ffmpeg.

`models` holds the EDL and what the analysis steps produce; `transcribe` (speech to text), `silence`,
`subtitles`, `suggest` and `images` fill it; `render` compiles it into one ffmpeg pass; `jobs` runs these
steps in the background. All of it runs locally (ffmpeg and an on-device Whisper).
"""

from .models import (
    MODE_LABELS,
    PIP_LABELS,
    SOURCE_LABELS,
    SUBTITLE_MODE_LABELS,
    Cue,
    Cut,
    EditDoc,
    EditSettings,
    Insertion,
    RenderRecord,
    Segment,
    Silence,
    SilenceReport,
    SubtitleStyle,
    Transcript,
    Word,
)

__all__ = [
    "MODE_LABELS", "PIP_LABELS", "SOURCE_LABELS", "SUBTITLE_MODE_LABELS", "Cue", "Cut", "EditDoc", "EditSettings",
    "Insertion", "RenderRecord", "Segment", "Silence", "SilenceReport", "SubtitleStyle", "Transcript", "Word",
]
