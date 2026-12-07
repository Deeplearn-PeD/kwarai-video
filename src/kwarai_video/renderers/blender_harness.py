# bpy and mathutils only exist inside Blender, where this file runs:
# pyright: reportMissingImports=false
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
    namespace = {"__name__": "__main__", "bpy": bpy, "KW": dict(kw, assets=dict(kw["assets"]))}
    exec(compile(source, "scene.py", "exec"), namespace)
except Exception:  # noqa: BLE001 - anything the scene script raises is a render failure
    print("KWARAI: the scene script raised an exception:", file=sys.stderr)
    traceback.print_exc()
    sys.exit(1)

scene = bpy.context.scene  # the script may have switched scenes
apply_output_settings()  # the harness owns output settings, whatever the script did


# ----- saveable objects ---------------------------------------------------------------------------------------
NOT_ASSETS = {"CAMERA", "LIGHT", "LIGHT_PROBE", "SPEAKER"}


def descendants(obj):
    out = []
    for child in obj.children:
        out.append(child)
        out.extend(descendants(child))
    return out


def bounds(objects):
    from mathutils import Vector

    lo, hi = [float("inf")] * 3, [float("-inf")] * 3
    for o in objects:
        if o.type in NOT_ASSETS or not hasattr(o, "bound_box"):
            continue
        for corner in o.bound_box:
            p = o.matrix_world @ Vector(corner)
            for i in range(3):
                lo[i], hi[i] = min(lo[i], p[i]), max(hi[i], p[i])
    if lo[0] == float("inf"):
        return None
    return {"size": [round(h - l, 3) for l, h in zip(lo, hi)],
            "center": [round((h + l) / 2, 3) for l, h in zip(lo, hi)]}


def animated(objects):
    return any(o.animation_data and o.animation_data.action for o in objects)


def describe(kind, name, objects):
    meshes = [o for o in objects if o.type == "MESH"]
    return {"kind": kind, "name": name, "objects": len(objects), "meshes": len(meshes),
            "materials": len({s.material.name for o in objects
                              for s in getattr(o, "material_slots", []) if s.material}),
            "bounds": bounds(objects), "animated": animated(objects)}


def manifest():
    """Collections under the scene collection, and root objects (with their children) that are not in one."""
    items, in_collections = [], set()
    for coll in scene.collection.children_recursive:
        objs = [o for o in coll.all_objects if o.type not in NOT_ASSETS]
        if objs:
            items.append(describe("collection", coll.name, objs))
            in_collections.update(o.name for o in objs)
    for obj in scene.collection.objects:
        if obj.parent is None and obj.type not in NOT_ASSETS and obj.name not in in_collections:
            family = [obj] + [d for d in descendants(obj) if d.type not in NOT_ASSETS]
            items.append(describe("object", obj.name, family))
    return sorted(items, key=lambda i: (-i["objects"], i["name"]))


def target_objects(kind, name):
    if kind == "collection":
        coll = bpy.data.collections.get(name)
        if coll is None:
            raise SystemExit(f"KWARAI: collection {name!r} not found")
        return [o for o in coll.all_objects if o.type not in NOT_ASSETS]
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise SystemExit(f"KWARAI: object {name!r} not found")
    return [obj] + [d for d in descendants(obj) if d.type not in NOT_ASSETS]


def recenter(objects):
    """Move the objects so they are centred on the world origin, with their lowest point on the ground (z = 0)."""
    from mathutils import Vector

    b = bounds(objects)
    if b is None:
        return
    lowest = b["center"][2] - b["size"][2] / 2
    offset = Vector((b["center"][0], b["center"][1], lowest))
    family = {o.name for o in objects}
    for o in objects:
        if o.parent is None or o.parent.name not in family:  # move only the tops of the hierarchy
            o.matrix_world.translation -= offset
    bpy.context.view_layer.update()


