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
