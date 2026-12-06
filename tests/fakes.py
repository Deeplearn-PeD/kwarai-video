"""Stand-ins for the LLM and the local renderers, so code-driven shots can be tested without either."""

from pathlib import Path

from PIL import Image

from kwarai_video.codegen import CodeGenerator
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
    """Replies with queued texts and records every request."""

    def __init__(self, *replies: str, ready: bool = True):
        self.replies = list(replies)
        self.calls: list[tuple[str, list[dict]]] = []
        self._ready = ready

    @property
    def ready(self) -> bool:
        return self._ready

    async def complete(self, system: str, messages: list[dict]) -> str:
        self.calls.append((system, messages))
        if not self.replies:
            raise AssertionError("FakeLLM ran out of replies")
        return self.replies.pop(0)

    async def aclose(self) -> None:
        pass


def fenced(code: str, lang: str = "javascript", note: str = "Here is the scene.") -> str:
    return f"{note}\n\n```{lang}\n{code}\n```\n"


def make_codegen(*replies: str, ready: bool = True) -> tuple[CodeGenerator, FakeLLM]:
    llm = FakeLLM(*replies, ready=ready)
    return CodeGenerator(llm), llm


class FakeRenderer:
    """Writes solid-colour PNG frames; fails while the code contains the marker 'BROKEN'."""

    def __init__(self, engine: Engine = Engine.THREEJS, available: bool = True):
        self.engine = engine
        self.available = available
        self.rendered: list[str] = []

    def status(self) -> tuple[bool, str]:
        return (self.available, "fake renderer" if self.available else "fake renderer offline")

    async def render_frames(self, code: str, settings: RenderSettings, run_dir: Path) -> Path:
        self.rendered.append(code)
        (run_dir / LOG_FILE).write_text("fake render\n", encoding="utf-8")
        if "BROKEN" in code:
            raise RenderError("scene failed", "TypeError: BROKEN is not defined\n    at scene.js:3")
        frames = run_dir / "frames"
        frames.mkdir(parents=True, exist_ok=True)
        size = (64, 36)
        for i in range(min(settings.frame_count, 6)):
            Image.new("RGB", size, (40 * i, 80, 160)).save(frames / f"frame_{i + 1:04d}.png")
        return frames
