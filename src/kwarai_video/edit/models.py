"""The edit decision list (EDL) of a film, and what the analysis steps produce.

`EditDoc` is saved as `edit/edit.yaml` next to the film and, like project.yaml, is meant to be edited by hand,
so keys this version does not know are kept. Every time in it is a position in the *original* film
(`exports/final.mp4`): the render maps them to the edited film, so cutting a pause never forces the user to
shift subtitles or images by hand.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ..models import KEEP_EXTRA, new_id, utcnow

InsertMode = Literal["insert", "pip"]  # a full-frame insert (B-roll) or a picture-in-picture overlay
PipPosition = Literal["br", "bl", "tr", "tl"]
InsertStatus = Literal["suggested", "accepted", "dismissed"]
SilenceSource = Literal["voice", "ffmpeg", "both"]
SubtitleMode = Literal["burn", "soft", "sidecar"]
Quality = Literal["preview", "final"]

MODE_LABELS = {"insert": "Full-frame insert", "pip": "Picture in picture"}
PIP_LABELS = {"br": "bottom right", "bl": "bottom left", "tr": "top right", "tl": "top left"}
SOURCE_LABELS = {
    "voice": "Gaps in the transcript (no voice, even with music)",
    "ffmpeg": "ffmpeg silencedetect (no sound at all)",
    "both": "Both: no sound and no voice",
}
SUBTITLE_MODE_LABELS = {"burn": "Burned into the picture", "soft": "Toggleable track in the file",
                        "sidecar": "Sidecar files only (.srt / .vtt)"}

HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


class SubtitleStyle(BaseModel):
    """How burned-in subtitles look. Sizes and margins are in film pixels; alignment is the ASS numpad
    convention (2 = bottom centre, 8 = top centre, 7 = top left...)."""

    model_config = KEEP_EXTRA

    font: str = "sans-serif"  # any family fontconfig knows (libass resolves it)
    size: int = 44
    color: str = "#FFFFFF"
    outline_color: str = "#000000"
    outline: int = 3
    shadow: int = 0
    bold: bool = False
    margin_v: int = 40
    align: int = 2

    @model_validator(mode="after")
    def _check(self) -> SubtitleStyle:
        if not self.font.strip():
            raise ValueError("the subtitle font cannot be empty")
        if not 8 <= self.size <= 400:
            raise ValueError("the subtitle size must be between 8 and 400")
        for name in ("color", "outline_color"):
            if not HEX_COLOR.fullmatch(getattr(self, name)):
                raise ValueError(f"{name.replace('_', ' ')} must be like #RRGGBB")
        if not 0 <= self.outline <= 12 or not 0 <= self.shadow <= 12:
            raise ValueError("outline and shadow must be between 0 and 12")
        if not 0 <= self.margin_v <= 1000:
            raise ValueError("the subtitle margin must be between 0 and 1000")
        if self.align not in (1, 2, 3, 7, 8, 9):
            raise ValueError("alignment must be 1, 2, 3 (bottom) or 7, 8, 9 (top)")
        return self


class EditSettings(BaseModel):
    """Settings of the editing stage, saved with the EDL so every project can differ."""

    model_config = KEEP_EXTRA

    # ----- silence suppression
    silence_source: SilenceSource = "voice"
    silence_db: float = -35.0  # silencedetect: what counts as silence
    min_silence: float = 0.5  # the shortest cut worth making (after the padding is taken off)
    padding: float = 0.25  # kept before and after every speech region, so words are never clipped
    # ----- subtitles
    subtitles: bool = True
    subtitle_mode: SubtitleMode = "burn"
    max_chars: int = 42
    max_lines: int = 2
    max_cue: float = 6.0
    min_cue: float = 1.0
    cue_gap: float = 0.08
    style: SubtitleStyle = Field(default_factory=SubtitleStyle)
    # ----- inserted images
    image_duration: float = 4.0  # default length of an inserted image
    image_fade: float = 0.3
    ken_burns: bool = True  # a slow zoom on full-frame inserts, so a still does not look frozen
    pip_scale: float = 0.32  # width of a picture-in-picture, as a fraction of the film's width
    pip_margin: int = 32
    # ----- audio
    loudnorm: bool = True  # EBU R128 loudness (streaming level), applied to the whole film
    highpass: float = 0.0  # cut rumble below this frequency; 0 = off

    @model_validator(mode="after")
    def _check(self) -> EditSettings:
        if not -90 <= self.silence_db <= 0:
            raise ValueError("the silence threshold must be between -90 and 0 dB")
        if not 0.1 <= self.min_silence <= 30:
            raise ValueError("the minimum silence must be between 0.1 and 30 s")
        if not 0 <= self.padding <= 5:
            raise ValueError("the padding must be between 0 and 5 s")
        if not 8 <= self.max_chars <= 200:
            raise ValueError("max characters per line must be between 8 and 200")
        if not 1 <= self.max_lines <= 5:
            raise ValueError("max lines must be between 1 and 5")
        if not 0.2 <= self.max_cue <= 60:
            raise ValueError("the maximum cue length must be between 0.2 and 60 s")
        if not 0 <= self.min_cue <= 10 or not 0 <= self.cue_gap <= 5:
            raise ValueError("the minimum cue length and the gap must be between 0 and 10 s")
        if not 0.5 <= self.image_duration <= 120:
            raise ValueError("the image duration must be between 0.5 and 120 s")
        if not 0 <= self.image_fade <= 10:
            raise ValueError("the image fade must be between 0 and 10 s")
        if not 0.05 <= self.pip_scale <= 1:
            raise ValueError("the picture-in-picture size must be between 0.05 and 1 of the width")
        if not 0 <= self.pip_margin <= 2000:
            raise ValueError("the picture-in-picture margin must be between 0 and 2000 px")
        if not 0 <= self.highpass <= 2000:
            raise ValueError("the high-pass frequency must be between 0 and 2000 Hz (0 = off)")
        return self


class Cut(BaseModel):
    """A range of the original film to leave out of the edited film."""

    model_config = KEEP_EXTRA

    id: str = Field(default_factory=new_id)
    start: float
    end: float
    enabled: bool = True
    manual: bool = False  # added by hand: re-detecting silence keeps it

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


class Cue(BaseModel):
    """A subtitle. `text` may be empty: a cue with no text still marks speech, so silence is never cut
    through it."""

    model_config = KEEP_EXTRA

    id: str = Field(default_factory=new_id)
    start: float
    end: float
    text: str = ""
    enabled: bool = True
    manual: bool = False  # typed by hand: rebuilding the cues from the transcript keeps it


class Insertion(BaseModel):
    """An image shown at a point of the film, to illustrate what is said."""

    model_config = KEEP_EXTRA

    id: str = Field(default_factory=new_id)
    at: float
    duration: float = 4.0
    mode: InsertMode = "insert"
    position: PipPosition = "br"  # picture in picture only
    asset: str | None = None  # file in the project's assets/
    prompt: str = ""  # what to show; used to generate the image
    reason: str = ""  # why here, in the LLM's words
    status: InsertStatus = "accepted"
    fade: bool = True

    @property
    def end(self) -> float:
        return self.at + self.duration


class RenderRecord(BaseModel):
    """The last render of the EDL: what it produced and from which state of the edit."""

    model_config = KEEP_EXTRA

    output: str  # file in exports/
    quality: Quality
    rendered_at: datetime = Field(default_factory=utcnow)
    settings_version: str  # hash of the EDL sections that affect the picture
    source_version: str  # stamp of the film it was rendered from
    duration: float | None = None
    cuts: int = 0
    cues: int = 0
    insertions: int = 0
    log_file: str = "render/render.log"


class Word(BaseModel):
    model_config = KEEP_EXTRA

    text: str
    start: float
    end: float
    probability: float = 1.0


class Segment(BaseModel):
    model_config = KEEP_EXTRA

    start: float
    end: float
    text: str = ""
    words: list[Word] = Field(default_factory=list)


class Transcript(BaseModel):
    """What the speech-to-text step heard, as `edit/transcript.json`. Kept verbatim so the cues can be rebuilt
    with other settings without hearing the film again."""

    model_config = KEEP_EXTRA

    engine: str = ""
    model: str = ""
    device: str = ""  # what ran the model (cpu, cuda)
    language: str = ""
    language_probability: float = 1.0
    duration: float = 0.0
    segments: list[Segment] = Field(default_factory=list)
    elapsed: float = 0.0  # seconds the transcription took
    created_at: datetime = Field(default_factory=utcnow)

    @property
    def text(self) -> str:
        return "\n".join(s.text.strip() for s in self.segments if s.text.strip())

    @property
    def word_count(self) -> int:
        return sum(len(s.words) for s in self.segments)


class Silence(BaseModel):
    model_config = KEEP_EXTRA

    start: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


class SilenceReport(BaseModel):
    """What ffmpeg's silencedetect found, as `edit/silence.json`."""

    model_config = KEEP_EXTRA

    threshold_db: float
    min_duration: float
    duration: float  # of the film
    silences: list[Silence] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)


class EditDoc(BaseModel):
    """The EDL (`edit/edit.yaml`): everything the editing stage decided about the film."""

    model_config = KEEP_EXTRA

    source: str = "exports/final.mp4"  # the film this edit is about (the stitched takes)
    source_version: str = ""  # stamp of the film when it was last analysed; the UI warns when it changed since
    language: str | None = None  # transcription language asked for (None: detect automatically)
    settings: EditSettings = Field(default_factory=EditSettings)
    cuts: list[Cut] = Field(default_factory=list)
    cues: list[Cue] = Field(default_factory=list)
    insertions: list[Insertion] = Field(default_factory=list)
    render: RenderRecord | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    def enabled_cuts(self) -> list[Cut]:
        return [c for c in self.cuts if c.enabled]

    def accepted(self) -> list[Insertion]:
        return [i for i in self.insertions if i.status == "accepted"]
