"""Scene assets for code-driven shots: role detection, naming and inspection.

On upload each file is measured (image size, audio length, 3D model bounds...) so the LLM can place and scale
things sensibly without seeing the file itself.
"""

from __future__ import annotations

import json
import math
import re
import struct
from pathlib import Path

from PIL import Image

from .models import AssetRole, MediaKind, SceneAsset

ROLE_EXTS: dict[AssetRole, set[str]] = {
    AssetRole.MODEL: {".glb", ".gltf", ".obj", ".fbx", ".stl", ".ply", ".blend"},
    AssetRole.TEXTURE: {".png", ".jpg", ".jpeg", ".webp"},
    AssetRole.HDRI: {".hdr", ".exr"},
    AssetRole.FONT: {".ttf", ".otf"},
    AssetRole.REFERENCE: {".png", ".jpg", ".jpeg", ".webp"},
    AssetRole.SOUNDTRACK: {".wav", ".mp3", ".ogg", ".flac", ".m4a", ".aac"},
    AssetRole.BACKGROUND: {".mp4", ".mov", ".webm", ".mkv"},
}
ALL_EXTS = set().union(*ROLE_EXTS.values())


def default_role(filename: str) -> AssetRole | None:
    """The natural role for a file; images default to textures."""
    ext = Path(filename).suffix.lower()
    for role in (AssetRole.MODEL, AssetRole.TEXTURE, AssetRole.HDRI, AssetRole.FONT, AssetRole.SOUNDTRACK,
                 AssetRole.BACKGROUND):
        if ext in ROLE_EXTS[role]:
            return role
    return None


def fits(role: AssetRole, filename: str) -> bool:
    return Path(filename).suffix.lower() in ROLE_EXTS[role]


def asset_name(filename: str, taken: set[str]) -> str:
    """A code-friendly identifier from a filename, unique among `taken` (e.g. 'Hero Robot.glb' -> 'hero_robot')."""
    base = re.sub(r"[^a-z0-9]+", "_", Path(filename).stem.lower()).strip("_") or "asset"
    if base[0].isdigit():
        base = "a_" + base
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def clean_name(name: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_]+", "_", name.strip()).strip("_")
    return ("a_" + name if name[:1].isdigit() else name)[:64]


# ----- sidecar metadata for assets saved from takes -------------------------------------------
def meta_path(path: Path) -> Path:
    return path.with_name(path.name + ".json")


