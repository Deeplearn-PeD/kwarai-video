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
