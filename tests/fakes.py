"""Stand-ins for the LLM and the local renderers, so code-driven shots can be tested without either."""

import asyncio
import io
import json
from pathlib import Path

from PIL import Image

from kwarai_video.codegen import CodeGenerator
from kwarai_video.edit.images import ImageError
from kwarai_video.edit.models import Segment, Transcript, Word
from kwarai_video.edit.transcribe import TranscribeError
from kwarai_video.models import Engine, RenderSettings
from kwarai_video.renderers import LOG_FILE, RenderError

GOOD_JS = """import * as THREE from 'three';
export default function createScene({ THREE, width, height }) {
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(50, width / height, 0.1, 100);
  camera.position.z = 3;
  const cube = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshNormalMaterial());
  scene.add(cube);
  return { scene, camera, update(t) { cube.rotation.y = t; } };
}"""

GOOD_PY = """import bpy, math
mesh = bpy.data.meshes.new("tri")
mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 0, 1)], [], [(0, 1, 2)])
obj = bpy.data.objects.new("tri", mesh)
bpy.context.scene.collection.objects.link(obj)
obj.rotation_euler[2] = 0; obj.keyframe_insert("rotation_euler", index=2, frame=KW["frame_start"])
obj.rotation_euler[2] = math.pi; obj.keyframe_insert("rotation_euler", index=2, frame=KW["frame_end"])
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
cam.location = (0.4, -4, 0.5); cam.rotation_euler = (math.radians(90), 0, 0)
bpy.context.scene.collection.objects.link(cam)
bpy.context.scene.camera = cam
"""


class FakeLLM:
    """Replies with queued texts and records every request.

    A reply may be a `Stream` to deliver its text in pieces while `complete` runs, like a real LLM does.
    """

    last_usage: dict | None = None

    def __init__(self, *replies, ready: bool = True):
        self.replies = list(replies)
        self.calls: list[tuple[str, list[dict]]] = []
        self.efforts: list[str | None] = []
        self._ready = ready

    @property
    def ready(self) -> bool:
        return self._ready

    async def complete(self, system: str, messages: list[dict], effort: str | None = None,
                       on_text=None, on_restart=None) -> str:
        self.calls.append((system, messages))
        self.efforts.append(effort)
        if not self.replies:
            raise AssertionError("FakeLLM ran out of replies")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, Stream):
            for piece in reply.pieces:
                await asyncio.sleep(reply.pause)
                if on_text is not None:
                    on_text(piece)
            reply.sent.set()
            reply = "".join(reply.pieces)
        self.last_usage = {"input_tokens": 100, "output_tokens": 50}
        return reply

    async def aclose(self) -> None:
        pass


class Stream:
    """A reply that arrives in pieces; `sent` is set once every piece was streamed."""

    def __init__(self, *pieces: str, pause: float = 0.01):
        self.pieces, self.pause, self.sent = pieces, pause, asyncio.Event()


def fenced(code: str, lang: str = "javascript", note: str = "Here is the scene.") -> str:
    return f"{note}\n\n```{lang}\n{code}\n```\n"


def make_codegen(*replies: str | Exception | Stream, ready: bool = True) -> tuple[CodeGenerator, FakeLLM]:
    llm = FakeLLM(*replies, ready=ready)
    return CodeGenerator(llm), llm


class FakeTranscriber:
    """A speech-to-text engine that answers with a canned transcript; `available=False` reports why not."""

    engine = "fake"

    def __init__(self, transcript: Transcript | None = None, available: bool = True, reason: str = "",
                 slow: float = 0.0):
        self.transcript = transcript or fake_transcript()
        self.available, self.reason, self.slow = available, reason, slow
        self.calls: list[dict] = []

    def status(self) -> tuple[bool, str]:
        return (True, "fake speech to text") if self.available else (False, self.reason or "fake engine offline")

    async def transcribe(self, wav: Path, duration: float, language: str | None = None,
                         initial_prompt: str | None = None, on_progress=None, cancel=None) -> Transcript:
        self.calls.append({"wav": wav, "language": language, "initial_prompt": initial_prompt})
        if not self.available:
            raise TranscribeError(self.reason)
        if self.slow and on_progress is not None:
            for step in (0.25, 0.5, 0.75):
                await asyncio.sleep(self.slow)
                if cancel is not None and cancel.is_set():
                    raise TranscribeError("cancelled")
                on_progress(step)
        return self.transcript.model_copy(update={"duration": duration})


def fake_transcript() -> Transcript:
    """Two sentences with word timestamps over a 10 s film, with pauses around them (see make_film)."""
    def segment(start: float, end: float, text: str) -> Segment:
        words = text.split()
        step = (end - start) / len(words)
        return Segment(start=start, end=end, text=text,
                       words=[Word(text=w, start=start + i * step, end=start + (i + 1) * step)
                              for i, w in enumerate(words)])

    return Transcript(engine="fake", model="fake-1", language="en", duration=10.0, segments=[
        segment(1.0, 3.6, "A lighthouse stands on the cliff."), segment(6.0, 8.0, "Waves crash below."),
    ])


