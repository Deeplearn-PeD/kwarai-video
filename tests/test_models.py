import pytest
from pydantic import ValidationError

from kwarai_video.models import ModelVariant, OutputParams, ParamOverrides


def test_defaults_are_valid():
    p = OutputParams()
    assert p.model == ModelVariant.STANDARD and p.resolution == "720p"


@pytest.mark.parametrize("kwargs", [
    {"model": ModelVariant.FAST, "resolution": "1080p"},
    {"model": ModelVariant.MINI, "resolution": "4k"},
    {"duration": 3}, {"duration": 16}, {"ratio": "2:1"}, {"resolution": "360p"}, {"seed": -2},
])
def test_invalid_params(kwargs):
    with pytest.raises(ValidationError):
        OutputParams(**kwargs)


def test_auto_duration_allowed():
    assert OutputParams(duration=-1).duration == -1


def test_overrides_merge():
    defaults = OutputParams(resolution="1080p", duration=8)
    merged = ParamOverrides(duration=12, watermark=True).merged(defaults)
    assert (merged.resolution, merged.duration, merged.watermark) == ("1080p", 12, True)


def test_override_conflict_detected():
    with pytest.raises(ValueError):
        ParamOverrides(model=ModelVariant.FAST).merged(OutputParams(resolution="1080p"))


def test_render_settings_size_and_frames():
    from typing import Any

    import pytest

    from kwarai_video.models import RenderOverrides, RenderSettings

    assert RenderSettings().size == (1280, 720)
    assert RenderSettings(resolution="480p").size == (854, 480)
    assert RenderSettings(ratio="9:16", resolution="1080p").size == (1080, 1920)
    assert RenderSettings(ratio="21:9").size == (1680, 720)
    assert RenderSettings(duration=2.5, fps=30).frame_count == 75
    merged = RenderOverrides(fps=60).merged(RenderSettings(duration=3))
    assert merged.fps == 60 and merged.duration == 3
    bad: dict[str, Any]
    for bad in ({"ratio": "adaptive"}, {"fps": 0}, {"duration": 500}, {"resolution": "8k"}):
        with pytest.raises(ValueError):
            RenderSettings(**bad)


def test_old_runs_and_shots_still_load():
    from kwarai_video.models import Engine, Run, Shot

    run = Run.model_validate({"shot_id": "s", "params": {"model": "dreamina-seedance-2-0-260128"}})
    assert run.engine == Engine.SEEDANCE and run.render is None
    assert Shot.model_validate({"title": "x"}).engine == Engine.SEEDANCE
