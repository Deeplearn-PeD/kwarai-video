"""Integration tests with the real renderers; skipped when Blender or Playwright's Chromium are missing."""

import shutil

import pytest

from kwarai_video.models import BlenderEngine, RenderSettings
from kwarai_video.renderers import RenderError, finalize
from kwarai_video.renderers.blender import BlenderRenderer
from kwarai_video.renderers.threejs import ThreeJSRenderer, harness_html, playwright_status

from .conftest import needs_ffmpeg
from .fakes import GOOD_JS, GOOD_PY

needs_blender = pytest.mark.skipif(shutil.which("blender") is None, reason="blender not installed")
needs_chromium = pytest.mark.skipif(not playwright_status()[0], reason=playwright_status()[1])
TINY = RenderSettings(resolution="480p", ratio="1:1", duration=0.5, fps=6, blender_engine=BlenderEngine.WORKBENCH,
                      samples=1)


def test_harness_html_embeds_config_safely():
    html = harness_html(TINY, "/scene.js?</script>", "live", "0.170.0", "https://cdn.example/npm")
    assert "https://cdn.example/npm/three@0.170.0/build/three.module.js" in html
    assert '"width": 480' in html and "<\\/script>" in html and "?</script>" not in html


@needs_ffmpeg
@needs_blender
async def test_blender_renders_video(tmp_path):
    frames = await BlenderRenderer().render_frames(GOOD_PY, TINY, tmp_path)
    assert len(list(frames.glob("frame_*.png"))) == 3
    out = await finalize(frames, TINY, tmp_path)
    assert (tmp_path / out.video_file).stat().st_size > 0 and (tmp_path / out.last_frame_file).exists()


@needs_blender
async def test_blender_error_reports_traceback(tmp_path):
    with pytest.raises(RenderError) as info:
        await BlenderRenderer().render_frames("import bpy\nbpy.data.objects['missing']", TINY, tmp_path)
    assert "KeyError" in info.value.log and "missing" in info.value.log


@needs_ffmpeg
@needs_chromium
async def test_threejs_renders_video(tmp_path):
    frames = await ThreeJSRenderer().render_frames(GOOD_JS, TINY, tmp_path)
    assert len(list(frames.glob("frame_*.png"))) == 3
    await finalize(frames, TINY, tmp_path)
    assert (tmp_path / "video.mp4").stat().st_size > 0


@needs_chromium
async def test_threejs_error_reports_exception(tmp_path):
    with pytest.raises(RenderError) as info:
        await ThreeJSRenderer().render_frames("export default () => { throw new Error('kaboom') }", TINY, tmp_path)
    assert "kaboom" in info.value.log


ASSET_JS = """import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
export default async function createScene({ width, height, assets }) {
  const scene = new THREE.Scene();
  scene.background = await new THREE.TextureLoader().loadAsync(assets.wood);
  const gltf = await new GLTFLoader().loadAsync(assets.robot);
  gltf.scene.traverse((o) => { if (o.isMesh) o.material = new THREE.MeshBasicMaterial({ color: 0x00ff00, side: THREE.DoubleSide }); });
  scene.add(gltf.scene);
  const camera = new THREE.PerspectiveCamera(50, width / height, 0.1, 100);
  camera.position.set(0.4, 0.8, 3); camera.lookAt(0.4, 0.8, 0);
  return { scene, camera, update() {} };
}"""

ASSET_PY = """import bpy, math
bpy.ops.import_scene.gltf(filepath=KW["assets"]["robot"])
imported = list(bpy.context.selected_objects)
img = bpy.data.images.load(KW["assets"]["wood"])
print("IMPORTED", len(imported), "IMAGE", img.size[0])
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
cam.location = (0.4, -4, 0.8); cam.rotation_euler = (math.radians(90), 0, 0)
bpy.context.scene.collection.objects.link(cam)
bpy.context.scene.camera = cam
"""


def _assets(tmp_path):
    from PIL import Image

    from .fakes import make_glb

    adir = tmp_path / "assets"
    adir.mkdir()
    Image.new("RGB", (64, 64), (255, 0, 0)).save(adir / "wood.png")
    return {"robot": make_glb(adir / "robot.glb"), "wood": adir / "wood.png"}


@needs_ffmpeg
@needs_chromium
async def test_threejs_loads_gltf_and_texture_assets(tmp_path):
    from PIL import Image

    run = tmp_path / "run"
    run.mkdir()
    frames = await ThreeJSRenderer().render_frames(ASSET_JS, TINY, run, _assets(tmp_path))
    with Image.open(sorted(frames.glob("*.png"))[0]) as im:
        colors = im.convert("RGB").getcolors(1 << 20)
    green = sum(n for n, (r, g, b) in colors if g > 200 and r < 60)
    red = sum(n for n, (r, g, b) in colors if r > 200 and g < 60)
    assert green > 100 and red > 100, (green, red)