def read_meta(path: Path) -> dict:
    try:
        return json.loads(meta_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_meta(path: Path, info: str, note: str, **extra) -> None:
    meta_path(path).write_text(json.dumps({"info": info, "note": note, **extra}, indent=1), encoding="utf-8")


def describe_saved(summary: dict, fmt: str, collection: str) -> str:
    """The info line for an asset saved from a take, from the export summary."""
    parts = [f"{'Blender file' if fmt == 'blend' else 'glTF'}, {summary['objects']} object(s), "
             f"{summary['meshes']} mesh(es), {summary['materials']} material(s)"]
    b = summary.get("bounds")
    if b:
        size, center = b["size"], b["center"]
        if fmt == "glb":  # glTF is Y-up: Blender (x, y, z) -> (x, z, -y)
            size, center = [size[0], size[2], size[1]], [center[0], center[2], -center[1]]
        f = lambda v: ", ".join(f"{x:.3g}" for x in v)  # noqa: E731
        parts.append(f"size ({f(size)}), center ({f(center)}), {'Z' if fmt == 'blend' else 'Y'}-up")
    if fmt == "blend":
        parts.append(f"collection {collection!r}")
    if summary.get("animated"):
        parts.append("includes its animation")
    return "; ".join(parts)


# ----- inspection ----------------------------------------------------------------------------
def inspect(path: Path, role: AssetRole) -> str:
    """A one-line description of what the file contains, for the LLM. Never raises."""
    meta = read_meta(path)
    if meta.get("info"):
        return meta["info"]
    try:
        if role in (AssetRole.TEXTURE, AssetRole.REFERENCE):
            with Image.open(path) as im:
                return f"image {im.width}x{im.height} px, {im.mode}"
        if role == AssetRole.HDRI:
            size = _hdr_size(path) if path.suffix.lower() == ".hdr" else None
            return f"equirectangular HDR {size[0]}x{size[1]} px" if size else "HDR environment map"
        if role == AssetRole.SOUNDTRACK:
            from .media import probe

            info = probe(path, MediaKind.AUDIO)
            return f"audio, {info.duration:.1f} s" if info.duration else "audio"
        if role == AssetRole.BACKGROUND:
            from .media import probe

            info = probe(path, MediaKind.VIDEO)
            if info.error:
                return info.error
            parts = [f"video {info.width}x{info.height} px"]
            if info.fps:
                parts.append(f"{info.fps:g} fps")
            if info.duration:
                parts.append(f"{info.duration:.1f} s")
            return ", ".join(parts)
        if role == AssetRole.MODEL:
            return _inspect_model(path)
        if role == AssetRole.FONT:
            return f"{path.suffix.lower().lstrip('.').upper()} font"
    except Exception as exc:  # noqa: BLE001 - inspection is best-effort
        return f"could not inspect: {exc}"[:200]
    return ""


def _hdr_size(path: Path) -> tuple[int, int] | None:
    with open(path, "rb") as fh:
        head = fh.read(4096)
    m = re.search(rb"\n[-+]Y (\d+) [-+]X (\d+)", head)
    return (int(m.group(2)), int(m.group(1))) if m else None


def _fmt_bounds(lo: list[float], hi: list[float], up: str) -> str:
    size = [h - l for l, h in zip(lo, hi)]
    center = [(l + h) / 2 for l, h in zip(lo, hi)]
    f = lambda v: ", ".join(f"{x:.3g}" for x in v)  # noqa: E731
    return f"size ({f(size)}), center ({f(center)}), {up}-up"


def _inspect_model(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".glb", ".gltf"):
        return _inspect_gltf(path)
    if ext == ".obj":
        return _inspect_obj(path)
    if ext == ".stl":
        return _inspect_stl(path)
    if ext == ".ply":
        return _inspect_ply(path)
    if ext == ".blend":
        return "Blender file (append its collections with bpy.data.libraries.load)"
    return f"{ext.lstrip('.').upper()} model ({path.stat().st_size // 1024} KB)"


def read_gltf_json(path: Path) -> dict:
    data = path.read_bytes()
    if path.suffix.lower() == ".gltf":
        return json.loads(data)
    magic, _version, _length = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:  # 'glTF'
        raise ValueError("not a GLB file")
    chunk_len, chunk_type = struct.unpack_from("<II", data, 12)
    if chunk_type != 0x4E4F534A:  # 'JSON'
        raise ValueError("GLB without a JSON chunk")
    return json.loads(data[20:20 + chunk_len])


def _mat_mul(a: list[float], b: list[float]) -> list[float]:
    """4x4 column-major matrix product a*b."""
    return [sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4)]


def _node_matrix(node: dict) -> list[float]:
    if "matrix" in node:
        return list(node["matrix"])
    tx, ty, tz = node.get("translation", [0, 0, 0])
    x, y, z, w = node.get("rotation", [0, 0, 0, 1])
    sx, sy, sz = node.get("scale", [1, 1, 1])
    r = [1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w), 0,
         2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w), 0,
         2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y), 0,
         0, 0, 0, 1]
    for i, s in enumerate((sx, sy, sz)):
        for row in range(3):
            r[i * 4 + row] *= s
    r[12], r[13], r[14] = tx, ty, tz
    return r


def _transform(m: list[float], p: tuple[float, float, float]) -> list[float]:
    return [m[r] * p[0] + m[4 + r] * p[1] + m[8 + r] * p[2] + m[12 + r] for r in range(3)]


