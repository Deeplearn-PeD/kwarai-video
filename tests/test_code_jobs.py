import pytest

from kwarai_video.jobs import JobManager, ValidationFailed
from kwarai_video.models import Engine, RenderOverrides, RunStatus, Shot
from kwarai_video.seedance import SeedanceClient

from .conftest import needs_ffmpeg
from .fake_ark import BASE
from .fakes import GOOD_JS, FakeRenderer, fenced, make_codegen
from .test_jobs import add_shots, wait_terminal

pytestmark = needs_ffmpeg


def manager(ws, codegen=None, renderer=None, max_repairs=2):
    renderer = renderer or FakeRenderer()
    return JobManager(ws, SeedanceClient("key", BASE), poll_interval=0.01, wait_interval=0.01, codegen=codegen,
                      renderers={renderer.engine: renderer}, max_repairs=max_repairs), renderer


def code_shot(**kw):
    return Shot(engine=Engine.THREEJS, prompt="a spinning cube", render=RenderOverrides(duration=1, fps=4), **kw)


async def test_generates_code_then_renders(ws, project):
    gen, llm = make_codegen(fenced(GOOD_JS))
    (shot,) = add_shots(ws, project, code_shot())
    jm, renderer = manager(ws, gen)
    run = jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED, done.error
    assert done.engine == Engine.THREEJS and done.render.fps == 4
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
    jm, renderer = manager(ws, gen)
    jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED and done.attempts == 1
    assert "BROKEN is not defined" in llm.calls[0][1][0]["content"]
    assert ws.read_scene(project.slug, shot).strip() == GOOD_JS.strip()  # the fix is kept


async def test_gives_up_after_max_repairs(ws, project):
    broken = fenced("export default () => BROKEN")
    gen, llm = make_codegen(broken, broken)
    (shot,) = add_shots(ws, project, code_shot())
    ws.write_scene(project.slug, shot, "export default () => BROKEN")
    jm, _ = manager(ws, gen, max_repairs=2)
    jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.FAILED and done.attempts == 2 and "BROKEN is not defined" in done.error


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
