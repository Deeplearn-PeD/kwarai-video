import re

import respx
from fastapi.testclient import TestClient

from kwarai_video.config import Settings
from kwarai_video.seedance import SeedanceClient
from kwarai_video.web.app import create_app, split_into_shots

from .conftest import make_image
from .fake_ark import BASE, FakeArk


def make_client(tmp_path):
    settings = Settings(_env_file=None, ark_api_key="key", ark_base_url=BASE, kwarai_workspace=tmp_path / "ws",
                        poll_interval=0.01)
    return TestClient(create_app(settings, SeedanceClient("key", BASE)))


def test_split_into_shots():
    assert split_into_shots("## Open\nA city.\n\n## Close\nNight.") == [("Open", "A city."), ("Close", "Night.")]
    assert split_into_shots("one\n\ntwo") == [("Shot 1", "one"), ("Shot 2", "two")]


def test_project_and_shot_flow(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        ark = FakeArk(router)
        with make_client(tmp_path) as c:
            r = c.post("/projects", data={"name": "My Film"})
            assert r.status_code == 200 and "My Film" in r.text
            slug = "my-film"
            c.post(f"/p/{slug}/split", data={"script": "## Intro\nA lighthouse at dusk.\n\n## Storm\nWaves crash."})
            page = c.get(f"/p/{slug}").text
            assert "Intro" in page and "Storm" in page
            shot_ids = re.findall(rf"/p/{slug}/shots/(\w{{8}})\"", page)
            sid = shot_ids[0]

            r = c.post(f"/p/{slug}/shots/{sid}", data={
                "title": "Intro", "prompt": "A lighthouse at dusk, slow dolly in", "mode": "first_frame",
                "resolution": "480p", "duration": "4", "generate_audio": "false"})
            assert "Shot saved" in r.text

            img = make_image(tmp_path / "seed.png")
            r = c.post(f"/p/{slug}/shots/{sid}/media/upload", files={"files": ("seed.png", img.read_bytes(), "image/png")})
            assert "Image 1" in r.text

            preview = c.get(f"/p/{slug}/shots/{sid}/preview").text
            assert "Ready to generate" in preview and "first_frame" in preview

            bad = c.post(f"/p/{slug}/shots/{sid}", data={"title": "Intro", "prompt": "x", "mode": "first_frame",
                                                          "model": "dreamina-seedance-2-0-fast-260128", "resolution": "1080p"})
            assert "only supports 480p and 720p" in bad.text

            runs = c.post(f"/p/{slug}/shots/{sid}/generate").text
            assert "Cannot generate" not in runs
            import time

            for _ in range(200):
                if "selected take" in c.get(f"/p/{slug}/shots/{sid}/runs").text:
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("run did not finish")
            body = ark.created[0]
            assert body["resolution"] == "480p" and body["duration"] == 4 and body["generate_audio"] is False
            assert body["content"][1]["role"] == "first_frame"