class FakeImageMaker:
    """Generates a solid-colour PNG from the prompt; `available=False` reports why not."""

    provider = "fake"

    def __init__(self, available: bool = True, reason: str = ""):
        self.available, self.reason = available, reason
        self.prompts: list[tuple[str, str]] = []

    def status(self) -> tuple[bool, str]:
        return (True, "fake image maker") if self.available else (False, self.reason or "fake image maker offline")

    async def generate(self, prompt: str, aspect: str) -> tuple[bytes, str]:
        self.prompts.append((prompt, aspect))
        if not self.available:
            raise ImageError(self.reason)
        buf = io.BytesIO()
        Image.new("RGB", (64, 36), (200, 30, 30)).save(buf, "PNG")
        return buf.getvalue(), ".png"


class FakeRenderer:
    """Writes solid-colour PNG frames into a folder (the non-streaming kind of frame source); fails while the code
    contains the marker 'BROKEN'."""

    engine: Engine

    def __init__(self, engine: Engine = Engine.THREEJS, available: bool = True):
        self.engine = engine
        self.available = available
        self.rendered: list[str] = []
        self.assets: list[dict[str, Path]] = []
        self.backgrounds: list[Path | None] = []

    def status(self) -> tuple[bool, str]:
        return (self.available, "fake renderer" if self.available else "fake renderer offline")

    def render_frames(self, code: str, settings: RenderSettings, run_dir: Path,
                      assets: dict[str, Path] | None = None, **kw) -> Path:
        if self.engine == Engine.BLENDER:
            self.backgrounds.append(kw.pop("background", None))
        assert not kw, f"unexpected render_frames arguments {kw}"
        self.rendered.append(code)
        self.assets.append(dict(assets or {}))
        (run_dir / LOG_FILE).write_text("fake render\n", encoding="utf-8")
        if "BROKEN" in code:
            raise RenderError("scene failed", "TypeError: BROKEN is not defined\n    at scene.js:3")
        frames = run_dir / "frames"
        frames.mkdir(parents=True, exist_ok=True)
        size = (64, 36)
        for i in range(min(settings.frame_count, 6)):
            Image.new("RGB", size, (40 * i, 80, 160)).save(frames / f"frame_{i + 1:04d}.png")
        return frames


def make_glb(path: Path, scale: float = 1.0, translation=(0.0, 0.0, 0.0)) -> Path:
    """Write a minimal valid GLB: one triangle mesh in a node with the given scale/translation."""
    import json
    import struct

    verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 2.0, 0.0)]
    bin_ = b"".join(struct.pack("<3f", *v) for v in verts)
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "scale": [scale] * 3, "translation": list(translation)}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                       "min": [0, 0, 0], "max": [1, 2, 0]}],
        "bufferViews": [{"buffer": 0, "byteLength": len(bin_)}],
        "buffers": [{"byteLength": len(bin_)}],
        "animations": [],
    }
    js = json.dumps(gltf).encode()
    js += b" " * (-len(js) % 4)
    bin_ += b"\0" * (-len(bin_) % 4)
    body = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(bin_), 0x004E4942) + bin_
    path.write_bytes(struct.pack("<III", 0x46546C67, 2, 12 + len(body)) + body)
    return path


def make_wav(path: Path, seconds: float = 1.0, rate: int = 8000) -> Path:
    import math
    import struct
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 10))) for i in range(int(seconds * rate))))
    return path


ROBOT_ITEM = {"kind": "object", "name": "Robot", "objects": 12, "meshes": 10, "materials": 3,
              "bounds": {"size": [1.0, 0.8, 2.0], "center": [0.0, 0.0, 1.0]}, "animated": True}


class FakeBlenderRenderer(FakeRenderer):
    """Fake Blender renderer that also supports listing and exporting objects."""

    def __init__(self, items=(ROBOT_ITEM,)):
        super().__init__(Engine.BLENDER)
        self.items = list(items)
        self.exports: list[dict] = []

    def render_frames(self, code, settings, run_dir, assets=None, **kw) -> Path:
        frames = super().render_frames(code, settings, run_dir, assets, **kw)
        (run_dir / "objects.json").write_text(json.dumps(self.items))
        return frames

    async def scan_objects(self, code, settings, run_dir, assets=None):
        import json

        (run_dir / "objects.json").write_text(json.dumps(self.items))
        return self.items

    async def preview_frame(self, code, settings, run_dir, assets=None, frame=1, scale=50):
        path = run_dir / "preview.png"
        Image.new("RGB", (32, 18), (10, 200, 10)).save(path)
        return path

    async def export_asset(self, code, settings, assets, kind, name, asset_name, formats, keep_animation, out_dir,
                           recenter=True):
        self.exports.append({"kind": kind, "name": name, "asset_name": asset_name, "formats": set(formats),
                             "keep_animation": keep_animation, "recenter": recenter})
        outputs = {}
        for fmt in formats:
            path = out_dir / f"{asset_name}.{fmt}"
            if fmt == "glb":
                make_glb(path)
            else:
                path.write_bytes(b"BLENDER-v500 fake")
            outputs[fmt] = path
        return outputs, dict(ROBOT_ITEM, name=name, animated=keep_animation)