@needs_blender
async def test_blender_imports_gltf_and_loads_texture(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    await BlenderRenderer().render_frames(ASSET_PY, TINY, run, _assets(tmp_path))
    assert "IMPORTED 1 IMAGE 64" in (run / "render.log").read_text()


ORGANISED_PY = """import bpy, math
robot = bpy.data.collections.new("Robot")
bpy.context.scene.collection.children.link(robot)
root = bpy.data.objects.new("RobotRoot", None)
robot.objects.link(root)
bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, 0))
body = bpy.context.active_object
for c in body.users_collection:
    c.objects.unlink(body)
robot.objects.link(body)
body.parent = root
mat = bpy.data.materials.new("Glow"); mat.use_nodes = True
body.data.materials.append(mat)
root.location = (3, 4, 2); root.keyframe_insert("location", frame=1)
root.location = (0, 0, 2); root.keyframe_insert("location", frame=KW["frame_end"])
bpy.ops.mesh.primitive_plane_add(size=4)  # a root object outside any collection
bpy.context.active_object.name = "Floor"
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
cam.location = (0, -10, 2); cam.rotation_euler = (math.radians(85), 0, 0)
bpy.context.scene.collection.objects.link(cam); bpy.context.scene.camera = cam
"""


@needs_blender
async def test_blender_lists_exports_and_reuses_objects(tmp_path):
    import json

    from kwarai_video.assets import inspect
    from kwarai_video.models import AssetRole

    run = tmp_path / "run"
    run.mkdir()
    await BlenderRenderer().render_frames(ORGANISED_PY, TINY, run)
    items = {i["name"]: i for i in json.loads((run / "objects.json").read_text())}
    assert items["Robot"]["kind"] == "collection" and items["Robot"]["meshes"] == 1 and items["Robot"]["animated"]
    assert items["Floor"]["kind"] == "object" and "cam" not in items

    out = tmp_path / "out"
    outputs, summary = await BlenderRenderer().export_asset(
        ORGANISED_PY, TINY, None, "collection", "Robot", "robot", {"blend", "glb"}, False, out)
    assert summary["bounds"]["center"][:2] == [0.0, 0.0] and summary["bounds"]["center"][2] == 0.5  # recentred
    assert not summary["animated"]
    assert "1 mesh(es)" in inspect(outputs["glb"], AssetRole.MODEL)

    reuse = tmp_path / "reuse"
    reuse.mkdir()
    code = """import bpy, math
with bpy.data.libraries.load(KW["assets"]["robot"], link=False) as (src, dst):
    dst.collections = list(src.collections)
for c in dst.collections:
    bpy.context.scene.collection.children.link(c)
    print("APPENDED", c.name, sorted(o.name for o in c.all_objects))
cam = bpy.data.objects.new("cam", bpy.data.cameras.new("cam"))
cam.location = (0, -6, 1); cam.rotation_euler = (math.radians(85), 0, 0)
bpy.context.scene.collection.objects.link(cam); bpy.context.scene.camera = cam
"""
    await BlenderRenderer().render_frames(code, TINY, reuse, {"robot": outputs["blend"]})
    assert "APPENDED Robot ['Cube', 'RobotRoot']" in (reuse / "render.log").read_text()

    scanned = await BlenderRenderer().scan_objects(ORGANISED_PY, TINY, tmp_path / "run")
    assert {i["name"] for i in scanned} == set(items)


@needs_ffmpeg
@needs_blender
async def test_blender_composites_over_background_video(tmp_path):
    """A small cube in the centre, rendered over a solid red 4:3 clip with a different fps and a shorter length."""
    from PIL import Image

    from .conftest import make_video

    plate = make_video(tmp_path / "plate.mp4", seconds=0.3, size="320x240", fps=30, color="red")
    code = ("import bpy\n"
            "bpy.ops.mesh.primitive_cube_add(size=0.6)\n"
            "cam = bpy.data.objects.new('Cam', bpy.data.cameras.new('Cam'))\n"
            "bpy.context.scene.collection.objects.link(cam)\n"
            "cam.location = (0, -5, 0); cam.rotation_euler = (1.5708, 0, 0)\n"
            "bpy.context.scene.camera = cam\n"
            "bpy.context.scene.render.film_transparent = False  # the harness overrides this\n")
    run = tmp_path / "run"
    run.mkdir()
    frames = await BlenderRenderer().render_frames(code, TINY, run, background=plate)
    pngs = sorted(frames.glob("frame_*.png"))
    assert len(pngs) == TINY.frame_count  # the 0.3 s clip is held to cover the 0.5 s shot
    assert not (run / "background.mp4").exists()
    for png in (pngs[0], pngs[-1]):
        with Image.open(png) as im:
            im = im.convert("RGB")
            assert im.size == TINY.size
            r, g, b = im.getpixel((5, 5))  # corner: the footage, colours unchanged
            assert r > 200 and g < 40 and b < 40, (r, g, b)
            centre = im.getpixel((im.width // 2, im.height // 2))  # the cube
            assert not (centre[0] > 200 and centre[1] < 40), centre
