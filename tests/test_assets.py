import struct

from PIL import Image

from kwarai_video.assets import asset_name, clean_name, default_role, fits, inspect, make_asset
from kwarai_video.models import AssetRole, SceneAsset

from .conftest import needs_ffmpeg
from .fakes import make_glb, make_wav


def test_roles_and_names():
    assert default_role("robot.GLB") == AssetRole.MODEL
    assert default_role("wood.jpg") == AssetRole.TEXTURE
    assert default_role("sky.hdr") == AssetRole.HDRI
    assert default_role("title.ttf") == AssetRole.FONT
    assert default_role("music.mp3") == AssetRole.SOUNDTRACK
    assert default_role("plate.MOV") == AssetRole.BACKGROUND and fits(AssetRole.BACKGROUND, "plate.webm")
    assert default_role("notes.txt") is None
    assert fits(AssetRole.REFERENCE, "sketch.png") and not fits(AssetRole.MODEL, "sketch.png")
    assert asset_name("Hero Robot.glb", set()) == "hero_robot"
    assert asset_name("Hero Robot.glb", {"hero_robot"}) == "hero_robot_2"
    assert asset_name("3d logo.png", set()) == "a_3d_logo"
    assert clean_name(" my asset! ") == "my_asset"


def test_inspect_gltf_applies_node_transforms(tmp_path):
    info = inspect(make_glb(tmp_path / "m.glb", scale=2, translation=(1, 0, 0)), AssetRole.MODEL)
    assert "1 mesh(es)" in info and "size (2, 4, 0)" in info and "center (2, 2, 0)" in info and "Y-up" in info


def test_inspect_obj_stl_hdr_image_audio(tmp_path):
    obj = tmp_path / "m.obj"
    obj.write_text("o box\nv 0 0 0\nv 2 0 0\nv 0 3 1\nf 1 2 3\n")
    assert "3 vertices, 1 faces" in inspect(obj, AssetRole.MODEL) and "size (2, 3, 1)" in inspect(obj, AssetRole.MODEL)

    stl = tmp_path / "m.stl"
    tri = struct.pack("<3f", 0, 0, 1) + struct.pack("<9f", 0, 0, 0, 4, 0, 0, 0, 5, 0) + b"\0\0"
    stl.write_bytes(b"\0" * 80 + struct.pack("<I", 1) + tri)
    assert "1 triangles" in inspect(stl, AssetRole.MODEL) and "size (4, 5, 0)" in inspect(stl, AssetRole.MODEL)

    hdr = tmp_path / "sky.hdr"
    hdr.write_bytes(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 512 +X 1024\n" + b"\0" * 16)
    assert "1024x512" in inspect(hdr, AssetRole.HDRI)

    img = tmp_path / "wood.png"
    Image.new("RGB", (64, 32)).save(img)
    assert "64x32" in inspect(img, AssetRole.TEXTURE)

    assert "could not inspect" in inspect(tmp_path / "missing.png", AssetRole.TEXTURE)


@needs_ffmpeg
def test_inspect_audio_duration(tmp_path):
    assert "audio, 1.0 s" in inspect(make_wav(tmp_path / "a.wav"), AssetRole.SOUNDTRACK)


def test_make_asset_uses_label_for_unique_name(tmp_path):
    path = make_glb(tmp_path / "robot.glb")
    existing = [SceneAsset(role=AssetRole.MODEL, file="x.glb", name="robot")]
    asset = make_asset("robot.glb", path, existing)
    assert asset is not None
    assert asset.name == "robot_2" and asset.role == AssetRole.MODEL and "glTF" in asset.info
    assert make_asset("notes.txt", path, []) is None


def test_saved_asset_metadata(tmp_path):
    from kwarai_video.assets import describe_saved, read_meta, write_meta

    summary = {"objects": 168, "meshes": 150, "materials": 9, "animated": False,
               "bounds": {"size": [4.4, 2.2, 5.8], "center": [0, 0, 2.9]}}
    blend = describe_saved(summary, "blend", "epidbot")
    assert "Blender file, 168 object(s)" in blend and "size (4.4, 2.2, 5.8)" in blend and "Z-up" in blend
    assert "collection 'epidbot'" in blend
    glb = describe_saved(dict(summary, animated=True), "glb", "epidbot")
    assert "size (4.4, 5.8, 2.2)" in glb and "center (0, 2.9, 0)" in glb and "Y-up" in glb
    assert "includes its animation" in glb

    path = tmp_path / "epidbot.blend"
    path.write_bytes(b"x")
    assert "Blender file (append" in inspect(path, AssetRole.MODEL)
    write_meta(path, blend, "the hero robot", source={"shot": "s1"})
    assert inspect(path, AssetRole.MODEL) == blend and read_meta(path)["source"] == {"shot": "s1"}
    asset = make_asset("epidbot.blend", path, [])
    assert asset is not None
    assert asset.role == AssetRole.MODEL and asset.note == "the hero robot" and asset.info == blend


@needs_ffmpeg
def test_inspect_background_video(tmp_path):
    from .conftest import make_video

    info = inspect(make_video(tmp_path / "plate.mp4", seconds=2, size="320x180", fps=25), AssetRole.BACKGROUND)
    assert info.startswith("video 320x180 px, 25 fps, 2.0 s")
