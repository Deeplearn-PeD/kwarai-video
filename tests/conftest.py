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
