"""Where an image would help the narrative: the LLM's suggestions, validated before they reach the EDL.

The LLM gets the film's context (name, description, script, style), the transcript with times, and the
project's image files (as thumbnails when it can see). It answers with a JSON array of suggestions. Nothing
is trusted: times are clamped to the film and snapped to the start of a sentence, an image it names must
exist, and overlapping inserts are dropped.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast

from ..codegen import LLM, CodegenError, image_block
from ..models import Project
from .models import Cue, Insertion, InsertMode

MAX_SUGGESTIONS = 8
MAX_DURATION = 12.0
MAX_THUMBNAILS = 12

SYSTEM = """You are a film editor suggesting where to add images to a narrated video, to illustrate what is \
said at that moment. Choose moments where a picture would genuinely help the viewer: a place, a person, an \
object, a concept or a number the narrator mentions. Not every sentence needs one: a talking head with no \
visual anchor is where an image earns its place.

Rules:
- Suggest at most 8 images, spread over the film; never two at the same moment.
- `at` is the start time (seconds) of the sentence the image illustrates, taken from the transcript.
- `duration` is how long to show it (1 to 12 seconds; by default 4).
- `mode` is "insert" (the image fills the frame while the voice continues) or "pip" (a small picture in a \
corner, when seeing the speaker still matters).
- `reason` says, in one short sentence, why an image belongs there.
- `prompt` describes the image to generate, in the project's visual style, as a self-contained image prompt.
- If one of the project's existing images fits, set `asset` to its file name; otherwise null.
- Extra instructions from the user override the rules above.

Reply with ONLY a JSON array, no prose before or after:
[{"at": 12.5, "duration": 4, "mode": "insert", "reason": "...", "prompt": "...", "asset": null}]"""


class SuggestError(RuntimeError):
    pass


def brief(project: Project, cues: list[Cue], duration: float, images: list[tuple[str, int, int]], vision: bool,
         instructions: str) -> str:
    parts = [f"Project: {project.name}"]
    if project.description:
        parts.append(f"Description: {project.description.strip()}")
    if project.style:
        parts.append(f"Visual style: {project.style.strip()}")
    if project.script.strip():
        parts.append(f"Script (the narrative, for context):\n{project.script.strip()[:4000]}")
    lines = [f"[{c.start:6.2f} - {c.end:6.2f}] {c.text}" for c in cues]
    parts.append(f"Transcript with times ({duration:.1f} s film):\n" + "\n".join(lines))
    if images:
        how = "attached as thumbnails in this order" if vision else "you cannot see them; judge by the names"
        parts.append(f"Existing project images ({how}): " + ", ".join(
            f"`{name}` ({w}x{h})" for name, w, h in images[:MAX_THUMBNAILS]))
    else:
        parts.append("The project has no image files; every suggestion needs a `prompt`.")
    if instructions.strip():
        parts.append(f"Extra instructions from the user:\n{instructions.strip()}")
    return "\n\n".join(parts)


def content(text: str, images: list[tuple[str, int, int]], assets_dir: Path, vision: bool) -> str | list[dict]:
    """The user message: the brief, with the project images as thumbnails in front when the LLM can see."""
    if not (vision and images):
        return text
    blocks: list[dict] = []
    for name, _, _ in images[:MAX_THUMBNAILS]:
        block = image_block(assets_dir / name)
        if block:
            blocks += [{"type": "text", "text": f"Project image `{name}`:"}, block]
    return blocks + [{"type": "text", "text": text}] if blocks else text


def parse_suggestions(text: str, cues: list[Cue], duration: float, assets: set[str],
                      default_duration: float) -> list[Insertion]:
    """The suggestions in an LLM reply, validated. Raises SuggestError when there is no JSON array to read."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)  # reasoning some models put inline
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        raise SuggestError("the LLM reply contained no JSON list of suggestions")
    try:
        items = json.loads(text[start:end + 1])
    except ValueError as exc:
        raise SuggestError(f"the LLM reply was not valid JSON: {exc}") from exc
    if not isinstance(items, list):
        raise SuggestError("the LLM reply was not a JSON list")

    spoken = sorted((c for c in cues if c.text.strip()), key=lambda c: c.start)
    taken: list[tuple[float, float, InsertMode]] = []
    out: list[Insertion] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        at = _number(item.get("at"))
        if at is None or not 0 <= at < duration:
            continue
        at = snap_to_cue(at, spoken)  # the sentence being spoken, so the image lands on its first word
        duration_ = _number(item.get("duration")) or default_duration
        duration_ = min(MAX_DURATION, max(1.0, duration_))
        duration_ = min(duration_, duration - at)
        mode = cast(InsertMode, item.get("mode")) if item.get("mode") in ("insert", "pip") else "insert"
        if any(mode == m and at < b and a < at + duration_ for a, b, m in taken):
            continue  # overlaps an earlier suggestion of the same kind
        asset = item.get("asset")
        asset = asset if isinstance(asset, str) and asset in assets else None
        taken.append((at, at + duration_, mode))
        out.append(Insertion(at=at, duration=duration_, mode=mode,
                             prompt=str(item.get("prompt") or "").strip()[:1000],
                             reason=str(item.get("reason") or "").strip()[:300], asset=asset,
                             status="suggested"))
        if len(out) >= MAX_SUGGESTIONS:
            break
    return out


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def snap_to_cue(at: float, cues: list[Cue], tolerance: float = 2.0) -> float:
    """The start of the sentence being spoken at `at` (when one starts within `tolerance` before it)."""
    best = None
    for c in cues:
        if c.start <= at + 0.05 and at - c.start <= tolerance:
            best = c.start
    return best if best is not None else at


class Suggester:
    def __init__(self, llm: LLM, vision: bool = False):
        self.llm, self.vision = llm, vision

    @property
    def ready(self) -> bool:
        return self.llm.ready

    async def suggest(self, project: Project, cues: list[Cue], duration: float, images: list[tuple[str, int, int]],
                      assets_dir: Path, instructions: str = "", default_duration: float = 4.0,
                      on_text=None) -> tuple[list[Insertion], dict | None]:
        """Ask the LLM where images would help. Returns the validated suggestions and the tokens used."""
        if not self.llm.ready:
            raise SuggestError("the LLM is not configured; set LLM_API_KEY in .env")
        message = content(brief(project, cues, duration, images, self.vision, instructions), images, assets_dir,
                          self.vision)
        self.llm.last_usage = None
        try:
            reply = await self.llm.complete(SYSTEM, [{"role": "user", "content": message}], on_text=on_text)
        except CodegenError as exc:
            raise SuggestError(str(exc)) from exc
        names = {name for name, _, _ in images}
        return parse_suggestions(reply, cues, duration, names, default_duration), self.llm.last_usage
