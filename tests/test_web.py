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

        r = c.post(f"/p/cubes/shots/{sid}/code/generate", data={"feedback": "make it pink"})  # no code yet
        assert "Code generated: A cube spins." in r.text and "rotation.y" in r.text and "Live preview" in r.text
        r = c.post(f"/p/cubes/shots/{sid}/code/generate", data={"feedback": "spin around z"})
        assert "Code revised" in r.text and "rotation.z" in r.text
        assert "spin around z" in llm.calls[1][1][0]["content"]
        first = llm.calls[0][1][0]["content"]
        assert "Additional instructions for this version:\nmake it pink" in first and "Revise" not in first

        assert "rotation.z" in c.get(f"/p/cubes/shots/{sid}/code/raw").text
        live = c.get(f"/p/cubes/shots/{sid}/threejs/live").text
        assert "importmap" in live and '"mode": "live"' in live and "code/raw" in live

        c.post(f"/p/cubes/shots/{sid}/code", data={"code": GOOD_JS.replace("rotation.y", "rotation.x")})
        assert "rotation.x" in c.get(f"/p/cubes/shots/{sid}/code/raw").text
        # saving the shot form never touches the code, even if a stale page sends a code field
        c.post(f"/p/cubes/shots/{sid}", data={"title": "Cube", "prompt": "a cube spinning", "engine": "threejs",
                                              "code": ""})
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
        assert "describe what it shows" in preview  # the injected fake codegen has vision off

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


def test_code_tab_editor_and_save_endpoint(tmp_path):
    import json

    from kwarai_video.models import Engine

    from .fakes import GOOD_PY, FakeRenderer, make_codegen, make_glb

    gen, _ = make_codegen()
    settings = Settings(_env_file=None, kwarai_workspace=tmp_path / "ws")
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen, renderers={Engine.BLENDER: FakeRenderer(Engine.BLENDER)})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Ed"})
        c.post("/p/ed/defaults", data={"default_engine": "blender"})
        page = c.post("/p/ed/shots").text
        sid = re.search(r"/p/ed/shots/(\w{8})/code/generate", page).group(1)
        base = f"/p/ed/shots/{sid}"
        c.post(f"{base}/assets/upload", files=[("files", ("robot.glb", make_glb(tmp_path / "robot.glb").read_bytes()))])

        r = c.post(f"{base}/code", data={"code": GOOD_PY}, headers={"X-Fetch": "1"})
        data = r.json()
        assert data["ok"] and data["lines"] == GOOD_PY.count("\n") + 1 and len(data["version"]) == 12
        r = c.post(f"{base}/code", data={"code": GOOD_PY + "\n# edited\n"})
        assert "Code saved" in r.text and str(r.url).endswith("#code")
        assert "# edited" in c.get(f"{base}/code/raw").text

        page = c.get(base).text
        assert 'data-tab="code"' in page and 'id="monaco"' in page and "/static/code-editor.js" in page
        shot_form = page[page.index('id="shot-form"'):page.index("</form>", page.index('id="shot-form"'))]
        assert 'name="code"' not in shot_form  # saving the shot can't overwrite code edits
        cfg = json.loads(re.search(r"data-config='([^']*)'", page).group(1).replace("&#34;", '"'))
        assert cfg["language"] == "python" and cfg["saveUrl"] == f"{base}/code"
        assert cfg["assets"] == [{"name": "robot", "role": "model", "file": "robot.glb"}]
        assert cfg["monacoBase"].endswith("/monaco-editor@0.52.2/min") and "three.module.js" in cfg["threeUrl"]

        # Seedance shots have no Code tab
        c.post(f"{base}", data={"title": "x", "engine": "seedance"})
        assert 'data-tab="code"' not in c.get(base).text



def test_code_saves_refuse_stale_versions_and_takes_can_restore_code(tmp_path):
    import time

    from kwarai_video.models import Engine

    from .fakes import GOOD_JS, FakeRenderer, make_codegen

    gen, _ = make_codegen()
    settings = Settings(_env_file=None, kwarai_workspace=tmp_path / "ws", poll_interval=0.01)
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen, renderers={Engine.THREEJS: FakeRenderer()})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "V"})
        c.post("/p/v/defaults", data={"default_engine": "threejs", "render_duration": "1", "render_fps": "4"})
        page = c.post("/p/v/shots").text
        sid = re.search(r"/p/v/shots/(\w{8})/code/generate", page).group(1)
        base = f"/p/v/shots/{sid}"
        empty = c.get(f"{base}/code/version").json()["version"]
        assert f'value="{empty}" id="code-version"' in c.get(base).text and 'id="code-initial"' in c.get(base).text

        # the code changes elsewhere (e.g. the LLM) while a page still holds the empty version
        v1 = c.post(f"{base}/code", data={"code": GOOD_JS, "version": empty}, headers={"X-Fetch": "1"}).json()["version"]
        stale = c.post(f"{base}/code", data={"code": "", "version": empty}, headers={"X-Fetch": "1"})
        assert stale.status_code == 409 and stale.json() == {"ok": False, "conflict": True, "version": v1}
        assert c.get(f"{base}/code/raw").text.strip() == GOOD_JS.strip()
        r = c.post(f"{base}/code", data={"code": "", "version": empty})
        assert "your edit was not saved" in r.text
        forced = c.post(f"{base}/code", data={"code": GOOD_JS + "// mine", "version": empty, "force": "1"},
                        headers={"X-Fetch": "1"})
        assert forced.status_code == 200 and "// mine" in c.get(f"{base}/code/raw").text

        # render a take, change the code, then restore the take's code
        c.post(f"{base}/code", data={"code": GOOD_JS})
        c.post(f"{base}/generate")
        for _ in range(200):
            runs = c.get(f"{base}/runs").text
            if "restore this code" in runs:
                break
            time.sleep(0.02)
        run_id = re.search(rf"{base}/runs/([\w-]+)/restore-code", runs).group(1)
        c.post(f"{base}/code", data={"code": "export default () => ({})"})
        r = c.post(f"{base}/runs/{run_id}/restore-code")
        assert f"Restored the code of take {run_id}" in r.text
        assert c.get(f"{base}/code/raw").text.strip() == GOOD_JS.strip()


