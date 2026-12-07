from kwarai_video.models import MediaKind, MediaRef, MediaSource, Role, Shot, ShotMode
from kwarai_video.validation import has_errors, normalize_roles, validate_shot

from .conftest import make_image, make_video, needs_ffmpeg


def img(value="a.png", role=Role.REFERENCE_IMAGE, source=MediaSource.URL):
    if source == MediaSource.URL:
        value = "https://example.com/" + value
    return MediaRef(kind=MediaKind.IMAGE, source=source, value=value, role=role)


def errors(project, shot, **kw):
    project.shots = [shot] if shot not in project.shots else project.shots
    return [i.message for i in validate_shot(project, shot, **kw) if i.is_error]


def test_text_shot_needs_prompt(project):
    assert errors(project, Shot(mode=ShotMode.TEXT))
    assert not errors(project, Shot(mode=ShotMode.TEXT, prompt="a cat"))


def test_text_mode_rejects_media(project):
    assert errors(project, Shot(prompt="x", mode=ShotMode.TEXT, media=[img()]))


def test_first_frame_mode(project):
    ok = Shot(prompt="x", mode=ShotMode.FIRST_FRAME, media=[img(role=Role.FIRST_FRAME)])
    assert not errors(project, ok)
    two = Shot(prompt="x", mode=ShotMode.FIRST_FRAME,
               media=[img(role=Role.FIRST_FRAME), img("b.png", Role.FIRST_FRAME)])
    assert errors(project, two)


def test_first_last_mode(project):
    ok = Shot(prompt="x", mode=ShotMode.FIRST_LAST_FRAME,
              media=[img(role=Role.FIRST_FRAME), img("b.png", Role.LAST_FRAME)])
    assert not errors(project, ok)
    missing = Shot(prompt="x", mode=ShotMode.FIRST_LAST_FRAME, media=[img(role=Role.FIRST_FRAME)])
    assert errors(project, missing)


def test_reference_mode_limits(project):
    many = Shot(prompt="x", mode=ShotMode.REFERENCE, media=[img(f"{i}.png") for i in range(10)])
    assert any("9" in e for e in errors(project, many))
    mixed = Shot(prompt="x", mode=ShotMode.REFERENCE, media=[img(role=Role.FIRST_FRAME)])
    assert errors(project, mixed)


def test_audio_needs_visual(project):
    audio = MediaRef(kind=MediaKind.AUDIO, source=MediaSource.URL, value="https://x/a.mp3", role=Role.REFERENCE_AUDIO)
    assert any("Audio" in e for e in errors(project, Shot(prompt="x", mode=ShotMode.REFERENCE, media=[audio])))


def test_local_video_needs_uploader(project, ws, tmp_path):
    (ws.assets_dir(project.slug) / "v.mp4").write_bytes(b"0")
    vid = MediaRef(kind=MediaKind.VIDEO, source=MediaSource.FILE, value="v.mp4", role=Role.REFERENCE_VIDEO)
    shot = Shot(prompt="x", mode=ShotMode.REFERENCE, media=[vid])
    assert any("public URL" in e for e in errors(project, shot, probe_files=False))
    assert not errors(project, shot, uploader_available=True, probe_files=False)


def test_image_dimensions_checked(project, ws):
    make_image(ws.assets_dir(project.slug) / "small.png", size=(200, 200))
    shot = Shot(prompt="x", mode=ShotMode.FIRST_FRAME,
                media=[img("small.png", Role.FIRST_FRAME, MediaSource.FILE)])
    assert any("300" in e for e in errors(project, shot, assets_dir=ws.assets_dir(project.slug)))


@needs_ffmpeg
def test_video_duration_total(project, ws):
    a = ws.assets_dir(project.slug)
    media = []
    for i in range(2):
        make_video(a / f"v{i}.mp4", seconds=9)
        media.append(MediaRef(kind=MediaKind.VIDEO, source=MediaSource.FILE, value=f"v{i}.mp4",
                              role=Role.REFERENCE_VIDEO))
    shot = Shot(prompt="x", mode=ShotMode.REFERENCE, media=media)
    errs = errors(project, shot, assets_dir=a, uploader_available=True)
    assert any("exceeds 15 s" in e for e in errs)


def test_continue_from_previous(project):
    first = Shot(prompt="a")
    second = Shot(prompt="b", mode=ShotMode.FIRST_FRAME, continue_from_previous=True)
    project.shots = [first, second]
    assert not has_errors(validate_shot(project, second))
    first.continue_from_previous = True
    first.mode = ShotMode.FIRST_FRAME
    assert has_errors(validate_shot(project, first))


def test_normalize_roles_on_mode_change():
    shot = Shot(mode=ShotMode.REFERENCE, media=[img("1.png"), img("2.png")])
    shot.mode = ShotMode.FIRST_LAST_FRAME
    normalize_roles(shot)
    assert [m.role for m in shot.media] == [Role.FIRST_FRAME, Role.LAST_FRAME]
    shot.mode = ShotMode.REFERENCE
    normalize_roles(shot)
    assert all(m.role == Role.REFERENCE_IMAGE for m in shot.media)
