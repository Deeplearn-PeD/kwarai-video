from typing import Any

import pytest

from kwarai_video.codegen import CodeGenerator
from kwarai_video.jobs import JobManager, ValidationFailed
from kwarai_video.models import Engine, RenderOverrides, RunStatus, Shot
from kwarai_video.seedance import SeedanceClient
from kwarai_video.store import Workspace

from .conftest import needs_ffmpeg
from .fake_ark import BASE
from .fakes import GOOD_JS, FakeBlenderRenderer, FakeRenderer, fenced, make_codegen
from .test_jobs import add_shots, wait_terminal

pytestmark = needs_ffmpeg


def manager(ws: Workspace, codegen: CodeGenerator | None = None,
            renderer: FakeRenderer | FakeBlenderRenderer | None = None,
            max_repairs: int = 2) -> tuple[JobManager, FakeRenderer]:
    renderer = renderer or FakeRenderer()
    return JobManager(ws, SeedanceClient("key", BASE), poll_interval=0.01, wait_interval=0.01, codegen=codegen,
                      renderers={renderer.engine: renderer}, max_repairs=max_repairs), renderer


def code_shot(**kw: Any) -> Shot:
    return Shot(engine=Engine.THREEJS, prompt="a spinning cube", render=RenderOverrides(duration=1, fps=4), **kw)


async def test_generates_code_then_renders(ws, project):
    gen, llm = make_codegen(fenced(GOOD_JS))
    (shot,) = add_shots(ws, project, code_shot())
    jm, renderer = manager(ws, gen)
    run = jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED, done.error
    assert done.engine == Engine.THREEJS and done.render is not None and done.render.fps == 4
    run_dir = ws.run_dir(project.slug, shot.id, run.id)
    assert (run_dir / "video.mp4").stat().st_size > 0 and (run_dir / "last_frame.jpg").exists()
    assert not (run_dir / "frames").exists()
    assert (run_dir / "scene.js").read_text() == GOOD_JS
    assert ws.read_scene(project.slug, ws.load(project.slug).shot(shot.id)).strip() == GOOD_JS.strip()
    assert ws.load(project.slug).shot(shot.id).selected_run == run.id
    assert len(llm.calls) == 1 and renderer.rendered == [GOOD_JS]


async def test_existing_code_is_rendered_without_llm(ws, project):
    (shot,) = add_shots(ws, project, code_shot())
    ws.write_scene(project.slug, shot, GOOD_JS)
    jm, renderer = manager(ws, codegen=None)
    jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED and renderer.rendered == [GOOD_JS.strip() + "\n"]


async def test_failed_render_is_repaired_by_llm(ws, project):
    gen, llm = make_codegen(fenced(GOOD_JS))
    (shot,) = add_shots(ws, project, code_shot())
    ws.write_scene(project.slug, shot, "export default () => BROKEN")
    jm, _renderer = manager(ws, gen)
    jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED and done.attempts == 1
    assert "BROKEN is not defined" in llm.calls[0][1][0]["content"]
    assert ws.read_scene(project.slug, shot).strip() == GOOD_JS.strip()  # the fix is kept


async def test_gives_up_after_max_repairs(ws, project):
    broken = fenced("export default () => BROKEN")
    gen, _llm = make_codegen(broken, broken)
    (shot,) = add_shots(ws, project, code_shot())
    ws.write_scene(project.slug, shot, "export default () => BROKEN")
    jm, _ = manager(ws, gen, max_repairs=2)
    jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.FAILED and done.attempts == 2 and "BROKEN is not defined" in (done.error or "")


async def test_auto_repair_off_fails_immediately(ws, project):
    gen, llm = make_codegen()
    (shot,) = add_shots(ws, project, code_shot(auto_repair=False))
    ws.write_scene(project.slug, shot, "export default () => BROKEN")
    jm, _ = manager(ws, gen)
    jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.FAILED and done.attempts == 0 and not llm.calls


async def test_validation_blocks_unrenderable_shots(ws, project):
    (no_llm,) = add_shots(ws, project, code_shot())
    jm, _ = manager(ws, codegen=make_codegen(ready=False)[0])
    with pytest.raises(ValidationFailed, match="LLM is not configured"):
        jm.submit(project.slug, no_llm.id)
    jm, _ = manager(ws, codegen=make_codegen()[0], renderer=FakeRenderer(available=False))
    with pytest.raises(ValidationFailed, match="renderer unavailable"):
        jm.submit(project.slug, no_llm.id)