def test_save_take_objects_as_assets(tmp_path):
    import time

    from kwarai_video.models import Engine
    from kwarai_video.store import Workspace

    from .fakes import GOOD_PY, FakeBlenderRenderer, FakeRenderer, make_codegen

    blender = FakeBlenderRenderer()
    gen, _ = make_codegen()
    settings = Settings(_env_file=None, kwarai_workspace=tmp_path / "ws", poll_interval=0.01)
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen,
                     renderers={Engine.BLENDER: blender, Engine.THREEJS: FakeRenderer()})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Bots"})
        c.post("/p/bots/defaults", data={"default_engine": "blender", "render_duration": "1", "render_fps": "4"})
        page = c.post("/p/bots/shots").text
        sid = re.search(r"/p/bots/shots/(\w{8})/code/generate", page).group(1)
        base = f"/p/bots/shots/{sid}"
        c.post(base, data={"title": "Hello", "prompt": "robot waves", "engine": "blender"})
        c.post(f"{base}/code", data={"code": GOOD_PY})
        c.post(f"{base}/generate")
        for _ in range(200):
            runs = c.get(f"{base}/runs").text
            if "Save as asset" in runs:
                break
            time.sleep(0.02)
        run_id = re.search(rf"{base}/runs/([\w-]+)/save-asset", runs).group(1)
        assert "Robot · 12 parts · 1.0 × 0.8 × 2.0 · animated" in runs

        r = c.post(f"{base}/runs/{run_id}/save-asset", data={
            "target": "object:Robot", "asset_name": "Hero Bot", "formats": ["blend", "glb"],
            "recenter": "on", "note": "the hero robot"})
        assert "Saved hero-bot.blend and hero-bot.glb to the project&#39;s assets" in r.text
        assert blender.exports[-1] == dict(kind="object", name="Robot", asset_name="hero_bot",
                                           formats={"blend", "glb"}, keep_animation=False, recenter=True)
        assets_dir = Workspace(tmp_path / "ws").assets_dir("bots")
        assert (assets_dir / "hero-bot.blend").is_file() and (assets_dir / "hero-bot.blend.json").is_file()
        assert "Choose at least one format" in c.post(f"{base}/runs/{run_id}/save-asset",
                                                      data={"target": "object:Robot"}).text

        # reuse in a new Blender shot: the description and note come along
        page = c.post("/p/bots/shots").text
        sid2 = re.search(r"/p/bots/shots/(\w{8})/code/generate", page).group(1)
        assert "hero-bot.blend" in page and "hero-bot.blend.json" not in page
        c.post(f"/p/bots/shots/{sid2}/assets/attach", data={"file": "hero-bot.blend"})
        preview = c.get(f"/p/bots/shots/{sid2}/preview").text
        assert "`hero_bot` (hero-bot.blend; Blender file, 12 object(s)" in preview and "the hero robot" in preview
        assert "libraries.load" in preview and "Organise the scene" in preview

        # .blend cannot be used by Three.js shots; the .glb can
        page = c.post("/p/bots/shots").text
        sid3 = re.search(r"/p/bots/shots/(\w{8})/code/generate", page).group(1)
        c.post(f"/p/bots/shots/{sid3}", data={"title": "T", "prompt": "x", "engine": "threejs"})
        c.post(f"/p/bots/shots/{sid3}/assets/attach", data={"file": "hero-bot.blend"})
        c.post(f"/p/bots/shots/{sid3}/assets/attach", data={"file": "hero-bot.glb"})
        preview = c.get(f"/p/bots/shots/{sid3}/preview").text
        assert ".blend files only work in Blender shots" in preview and "Y-up" in preview

        # older takes without an object list get a scan button
        (Workspace(tmp_path / "ws").run_dir("bots", sid, run_id) / "objects.json").unlink()
        assert "Find objects to save" in c.get(f"{base}/runs").text
        assert "Robot · 12 parts" in c.post(f"{base}/runs/{run_id}/scan-objects").text


def test_upload_background_video_to_blender_shot(tmp_path):
    from kwarai_video.models import AssetRole, Engine, Shot
    from kwarai_video.store import Workspace

    from .conftest import make_video

    plate = make_video(tmp_path / "plate.mp4", seconds=1)
    with make_client(tmp_path) as c:
        ws = Workspace(tmp_path / "ws")
        project = ws.create_project("Comp")
        project.shots.append(Shot(engine=Engine.BLENDER, prompt="a cube"))
        ws.save(project)
        base = f"/p/{project.slug}/shots/{project.shots[0].id}"
        with open(plate, "rb") as fh:
            r = c.post(f"{base}/assets/upload", files={"files": ("plate.mp4", fh, "video/mp4")}, data={"role": ""})
        assert r.status_code == 200
        (asset,) = ws.load(project.slug).shots[0].assets
        assert asset.role == AssetRole.BACKGROUND and asset.info.startswith("video 640x360 px")
        page = c.get(base).text
        assert "<video src=" in page and "Background video (render over it)" in page and "composited" in page