def _inspect_gltf(path: Path) -> str:
    gltf = read_gltf_json(path)
    nodes, meshes, accessors = gltf.get("nodes", []), gltf.get("meshes", []), gltf.get("accessors", [])
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    identity: list[float] = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

    def visit(index: int, parent: list[float], depth: int = 0) -> None:
        if depth > 64:
            return
        node = nodes[index]
        world = _mat_mul(parent, _node_matrix(node))
        if "mesh" in node:
            for prim in meshes[node["mesh"]].get("primitives", []):
                acc = accessors[prim.get("attributes", {}).get("POSITION", -1)] if "POSITION" in prim.get(
                    "attributes", {}) else None
                if not acc or "min" not in acc:
                    continue
                for corner in ((x, y, z) for x in (acc["min"][0], acc["max"][0])
                               for y in (acc["min"][1], acc["max"][1]) for z in (acc["min"][2], acc["max"][2])):
                    p = _transform(world, corner)
                    for i in range(3):
                        lo[i], hi[i] = min(lo[i], p[i]), max(hi[i], p[i])
        for child in node.get("children", []):
            visit(child, world, depth + 1)

    scene = gltf.get("scenes", [{}])[gltf.get("scene", 0)] if gltf.get("scenes") else {"nodes": range(len(nodes))}
    for root in scene.get("nodes", []):
        visit(root, identity)
    parts = [f"glTF, {len(meshes)} mesh(es), {len(gltf.get('materials', []))} material(s)"]
    if lo[0] != math.inf:
        parts.append(_fmt_bounds(lo, hi, "Y"))
    anims = [a.get("name") or f"#{i}" for i, a in enumerate(gltf.get("animations", []))]
    if anims:
        parts.append("animations: " + ", ".join(anims[:12]))
    if gltf.get("skins"):
        parts.append("rigged")
    if "KHR_draco_mesh_compression" in gltf.get("extensionsUsed", []):
        parts.append("Draco-compressed")
    if path.suffix.lower() == ".gltf" and any("uri" in b and not str(b["uri"]).startswith("data:")
                                                for b in gltf.get("buffers", [])):
        parts.append("external buffers: upload the .bin/texture files too, or use .glb")
    return "; ".join(parts)


def _bounds_of(points) -> tuple[list[float], list[float], int] | None:
    lo, hi, n = [math.inf] * 3, [-math.inf] * 3, 0
    for p in points:
        n += 1
        for i in range(3):
            lo[i], hi[i] = min(lo[i], p[i]), max(hi[i], p[i])
    return (lo, hi, n) if n else None


def _inspect_obj(path: Path) -> str:
    faces, objects = 0, 0

    def verts():
        nonlocal faces, objects
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if line.startswith("v "):
                    yield [float(v) for v in line.split()[1:4]]
                elif line.startswith("f "):
                    faces += 1
                elif line.startswith(("o ", "g ")):
                    objects += 1

    b = _bounds_of(verts())
    text = f"OBJ, {b[2] if b else 0} vertices, {faces} faces, {max(objects, 1)} object(s)"
    return text + ("; " + _fmt_bounds(b[0], b[1], "Y") if b else "")


def _inspect_stl(path: Path) -> str:
    data = path.read_bytes()
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + count * 50 == len(data):  # binary STL
            pts = (struct.unpack_from("<3f", data, 84 + i * 50 + 12 + k * 12) for i in range(count) for k in range(3))
            b = _bounds_of(pts)
            return f"STL, {count} triangles" + ("; " + _fmt_bounds(b[0], b[1], "Z") if b else "")
    pts = ([float(v) for v in ln.split()[1:4]] for ln in data.decode("utf-8", "ignore").splitlines()
           if ln.strip().startswith("vertex"))
    b = _bounds_of(pts)
    return f"STL (ASCII), {b[2] // 3 if b else 0} triangles" + ("; " + _fmt_bounds(b[0], b[1], "Z") if b else "")


def _inspect_ply(path: Path) -> str:
    with open(path, "rb") as fh:
        header = fh.read(4096).split(b"end_header")[0].decode("ascii", "ignore")
    m = re.search(r"element vertex (\d+)", header)
    f = re.search(r"element face (\d+)", header)
    return f"PLY, {m.group(1) if m else '?'} vertices, {f.group(1) if f else 0} faces"


# ----- helpers used by the app ---------------------------------------------------------------
def make_asset(filename: str, path: Path, existing: list[SceneAsset], role: AssetRole | None = None,
               label: str = "") -> SceneAsset | None:
    role = role or default_role(filename)
    if role is None:
        return None
    name = asset_name(label or filename, {a.name for a in existing})
    return SceneAsset(role=role, file=filename, name=name, info=inspect(path, role),
                       note=read_meta(path).get("note", ""))
