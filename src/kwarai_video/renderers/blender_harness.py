"""Runs inside Blender: `blender -b --factory-startup -P blender_harness.py -- job.json`.

Starts from an empty scene, executes the generated scene script, enforces the output settings and renders the
animation to PNG frames. Any exception makes Blender exit non-zero (`--python-exit-code 1`).
"""

import json
import random
import sys
import traceback

import bpy

job = json.load(open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8"))
kw = job["kw"]

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

ENGINE_IDS = {
    "eevee": ["BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"],  # Blender 5.x / 4.2-4.4
    "cycles": ["CYCLES"],
    "workbench": ["BLENDER_WORKBENCH"],
}


def apply_output_settings():
    r = scene.render
    r.resolution_x, r.resolution_y, r.resolution_percentage = kw["width"], kw["height"], 100
    r.fps, r.fps_base = kw["fps"], 1.0
    scene.frame_start, scene.frame_end = kw["frame_start"], kw["frame_end"]
    r.image_settings.file_format = "PNG"
    r.image_settings.color_mode = "RGB"
    r.use_file_extension = True
    r.filepath = job["frames_dir"].rstrip("/") + "/frame_"
    for engine_id in ENGINE_IDS[kw["engine"]]:
        try:
            r.engine = engine_id
            break
        except TypeError:
            continue
    if kw["engine"] == "cycles":
        scene.cycles.samples = kw["samples"]
        scene.cycles.device = "CPU" if not job.get("gpu") else "GPU"
    elif kw["engine"] == "eevee":
        try:
            scene.eevee.taa_render_samples = kw["samples"]
        except AttributeError:
            pass


apply_output_settings()
random.seed(kw["seed"])

with open(job["script"], encoding="utf-8") as fh:
    source = fh.read()
try:
    exec(compile(source, "scene.py", "exec"), {"__name__": "__main__", "bpy": bpy, "KW": dict(kw, assets=dict(kw["assets"]))})
except Exception:
    print("KWARAI: the scene script raised an exception:", file=sys.stderr)
    traceback.print_exc()
    sys.exit(1)

scene = bpy.context.scene  # the script may have switched scenes
apply_output_settings()  # the harness owns output settings, whatever the script did

if scene.camera is None:
    cameras = [o for o in scene.objects if o.type == "CAMERA"]
    if not cameras:
        print("KWARAI: the scene has no camera; create one and assign it to bpy.context.scene.camera",
              file=sys.stderr)
        sys.exit(1)
    scene.camera = cameras[0]

print(f"KWARAI: rendering {scene.frame_end - scene.frame_start + 1} frames "
      f"at {kw['width']}x{kw['height']} with {scene.render.engine}", flush=True)
bpy.ops.render.render(animation=True)
print("KWARAI: done", flush=True)
