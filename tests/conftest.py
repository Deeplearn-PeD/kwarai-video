import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from kwarai_video.store import Workspace

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "ws")


@pytest.fixture
def project(ws):
    return ws.create_project("Test Film")


def make_image(path: Path, size=(640, 360), color=(200, 50, 50)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def make_video(path: Path, seconds: float = 2, size: str = "640x360", fps: int = 24, color: str = "blue",
               audio: bool = False) -> Path:
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)
    return path


def make_film(path: Path, seconds: float = 10, speech=((1.0, 4.0), (6.0, 9.0)), size: str = "320x180",
              fps: int = 24, color: str = "blue") -> Path:
    """A film with a tone while each `speech` range lasts and silence elsewhere: what the editing stage works on."""
    tone = "+".join(f"0.5*sin(2*PI*440*t)*between(t,{a},{b})" for a, b in speech) or "0"
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s={size}:r={fps}:d={seconds}",
           # the quotes are for ffmpeg's own graph parser: the commas inside between() would split the chain
           "-f", "lavfi", "-i", f"aevalsrc='{tone}':s=48000:d={seconds}", "-shortest",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)]
    subprocess.run(cmd, check=True)
    return path


def has_filter(name: str) -> bool:
    out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True)
    return re.search(rf"\s{name}\s", out.stdout) is not None


needs_libass = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or not has_filter("ass"), reason="ffmpeg without libass")
