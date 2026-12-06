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


def test_code_driven_shot_flow(tmp_path):
    import time

    from kwarai_video.models import Engine

    from .fakes import GOOD_JS, FakeRenderer, fenced, make_codegen

    gen, llm = make_codegen(fenced(GOOD_JS, note="A cube spins."), fenced(GOOD_JS.replace("rotation.y", "rotation.z")))
    renderer = FakeRenderer()
    settings = Settings(_env_file=None, ark_api_key="", kwarai_workspace=tmp_path / "ws", poll_interval=0.01)
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen, renderers={Engine.THREEJS: renderer})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Cubes"})
        r = c.post("/p/cubes/defaults", data={"default_engine": "threejs", "style": "neon on black",
                                              "render_resolution": "480p", "render_ratio": "16:9",
                                              "render_duration": "1", "render_fps": "4"})
        assert "Defaults saved" in r.text
        page = c.post("/p/cubes/shots").text  # new shots use the project's default engine
        sid = re.search(r"/p/cubes/shots/(\w{8})/code/generate", page).group(1)
        assert "Scene code" in page and "Seed media" not in page

        c.post(f"/p/cubes/shots/{sid}", data={"title": "Cube", "prompt": "a cube spinning", "engine": "threejs",
                                              "render_fps": "", "auto_repair_present": "1", "auto_repair": "on"})
        preview = c.get(f"/p/cubes/shots/{sid}/preview").text
        assert "LLM prompt" in preview and "neon on black" in preview and "LLM will write it" in preview

        r = c.post(f"/p/cubes/shots/{sid}/code/generate", data={"feedback": ""})
        assert "Code generated: A cube spins." in r.text and "rotation.y" in r.text and "Live preview" in r.text
        r = c.post(f"/p/cubes/shots/{sid}/code/generate", data={"feedback": "spin around z"})
        assert "Code revised" in r.text and "rotation.z" in r.text
        assert "spin around z" in llm.calls[1][1][0]["content"]

        assert "rotation.z" in c.get(f"/p/cubes/shots/{sid}/code/raw").text
        live = c.get(f"/p/cubes/shots/{sid}/threejs/live").text
        assert "importmap" in live and '"mode": "live"' in live and "code/raw" in live

        c.post(f"/p/cubes/shots/{sid}", data={"title": "Cube", "prompt": "a cube spinning", "engine": "threejs",
                                              "code": GOOD_JS.replace("rotation.y", "rotation.x")})
        assert "rotation.x" in c.get(f"/p/cubes/shots/{sid}/code/raw").text

        runs = c.post(f"/p/cubes/shots/{sid}/generate").text
        assert "Cannot generate" not in runs
        for _ in range(200):
            runs = c.get(f"/p/cubes/shots/{sid}/runs").text
            if "selected take" in runs:
                break
            time.sleep(0.02)
        else:
            raise AssertionError(f"render did not finish: {runs}")
        assert "threejs · 854×480 · 4 fps" in runs and "render log" in runs
        assert "rotation.x" in renderer.rendered[0]

        dup = c.post(f"/p/cubes/shots/{sid}/duplicate").text
        new_sid = re.search(r"/p/cubes/shots/(\w{8})/code/generate", dup).group(1)
        assert "rotation.x" in c.get(f"/p/cubes/shots/{new_sid}/code/raw").text


def test_scene_assets_flow(tmp_path):
    from kwarai_video.models import Engine

    from .fakes import GOOD_JS, FakeRenderer, make_codegen, make_glb, make_wav

    gen, llm = make_codegen()
    settings = Settings(_env_file=None, kwarai_workspace=tmp_path / "ws")
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen, renderers={Engine.THREEJS: FakeRenderer()})
    glb = make_glb(tmp_path / "Hero Robot.glb", scale=2).read_bytes()
    png = make_image(tmp_path / "sketch.png").read_bytes()
    wav = make_wav(tmp_path / "beat.wav").read_bytes()
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Robots"})
        c.post("/p/robots/defaults", data={"default_engine": "threejs"})
        page = c.post("/p/robots/shots").text
        sid = re.search(r"/p/robots/shots/(\w{8})/code/generate", page).group(1)
        base = f"/p/robots/shots/{sid}"
        c.post(base, data={"title": "Wave", "prompt": "the robot waves", "engine": "threejs", "code": GOOD_JS})

        r = c.post(f"{base}/assets/upload", files=[("files", ("Hero Robot.glb", glb, "model/gltf-binary")),
                                                   ("files", ("beat.wav", wav, "audio/wav"))])
        assert "Added hero_robot, beat" in r.text and "size (2, 4, 0)" in r.text
        r = c.post(f"{base}/assets/upload", data={"role": "reference"},
                   files=[("files", ("sketch.png", png, "image/png"))])
        assert "Added sketch" in r.text
        bad = c.post(f"{base}/assets/upload", data={"role": "model"}, files=[("files", ("x.png", png, "image/png"))])
        assert "Unsupported for this role: x.png" in bad.text

        from kwarai_video.store import Workspace

        shot = Workspace(tmp_path / "ws").load("robots").shot(sid)
        robot = next(a for a in shot.assets if a.name == "hero_robot")
        r = c.post(f"{base}/assets/{robot.id}", data={"role": "model", "name": "robot!", "note": "faces +Z"})
        assert "Saved robot" in r.text
        clash = c.post(f"{base}/assets/{robot.id}", data={"role": "model", "name": "beat"})
        assert "already named beat" in clash.text
        wrong = c.post(f"{base}/assets/{robot.id}", data={"role": "texture", "name": "robot"})
        assert "cannot be used as Texture" in wrong.text

        preview = c.get(f"{base}/preview").text
        assert "`robot` (hero-robot.glb" in preview and "faces +Z" in preview and "GLTFLoader" in preview
        assert "describe what it shows" in preview  # MiniMax default: reference images are not sent

        live = c.get(f"{base}/threejs/live").text
        assert '"robot": "/files/robots/assets/hero-robot.glb"' in live and "beat.wav" not in live

        # a second shot can reuse a project file
        page = c.post("/p/robots/shots").text
        sid2 = [s for s in re.findall(r"/p/robots/shots/(\w{8})/code/generate", page)][0]
        assert "hero-robot.glb" in page
        r = c.post(f"/p/robots/shots/{sid2}/assets/attach", data={"file": "hero-robot.glb"})
        assert "Attached hero_robot" in r.text

        sketch = next(a for a in Workspace(tmp_path / "ws").load("robots").shot(sid).assets if a.name == "sketch")
        r = c.post(f"{base}/assets/{sketch.id}/delete")
        assert "Asset removed" in r.text and "sketch.png ·" not in r.text