async def test_seedance_shot_continues_from_code_shot(ws, project):
    """A code-rendered take provides last_frame.jpg, so a following Seedance shot can chain from it."""
    import respx

    from kwarai_video.models import ShotMode

    from .fake_ark import FakeArk

    with respx.mock(assert_all_called=False) as router:
        ark = FakeArk(router)
        first, second = add_shots(ws, project, code_shot(),
                                  Shot(prompt="continue", mode=ShotMode.FIRST_FRAME, continue_from_previous=True))
        ws.write_scene(project.slug, first, GOOD_JS)
        jm, _ = manager(ws)
        started, skipped = jm.submit_pending(project.slug)
        assert len(started) == 2 and not skipped
        await wait_terminal(ws, project.slug, first.id)
        (done,) = await wait_terminal(ws, project.slug, second.id)
        assert done.status == RunStatus.SUCCEEDED
        assert ark.created[0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


async def test_assets_reach_renderer_and_soundtrack_is_muxed(ws, project):
    import subprocess

    from kwarai_video.models import AssetRole, SceneAsset

    from .fakes import make_glb, make_wav

    make_glb(ws.assets_dir(project.slug) / "robot.glb")
    make_wav(ws.assets_dir(project.slug) / "beat.wav", seconds=3)
    (shot,) = add_shots(ws, project, code_shot(assets=[
        SceneAsset(role=AssetRole.MODEL, file="robot.glb", name="robot"),
        SceneAsset(role=AssetRole.SOUNDTRACK, file="beat.wav", name="beat"),
    ]))
    ws.write_scene(project.slug, shot, GOOD_JS)
    jm, renderer = manager(ws)
    run = jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED, done.error
    assert renderer.assets[0] == {"robot": ws.assets_dir(project.slug) / "robot.glb"}  # soundtrack not a scene asset
    assert done.assets == {"robot": "robot.glb", "beat": "beat.wav"}
    video = ws.run_dir(project.slug, shot.id, run.id) / "video.mp4"
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
                          "-of", "csv=p=0", str(video)], capture_output=True, text=True).stdout
    assert "audio" in out and "video" in out
    duration = float([ln for ln in out.split() if ln.replace(".", "").isdigit()][-1])
    assert 0.9 < duration < 1.3  # audio trimmed to the 1 s render, not 3 s


async def test_asset_validation(ws, project):
    from kwarai_video.models import AssetRole, SceneAsset

    (shot,) = add_shots(ws, project, code_shot(assets=[
        SceneAsset(role=AssetRole.MODEL, file="gone.glb", name="gone"),
        SceneAsset(role=AssetRole.MODEL, file="pic.png", name="pic"),
        SceneAsset(role=AssetRole.SOUNDTRACK, file="a.wav", name="a"),
        SceneAsset(role=AssetRole.SOUNDTRACK, file="b.wav", name="a"),
        SceneAsset(role=AssetRole.REFERENCE, file="ref.png", name="ref"),
    ]))
    ws.write_scene(project.slug, shot, GOOD_JS)
    jm, _ = manager(ws, codegen=make_codegen()[0])
    messages = [i.message for i in jm.validate(ws.load(project.slug), ws.load(project.slug).shot(shot.id))]
    text = "\n".join(messages)
    assert "gone.glb is missing" in text and "a .png file cannot be a model" in text
    assert "Only one soundtrack" in text and "unique" in text and "describe what it shows" in text


async def test_background_video_reaches_blender_renderer_only(ws, project):
    from kwarai_video.models import AssetRole, SceneAsset

    from .conftest import make_video
    from .fakes import GOOD_PY, FakeBlenderRenderer

    make_video(ws.assets_dir(project.slug) / "plate.mp4", seconds=1)
    shot = code_shot(assets=[SceneAsset(role=AssetRole.BACKGROUND, file="plate.mp4", name="plate")])
    shot.engine = Engine.BLENDER
    (shot,) = add_shots(ws, project, shot)
    ws.write_scene(project.slug, shot, GOOD_PY)
    jm, renderer = manager(ws, renderer=FakeBlenderRenderer())
    jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED, done.error
    assert renderer.backgrounds == [ws.assets_dir(project.slug) / "plate.mp4"]
    assert renderer.assets == [{}]  # the background is not a scene asset the code loads


async def test_background_validation(ws, project):
    from kwarai_video.models import AssetRole, SceneAsset

    from .conftest import make_video

    for name in ("a.mp4", "b.mp4"):
        make_video(ws.assets_dir(project.slug) / name, seconds=1)
    two = [SceneAsset(role=AssetRole.BACKGROUND, file="a.mp4", name="a"),
           SceneAsset(role=AssetRole.BACKGROUND, file="b.mp4", name="b")]
    (shot,) = add_shots(ws, project, code_shot(assets=two))
    ws.write_scene(project.slug, shot, GOOD_JS)
    jm, _ = manager(ws, codegen=make_codegen()[0])
    text = "\n".join(i.message for i in jm.validate(ws.load(project.slug), ws.load(project.slug).shot(shot.id)))
    assert "Only one background video" in text and "only work in Blender shots" in text
