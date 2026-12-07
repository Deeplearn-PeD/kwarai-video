from typing import Any

from kwarai_video.media import probe
from kwarai_video.models import MediaKind, OutputParams, Run, RunStatus, Shot
from kwarai_video.stitch import stitch_project

from .conftest import make_video, needs_ffmpeg


@needs_ffmpeg
def test_stitch_selected_takes(ws, project):
    a, b, c = Shot(title="A"), Shot(title="B"), Shot(title="C (no take)")
    project.shots = [a, b, c]
    ws.save(project)
    kwargs: dict[str, Any]
    for shot, kwargs in ((a, {"audio": True}), (b, {"size": "480x480", "fps": 30})):
        run = Run(shot_id=shot.id, status=RunStatus.SUCCEEDED, params=OutputParams(), video_file="video.mp4")
        ws.save_run(project.slug, run)
        make_video(ws.run_dir(project.slug, shot.id, run.id) / "video.mp4", seconds=2, **kwargs)
    out, missing = stitch_project(ws, project.slug)
    info = probe(out, MediaKind.VIDEO)
    assert missing == ["C (no take)"]
    assert (info.width, info.height) == (640, 480)
    assert info.duration is not None and 3.8 < info.duration < 4.3