def export(spec):
    """Save one collection / object family to .blend and/or .glb, posed at the first frame."""
    scene.frame_set(scene.frame_start)
    objects = target_objects(spec["kind"], spec["name"])
    if not spec.get("keep_animation"):
        for o in objects:
            o.animation_data_clear()  # keeps the first-frame pose
            if getattr(o.data, "shape_keys", None) is not None:
                o.data.shape_keys.animation_data_clear()
    if spec.get("recenter", True):
        recenter(objects)
    if spec["kind"] == "collection":
        coll = bpy.data.collections[spec["name"]]
    else:  # gather the object family into a collection named after the asset
        coll = bpy.data.collections.new(spec["asset_name"])
        scene.collection.children.link(coll)
        for o in objects:
            coll.objects.link(o)
    if spec.get("blend"):
        for img in bpy.data.images:  # textures travel inside the .blend
            if img.source == "FILE" and img.filepath and not img.packed_file:
                try:
                    img.pack()
                except RuntimeError:
                    pass
        bpy.data.libraries.write(spec["blend"], {coll}, fake_user=True, compress=True)
        print(f"KWARAI: wrote {spec['blend']}", flush=True)
    if spec.get("glb"):
        for o in scene.objects:
            o.select_set(False)
        for o in objects:
            o.hide_set(False)
            o.select_set(True)
        bpy.ops.export_scene.gltf(filepath=spec["glb"], use_selection=True, export_format="GLB",
                                  export_apply=True, export_animations=bool(spec.get("keep_animation")))
        print(f"KWARAI: wrote {spec['glb']}", flush=True)
    return describe(spec["kind"], spec["name"], objects)


if job.get("manifest"):
    with open(job["manifest"], "w", encoding="utf-8") as fh:
        json.dump(manifest(), fh, indent=1)

if job.get("export"):
    summary = export(job["export"])
    with open(job["export"]["summary"], "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    sys.exit(0)
if job.get("scan_only"):
    sys.exit(0)

# ----- render -------------------------------------------------------------------------------------------------
def composite_over(path, frames):
    """Render with a transparent film and lay the result over the video at `path` in the compositor.

    The video was conformed beforehand (size, fps, length), so video frame N is render frame N. The Standard view
    transform keeps the footage's colours unchanged. Works with the Blender 5 compositor (node groups) and 4.x.
    """
    r = scene.render
    r.film_transparent = True
    r.use_compositing = True
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    footage = bpy.data.images.load(path)
    footage.source = "MOVIE"
    if hasattr(scene, "compositing_node_group"):  # Blender 5.x
        tree = bpy.data.node_groups.new("KWARAI Background", "CompositorNodeTree")
        tree.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
        scene.compositing_node_group = tree
        out = tree.nodes.new("NodeGroupOutput")
    else:  # Blender 4.x
        scene.use_nodes = True
        tree = scene.node_tree
        tree.nodes.clear()
        out = tree.nodes.new("CompositorNodeComposite")
    layers = tree.nodes.new("CompositorNodeRLayers")
    layers.scene = scene
    bg = tree.nodes.new("CompositorNodeImage")
    bg.image = footage
    bg.frame_duration, bg.frame_start, bg.frame_offset = frames, scene.frame_start, 0
    bg.use_cyclic, bg.use_auto_refresh = False, True
    over = tree.nodes.new("CompositorNodeAlphaOver")
    tree.links.new(bg.outputs["Image"], over.inputs[0])
    tree.links.new(layers.outputs["Image"], over.inputs[1])
    tree.links.new(over.outputs["Image"], out.inputs[0])
    print(f"KWARAI: compositing over {path}", flush=True)


if job.get("background"):
    composite_over(job["background"]["path"], job["background"]["frames"])

if scene.camera is None:
    cameras = [o for o in scene.objects if o.type == "CAMERA"]
    if not cameras:
        print("KWARAI: the scene has no camera; create one and assign it to bpy.context.scene.camera",
              file=sys.stderr)
        sys.exit(1)
    scene.camera = cameras[0]

if job.get("preview"):
    # One still frame at a reduced size and sample count, for a quick look in the Code tab.
    p = job["preview"]
    scene.frame_set(p["frame"])
    r = scene.render
    r.resolution_percentage = p["scale"]
    if kw["engine"] == "cycles":
        scene.cycles.samples = p["samples"]
    elif kw["engine"] == "eevee":
        try:
            scene.eevee.taa_render_samples = p["samples"]
        except AttributeError:
            pass
    r.filepath = p["path"]
    bpy.ops.render.render(write_still=True)
    print(f"KWARAI: wrote preview frame {p['frame']} to {p['path']}", flush=True)
    sys.exit(0)

print(f"KWARAI: rendering {scene.frame_end - scene.frame_start + 1} frames "
      f"at {kw['width']}x{kw['height']} with {scene.render.engine}", flush=True)
bpy.ops.render.render(animation=True)
print("KWARAI: done", flush=True)
