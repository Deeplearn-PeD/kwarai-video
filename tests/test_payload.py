import pytest

from kwarai_video.models import MediaKind, MediaRef, MediaSource, OutputParams, Role, Shot, ShotMode
from kwarai_video.payload import PayloadError, build_payload, prompt_labels, redact

from .conftest import make_image


class FakeUploader:
    available = True

    def __init__(self):
        self.calls = []

    def upload(self, path):
        self.calls.append(path.name)
        return f"https://cdn.example.com/{path.name}"


def test_text_payload(project, ws):
    project.default_params = OutputParams(resolution="480p", duration=4, seed=42)
    shot = Shot(prompt="  a red fox  ")
    body = build_payload(project, shot, ws.assets_dir(project.slug))
    assert body["content"] == [{"type": "text", "text": "a red fox"}]
    assert body["resolution"] == "480p" and body["duration"] == 4 and body["seed"] == 42
    assert body["model"] == "dreamina-seedance-2-0-260128"


def test_local_image_becomes_data_uri_and_video_is_uploaded(project, ws):
    assets = ws.assets_dir(project.slug)
    make_image(assets / "a.png")
    (assets / "v.mp4").write_bytes(b"fake")
    shot = Shot(prompt="p", mode=ShotMode.REFERENCE, media=[
        MediaRef(kind=MediaKind.IMAGE, source=MediaSource.FILE, value="a.png", role=Role.REFERENCE_IMAGE),
        MediaRef(kind=MediaKind.VIDEO, source=MediaSource.FILE, value="v.mp4", role=Role.REFERENCE_VIDEO),
        MediaRef(kind=MediaKind.AUDIO, source=MediaSource.ASSET, value="abc", role=Role.REFERENCE_AUDIO),
    ])
    up = FakeUploader()
    body = build_payload(project, shot, assets, up)
    image, video, audio = body["content"][1:]
    assert image["image_url"]["url"].startswith("data:image/png;base64,") and image["role"] == "reference_image"
    assert video == {"type": "video_url", "video_url": {"url": "https://cdn.example.com/v.mp4"},
                     "role": "reference_video"}
    assert audio["audio_url"]["url"] == "asset://abc"
    assert up.calls == ["v.mp4"]
    assert "chars]" in redact(body)["content"][1]["image_url"]["url"]


def test_local_video_without_uploader_fails(project, ws):
    (ws.assets_dir(project.slug) / "v.mp4").write_bytes(b"fake")
    shot = Shot(prompt="p", mode=ShotMode.REFERENCE, media=[
        MediaRef(kind=MediaKind.VIDEO, source=MediaSource.FILE, value="v.mp4", role=Role.REFERENCE_VIDEO)])
    with pytest.raises(RuntimeError):
        build_payload(project, shot, ws.assets_dir(project.slug))


def test_first_last_order_and_continuation(project, ws):
    last = MediaRef(kind=MediaKind.IMAGE, source=MediaSource.URL, value="https://x/last.png", role=Role.LAST_FRAME)
    shot = Shot(prompt="p", mode=ShotMode.FIRST_LAST_FRAME, media=[last], continue_from_previous=True)
    body = build_payload(project, shot, ws.assets_dir(project.slug), continuation_frame="https://x/prev.jpg")
    roles = [(c.get("role"), c.get("image_url", {}).get("url")) for c in body["content"][1:]]
    assert roles == [("first_frame", "https://x/prev.jpg"), ("last_frame", "https://x/last.png")]
    with pytest.raises(PayloadError):
        build_payload(project, shot, ws.assets_dir(project.slug))


def test_prompt_labels():
    shot = Shot(mode=ShotMode.REFERENCE, media=[
        MediaRef(id="i1", kind=MediaKind.IMAGE, source=MediaSource.URL, value="u", role=Role.REFERENCE_IMAGE),
        MediaRef(id="v1", kind=MediaKind.VIDEO, source=MediaSource.URL, value="u", role=Role.REFERENCE_VIDEO),
        MediaRef(id="i2", kind=MediaKind.IMAGE, source=MediaSource.URL, value="u", role=Role.REFERENCE_IMAGE),
    ])
    assert prompt_labels(shot) == {"i1": "Image 1", "v1": "Video 1", "i2": "Image 2"}


def test_body_size_limit(project, ws):
    (ws.assets_dir(project.slug) / "big.png").write_bytes(b"\0" * (50 * 1024 * 1024))
    shot = Shot(prompt="p", mode=ShotMode.FIRST_FRAME, media=[
        MediaRef(kind=MediaKind.IMAGE, source=MediaSource.FILE, value="big.png", role=Role.FIRST_FRAME)])
    with pytest.raises(PayloadError, match="64 MB"):
        build_payload(project, shot, ws.assets_dir(project.slug))
