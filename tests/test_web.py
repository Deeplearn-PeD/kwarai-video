import json
import re
import threading
import time

import httpx
import respx
from fastapi.testclient import TestClient

from kwarai_video.config import Settings
from kwarai_video.seedance import SeedanceClient
from kwarai_video.web.app import create_app, split_into_shots

from .conftest import make_image
from .fake_ark import BASE, VIDEO_URL, FakeArk


def make_client(tmp_path, **settings_kw):
    settings = Settings(_env_file=None, ark_api_key="key", ark_base_url=BASE, kwarai_workspace=tmp_path / "ws",
                        poll_interval=0.01, **settings_kw)
    return TestClient(create_app(settings, SeedanceClient("key", BASE)))


def wait_until(predicate, timeout=6, what="condition"):
    for _ in range(int(timeout / 0.02)):
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def read_sse(client, url, until):
    """Server-sent events of `url` until `until(events)` holds (the stream itself stays open)."""
    events = []
    with client.stream("GET", url) as resp:
        assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
        event = None
        for line in resp.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: ") and event:
                events.append((event, line[6:]))
                event = None
                if until(events):
                    break
    return events


def stream_in_thread(client, url, until):
    """`read_sse` with a time limit, so a stream that never delivers fails the test instead of hanging it."""
    result = {}
    worker = threading.Thread(target=lambda: result.update(events=read_sse(client, url, until)), daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the event stream delivered nothing"
    return result["events"]


def first_shot_id(page, slug):
    return search1(rf"/p/{slug}/shots/(\w{{8}})\"", page).group(1)


def search1(pattern, text):
    """`re.search` that fails the test instead of returning None."""
    found = re.search(pattern, text)
    assert found, f"{pattern!r} not found"
    return found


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
            r = c.post(f"/p/{slug}/shots/{sid}/media/upload",
                       files={"files": ("seed.png", img.read_bytes(), "image/png")})
            assert "Image 1" in r.text

            preview = c.get(f"/p/{slug}/shots/{sid}/preview").text
            assert "Ready to generate" in preview and "first_frame" in preview

            bad = c.post(f"/p/{slug}/shots/{sid}",
                         data={"title": "Intro", "prompt": "x", "mode": "first_frame",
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
        sid = search1(r"/p/cubes/shots/(\w{8})/code/generate", page).group(1)
        assert "Scene code" in page and "Seed media" not in page

        c.post(f"/p/cubes/shots/{sid}", data={"title": "Cube", "prompt": "a cube spinning", "engine": "threejs",
                                              "render_fps": "", "auto_repair_present": "1", "auto_repair": "on"})
        preview = c.get(f"/p/cubes/shots/{sid}/preview").text
        assert "LLM prompt" in preview and "neon on black" in preview and "LLM will write it" in preview

        r = c.post(f"/p/cubes/shots/{sid}/code/generate", data={"feedback": "make it pink"})  # no code yet
        assert "Code generation started" in r.text
        wait_until(lambda: "rotation.y" in c.get(f"/p/cubes/shots/{sid}/code/raw").text, what="the generated code")
        r = c.post(f"/p/cubes/shots/{sid}/code/generate", data={"feedback": "spin around z"})
        assert "Code revision started" in r.text
        wait_until(lambda: "rotation.z" in c.get(f"/p/cubes/shots/{sid}/code/raw").text, what="the revised code")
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
        wait_until(lambda: "selected take" in c.get(f"/p/cubes/shots/{sid}/runs").text, what="the render")
        runs = c.get(f"/p/cubes/shots/{sid}/runs").text
        assert "threejs · 854×480 · 4 fps" in runs and "render log" in runs
        assert "rotation.x" in renderer.rendered[0]

        dup = c.post(f"/p/cubes/shots/{sid}/duplicate").text
        new_sid = search1(r"/p/cubes/shots/(\w{8})/code/generate", dup).group(1)
        assert "rotation.x" in c.get(f"/p/cubes/shots/{new_sid}/code/raw").text


def test_scene_assets_flow(tmp_path):
    from kwarai_video.models import Engine

    from .fakes import GOOD_JS, FakeRenderer, make_codegen, make_glb, make_wav

    gen, _llm = make_codegen()
    settings = Settings(_env_file=None, kwarai_workspace=tmp_path / "ws")
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen, renderers={Engine.THREEJS: FakeRenderer()})
    glb = make_glb(tmp_path / "Hero Robot.glb", scale=2).read_bytes()
    png = make_image(tmp_path / "sketch.png").read_bytes()
    wav = make_wav(tmp_path / "beat.wav").read_bytes()
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Robots"})
        c.post("/p/robots/defaults", data={"default_engine": "threejs"})
        page = c.post("/p/robots/shots").text
        sid = search1(r"/p/robots/shots/(\w{8})/code/generate", page).group(1)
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
        sid2 = next(s for s in re.findall(r"/p/robots/shots/(\w{8})/code/generate", page))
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
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen,
                     renderers={Engine.BLENDER: FakeRenderer(Engine.BLENDER)})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Ed"})
        c.post("/p/ed/defaults", data={"default_engine": "blender"})
        page = c.post("/p/ed/shots").text
        sid = search1(r"/p/ed/shots/(\w{8})/code/generate", page).group(1)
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
        cfg = json.loads(search1(r"data-config='([^']*)'", page).group(1).replace("&#34;", '"'))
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
        sid = search1(r"/p/v/shots/(\w{8})/code/generate", page).group(1)
        base = f"/p/v/shots/{sid}"
        empty = c.get(f"{base}/code/version").json()["version"]
        assert f'value="{empty}" id="code-version"' in c.get(base).text and 'id="code-initial"' in c.get(base).text

        # the code changes elsewhere (e.g. the LLM) while a page still holds the empty version
        v1 = c.post(f"{base}/code", data={"code": GOOD_JS, "version": empty},
                    headers={"X-Fetch": "1"}).json()["version"]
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
        run_id = search1(rf"{base}/runs/([\w-]+)/restore-code", runs).group(1)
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
        sid = search1(r"/p/bots/shots/(\w{8})/code/generate", page).group(1)
        base = f"/p/bots/shots/{sid}"
        c.post(base, data={"title": "Hello", "prompt": "robot waves", "engine": "blender"})
        c.post(f"{base}/code", data={"code": GOOD_PY})
        c.post(f"{base}/generate")
        for _ in range(200):
            runs = c.get(f"{base}/runs").text
            if "Save as asset" in runs:
                break
            time.sleep(0.02)
        run_id = search1(rf"{base}/runs/([\w-]+)/save-asset", runs).group(1)
        assert "Robot · 12 parts · 1.0 × 0.8 × 2.0 · animated" in runs

        r = c.post(f"{base}/runs/{run_id}/save-asset", data={
            "target": "object:Robot", "asset_name": "Hero Bot", "formats": ["blend", "glb"],
            "recenter": "on", "note": "the hero robot"})
        toast = json.loads(r.headers["hx-trigger"])["kw-toast"]["toasts"][0]  # success is announced as a toast
        assert "Saved hero-bot.blend and hero-bot.glb to the project's assets" in toast["text"]
        assert blender.exports[-1] == {"kind": "object", "name": "Robot", "asset_name": "hero_bot",
                                       "formats": {"blend", "glb"}, "keep_animation": False, "recenter": True}
        assets_dir = Workspace(tmp_path / "ws").assets_dir("bots")
        assert (assets_dir / "hero-bot.blend").is_file() and (assets_dir / "hero-bot.blend.json").is_file()
        assert "Choose at least one format" in c.post(f"{base}/runs/{run_id}/save-asset",
                                                      data={"target": "object:Robot"}).text

        # reuse in a new Blender shot: the description and note come along
        page = c.post("/p/bots/shots").text
        sid2 = search1(r"/p/bots/shots/(\w{8})/code/generate", page).group(1)
        assert "hero-bot.blend" in page and "hero-bot.blend.json" not in page
        c.post(f"/p/bots/shots/{sid2}/assets/attach", data={"file": "hero-bot.blend"})
        preview = c.get(f"/p/bots/shots/{sid2}/preview").text
        assert "`hero_bot` (hero-bot.blend; Blender file, 12 object(s)" in preview and "the hero robot" in preview
        assert "libraries.load" in preview and "Organise the scene" in preview

        # .blend cannot be used by Three.js shots; the .glb can
        page = c.post("/p/bots/shots").text
        sid3 = search1(r"/p/bots/shots/(\w{8})/code/generate", page).group(1)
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


# ----- behaviour added on top of the original flows --------------------------------------------------
def test_unknown_and_malformed_ids_are_not_found(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        FakeArk(router)
        with make_client(tmp_path) as c:
            c.post("/projects", data={"name": "A"})
            page = c.post("/p/a/shots").text
            sid = first_shot_id(page, "a")
            base = f"/p/a/shots/{sid}"
            assert c.post("/p/a/shots/nope0000/move", data={"direction": "up"}).status_code == 404
            assert c.post(f"{base}/runs/nope/delete").status_code == 404
            assert c.post(f"{base}/runs/nope/cancel").status_code == 404
            assert c.post("/p/a/shots/nope0000/generate").status_code == 404
            assert c.get("/p/elsewhere%2F..%2Fx").status_code == 404
            # `..` as a path id used to empty the project folder
            assert c.post("/p/a/shots/%2e%2e/delete").status_code == 404
            assert c.get("/p/a").status_code == 200
            deleted = c.post(f"/p/a/shots/{sid}/delete")
            assert deleted.status_code == 200 and "Deleted shot" in deleted.text


def test_hand_edited_yaml_mistakes_are_visible(tmp_path):
    from kwarai_video.store import Workspace

    with make_client(tmp_path) as c:
        c.post("/projects", data={"name": "Good"})
        c.post("/projects", data={"name": "Broken"})
        path = Workspace(tmp_path / "ws").project_dir("broken") / "project.yaml"
        path.write_text("name: Broken\ndefault_params: {duration: 99}\n")
        index = c.get("/").text
        assert "Good" in index and "Needs fixing" in index and "default_params" in index and "broken" in index
        broken = c.get("/p/broken")
        assert broken.status_code == 409 and "project.yaml" in broken.text and "4 and 15" in broken.text
        path.write_text("name: Broken\nshots: [{title: x\n")
        assert c.get("/p/broken").status_code == 409 and "YAML syntax error" in c.get("/p/broken").text
        assert "YAML syntax error" in c.get("/").text
        deleted = c.post("/p/broken/delete")  # a broken project can still be cleaned out
        assert deleted.status_code == 200 and "Deleted project broken" in deleted.text
        assert "Needs fixing" not in c.get("/").text


def test_unknown_keys_of_a_shot_are_reported_and_kept(tmp_path):
    from kwarai_video.store import Workspace

    ws = Workspace(tmp_path / "ws")
    with make_client(tmp_path) as c:
        c.post("/projects", data={"name": "D"})
        page = c.post("/p/d/shots").text
        sid = first_shot_id(page, "d")
        with ws.edit("d") as project:
            shot, extras = project.shot(sid), project.model_extra
            assert shot.model_extra is not None and extras is not None
            shot.model_extra["shotz_note"] = "keep me"
            extras["shotz"] = 1
        assert "does not know" in c.get(f"/p/d/shots/{sid}").text and "shotz_note" in c.get(f"/p/d/shots/{sid}").text
        assert "shotz" in c.get("/p/d").text
        c.post(f"/p/d/shots/{sid}", data={"title": "Renamed", "prompt": "x"})
        assert 'shotz_note: keep me' in (ws.project_dir("d") / "project.yaml").read_text()


def test_generate_saves_the_form_first_and_refuses_a_second_run(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        ark = FakeArk(router, script=("running", "running", "running", "succeeded"))
        with make_client(tmp_path) as c:
            c.post("/projects", data={"name": "A"})
            sid = first_shot_id(c.post("/p/a/shots").text, "a")
            base = f"/p/a/shots/{sid}"
            page = c.get(base).text
            rev = search1(r'name="rev" value="(\w+)"', page).group(1)
            runs = c.post(f"{base}/generate", data={"title": "Harbour", "prompt": "a lighthouse", "rev": rev})
            assert "Cannot generate" not in runs.text and "Generating started" in runs.headers.get("hx-trigger", "")
            assert "Harbour" in c.get(base).text and "a lighthouse" in c.get(base).text
            # The form was saved over htmx, so the page is told the shot's new `rev`: the next save from that
            # page must go through, while the old page (before Generate) is still recognised as stale.
            new_rev = json.loads(runs.headers["hx-trigger"])["kw-rev"]["rev"]
            saved = c.post(base, data={"title": "Harbour", "prompt": "a lighthouse", "rev": new_rev})
            assert "changed elsewhere" not in saved.text and "Shot saved" in saved.text
            stale = c.post(base, data={"title": "Harbour", "prompt": "a lighthouse", "rev": rev})
            assert "changed elsewhere" in stale.text
            again = c.post(f"{base}/generate")
            assert "already in progress" in again.headers.get("hx-trigger", "")
            wait_until(lambda: len(ark.created) == 4 or "selected take" in c.get(f"{base}/runs").text)
            assert len(ark.created) == 1


def test_stale_shot_form_is_refused(tmp_path):
    with make_client(tmp_path) as c:
        c.post("/projects", data={"name": "A"})
        sid = first_shot_id(c.post("/p/a/shots").text, "a")
        base = f"/p/a/shots/{sid}"
        rev = search1(r'name="rev" value="(\w+)"', c.get(base).text).group(1)
        c.post(base, data={"title": "First tab", "prompt": "p1"})  # another tab saved meanwhile
        stale = c.post(base, data={"title": "Second tab", "prompt": "p2", "rev": rev})
        assert "changed elsewhere" in stale.text and "Second tab" not in c.get(base).text
        runs = c.post(f"{base}/generate", data={"title": "Third", "prompt": "p3", "rev": rev})
        assert "changed elsewhere" in runs.text and "Third" not in c.get(base).text
        assert c.post(base, data={"title": "Fresh", "prompt": "p", "rev": "unknown-is-ignored"}).status_code == 200


def test_project_forms_refuse_a_stale_page(tmp_path):
    with make_client(tmp_path) as c:
        c.post("/projects", data={"name": "A"})
        page = c.get("/p/a").text
        rev = search1(r'name="rev" value="(\w+)"', page).group(1)
        c.post("/p/a/meta", data={"name": "B", "script": ""})
        stale = c.post("/p/a/meta", data={"name": "C", "script": "", "rev": rev})
        assert "changed elsewhere" in stale.text and ws_name(tmp_path) == "B"
        stale = c.post("/p/a/defaults", data={"default_engine": "blender", "rev": rev})
        assert "changed elsewhere" in stale.text


def ws_name(tmp_path):
    from kwarai_video.store import Workspace

    return Workspace(tmp_path / "ws").load("a").name


def test_deleted_things_go_to_the_trash_and_can_be_undone(tmp_path):
    from kwarai_video.store import Workspace

    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        FakeArk(router)
        with make_client(tmp_path) as c:
            ws = Workspace(tmp_path / "ws")
            c.post("/projects", data={"name": "Film"})
            sid = first_shot_id(c.post("/p/film/shots").text, "film")
            base = f"/p/film/shots/{sid}"
            c.post(base, data={"title": "Moon", "prompt": "a fox"})
            c.post(f"{base}/generate")
            wait_until(lambda: "selected take" in c.get(f"{base}/runs").text, what="the take")
            run_id = search1(rf"{base}/runs/([\w-]+)/delete", c.get(f"{base}/runs").text).group(1)

            deleted = c.post(f"{base}/runs/{run_id}/delete")
            assert "No takes yet" in deleted.text
            toast = json.loads(deleted.headers["hx-trigger"])["kw-toast"]["toasts"][0]  # announced by header
            assert toast["action"] is not None
            assert toast["text"] == f"Deleted take {run_id}" and toast["action"]["label"] == "Undo"
            restored = c.post(toast["action"]["url"])
            assert "Restored take" in restored.text and run_id in c.get(f"{base}/runs").text
            assert ws.load("film").shot(sid).selected_run == run_id

            page = c.post(f"/p/film/shots/{sid}/delete").text
            undo = search1(r'action="(/p/film/trash/[\w-]+/restore)"', page)
            assert undo and "Deleted shot Moon" in page and "No shots yet" in page
            assert not (ws.renders_dir("film") / sid).exists()
            c.post(undo.group(1))
            assert [s.title for s in ws.load("film").shots] == ["Moon"]
            assert run_id in c.get(f"{base}/runs").text
            assert ws.list_trash("film") == []
            c.post(f"/p/film/shots/{sid}/delete")
            trash = c.get("/p/film").text
            assert "Trash" in trash and "shot" in trash
            assert c.post("/p/film/trash/empty").status_code == 200 and ws.list_trash("film") == []

            page = c.post("/p/film/delete").text
            undo = search1(r'action="(/trash/[\w-]+/restore)"', page)
            assert undo and "Deleted project Film" in page and 'href="/p/film"' not in page
            restored = c.post(undo.group(1))  # lands on the restored project's page
            assert "<h2>Film</h2>" in restored.text and "Restored project Film" in restored.text
            assert ws.list_trash() == []


def test_failed_download_can_be_retried_from_the_takes_panel(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        FakeArk(router)
        router.get(VIDEO_URL).mock(return_value=httpx.Response(503))
        with make_client(tmp_path, download_retries=0) as c:
            c.post("/projects", data={"name": "A"})
            sid = first_shot_id(c.post("/p/a/shots").text, "a")
            base = f"/p/a/shots/{sid}"
            c.post(base, data={"title": "Fox", "prompt": "a fox"})
            c.post(f"{base}/generate")
            wait_until(lambda: "Retry download" in c.get(f"{base}/runs").text, what="the failed download")
            router.get(VIDEO_URL).mock(return_value=httpx.Response(200, content=b"MP4DATA"))
            assert c.post(f"{base}/runs/nope/retry-download").status_code == 404
            run_id = search1(rf"{base}/runs/([\w-]+)/retry-download", c.get(f"{base}/runs").text).group(1)
            c.post(f"{base}/runs/{run_id}/retry-download")
            wait_until(lambda: "selected take" in c.get(f"{base}/runs").text, what="the retried download")


def test_flash_messages_are_toasts_not_url_parameters(tmp_path):
    with make_client(tmp_path) as c:
        r = c.post("/projects", data={"name": "A"})
        assert "msg=" not in str(r.url) and "Created project A" in r.text and 'class="toast ok"' in r.text
        assert 'class="toast' not in c.get("/").text  # shown once


def test_run_progress_and_status_bar(tmp_path):
    from kwarai_video.models import Engine

    from .fakes import GOOD_JS, FakeRenderer, fenced, make_codegen

    app = create_app(Settings(_env_file=None, kwarai_workspace=tmp_path / "ws", poll_interval=0.01),
                     SeedanceClient("", BASE), codegen=make_codegen(fenced(GOOD_JS))[0],
                     renderers={Engine.THREEJS: FakeRenderer()})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Cubes"})
        c.post("/p/cubes/defaults", data={"default_engine": "threejs", "render_duration": "1", "render_fps": "4"})
        sid = first_shot_id(c.post("/p/cubes/shots").text, "cubes")
        base = f"/p/cubes/shots/{sid}"
        c.post(base, data={"title": "Cube", "prompt": "a cube", "engine": "threejs"})
        c.post(f"{base}/generate")
        wait_until(lambda: "selected take" in c.get(f"{base}/runs").text, what="the render")
        run_id = search1(rf"{base}/runs/([\w-]+)/delete", c.get(f"{base}/runs").text).group(1)
        log = c.get(f"{base}/runs/{run_id}/log").text
        assert "frame 4 of 4" in log and 'aria-valuenow="100"' in log and "fake render" in log
        assert "in 100 · out 50 tokens" in c.get(f"{base}/runs").text  # LLM usage of the take
        status = c.get("/status").text
        assert "ffmpeg" in status and "running" not in status


def test_status_bar_lists_runs_in_progress(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        FakeArk(router, script=("running",) * 50 + ("succeeded",))
        with make_client(tmp_path) as c:
            c.post("/projects", data={"name": "A"})
            sid = first_shot_id(c.post("/p/a/shots").text, "a")
            base = f"/p/a/shots/{sid}"
            c.post(base, data={"title": "Fox", "prompt": "a fox"})
            c.post(f"{base}/generate")
            wait_until(lambda: "1 running" in c.get("/status").text, what="the run to start")
            status = c.get("/status").text
            assert f'href="/p/a/shots/{sid}"' in status and "Fox" in status
            page = c.get("/").text
            assert 'id="status"' in page and "every 10s" in page


def test_run_events_are_streamed_to_the_page(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        FakeArk(router)
        with make_client(tmp_path) as c:
            c.post("/projects", data={"name": "A"})
            sid = first_shot_id(c.post("/p/a/shots").text, "a")
            base = f"/p/a/shots/{sid}"
            c.post(base, data={"title": "Fox", "prompt": "a fox"})
            page = c.get(base).text
            assert f'sse-connect="/p/a/shots/{sid}/events"' in page
            assert 'hx-trigger="load, sse:runs, every 20s"' in page and 'hx-include="#shot-form"' in page
            threading.Timer(0.3, lambda: c.post(f"{base}/generate")).start()
            events = stream_in_thread(c, f"{base}/events", lambda ev: any("succeeded" in d for _, d in ev))
            statuses = [json.loads(d)["status"] for _, d in events]
            assert statuses[0] == "submitting" and statuses[-1] == "succeeded" and "downloading" in statuses
            assert all(e == "runs" for e, _ in events)


def test_shots_and_media_can_be_reordered(tmp_path):
    with make_client(tmp_path) as c:
        c.post("/projects", data={"name": "A"})
        page = c.post("/p/a/split", data={"script": "## One\nfirst\n\n## Two\nsecond"}).text
        ids = re.findall(r'data-shot-id="(\w{8})"', page)
        assert len(ids) == 2 and "data-sortable" in page and "shots/order" in page
        r = c.post("/p/a/shots/order", data={"order": f"{ids[1]},{ids[0]}"}, headers={"X-Fetch": "1"})
        assert r.json() == {"ok": True}
        assert [s.title for s in shots_of(tmp_path)] == ["Two", "One"]
        assert c.post("/p/a/shots/order", data={"order": ids[0]}).status_code == 400
        assert c.post("/p/a/shots/order", data={"order": "x,y"}).status_code == 400
        base = f"/p/a/shots/{ids[1]}"
        img = make_image(tmp_path / "seed.png")
        c.post(f"{base}/media/upload", files=[("files", ("a.png", img.read_bytes(), "image/png")),
                                               ("files", ("b.png", img.read_bytes(), "image/png"))])
        page = c.get(base).text
        media = re.findall(r'data-media-id="(\w{8})"', page)
        assert len(media) == 2 and "media/order" in page
        c.post(f"{base}/media/order", data={"order": f"{media[1]},{media[0]}"}, headers={"X-Fetch": "1"})
        page = c.get(base).text
        assert re.findall(r'data-media-id="(\w{8})"', page) == [media[1], media[0]]


def shots_of(tmp_path):
    from kwarai_video.store import Workspace

    return Workspace(tmp_path / "ws").load("a").shots


def test_code_job_runs_in_the_background_and_streams(tmp_path):
    from kwarai_video.models import Engine

    from .fakes import GOOD_JS, FakeRenderer, Stream, fenced, make_codegen

    reply = fenced(GOOD_JS, note="A cube spins.")
    gen, _llm = make_codegen(Stream(reply[:30], reply[30:]), Stream(*(["x"] * 50), pause=0.05))
    settings = Settings(_env_file=None, kwarai_workspace=tmp_path / "ws")
    app = create_app(settings, SeedanceClient("", BASE), codegen=gen, renderers={Engine.THREEJS: FakeRenderer()})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Cubes"})
        c.post("/p/cubes/defaults", data={"default_engine": "threejs"})
        sid = first_shot_id(c.post("/p/cubes/shots").text, "cubes")
        base = f"/p/cubes/shots/{sid}"
        c.post(base, data={"title": "Cube", "prompt": "a cube", "engine": "threejs"})
        page = c.get(base).text
        assert 'id="llm"' in page and "Ask the LLM" in page and "runs in the background" in page.lower()

        r = c.post(f"{base}/code/generate", data={"feedback": "make it pink"}, headers={"X-Fetch": "1"})
        assert r.status_code == 202 and r.json()["job"]["state"] == "running"
        job_id = r.json()["job"]["id"]
        events = stream_in_thread(c, f"{base}/code/jobs/{job_id}/events", lambda ev: ev[-1][0] in ("done", "error"))
        assert events[0][0] == "state" and events[-1][0] == "done"
        # The state event carries whatever had arrived before the listener connected; deltas carry the rest.
        streamed = json.loads(events[0][1])["text"] + "".join(json.loads(d)["text"] for e, d in events if e == "delta")
        assert streamed == reply
        assert json.loads(events[-1][1])["explanation"] == "A cube spins."
        assert ws_code(tmp_path, sid) == GOOD_JS.strip()
        assert c.get(f"{base}/code/jobs/{job_id}/events").status_code == 200  # a finished job replays its outcome
        assert c.get(f"{base}/code/jobs/nope/events").status_code == 404
        # reloading the page while a job runs re-attaches the editor to it
        r = c.post(f"{base}/code/generate", data={"feedback": "again"}, headers={"X-Fetch": "1"})
        running = r.json()["job"]["id"]
        page = c.get(base).text
        assert f'data-job="{running}"' in page and "The LLM is working" in page
        busy = c.post(f"{base}/code/generate", data={"feedback": "x"}, headers={"X-Fetch": "1"})
        assert busy.status_code == 409 and "already writing" in busy.json()["error"]
        assert c.post(f"{base}/code/jobs/{running}/cancel", headers={"X-Fetch": "1"}).json()["ok"] is True
        events = stream_in_thread(c, f"{base}/code/jobs/{running}/events", lambda ev: ev[-1][0] in ("done", "error"))
        assert events[-1][0] == "error" and json.loads(events[-1][1])["state"] == "cancelled"


def ws_code(tmp_path, sid):
    from kwarai_video.store import Workspace

    return Workspace(tmp_path / "ws").read_scene("cubes", Workspace(tmp_path / "ws").load("cubes").shot(sid)).strip()


def test_blender_shot_gets_a_still_preview(tmp_path):
    from kwarai_video.models import Engine

    from .fakes import GOOD_PY, FakeBlenderRenderer, make_codegen

    with TestClient(create_app(Settings(_env_file=None, kwarai_workspace=tmp_path / "ws"), SeedanceClient("", BASE),
                               codegen=make_codegen()[0],
                               renderers={Engine.BLENDER: FakeBlenderRenderer()})) as c:
        c.post("/projects", data={"name": "Bot"})
        c.post("/p/bot/defaults", data={"default_engine": "blender"})
        sid = first_shot_id(c.post("/p/bot/shots").text, "bot")
        base = f"/p/bot/shots/{sid}"
        page = c.get(base).text
        assert "Preview frame" in page and 'id="preview-go"' in page and "threejs/live" not in page
        assert "No code yet" in c.post(f"{base}/code/preview-frame").text
        c.post(f"{base}/code", data={"code": GOOD_PY})
        r = c.post(f"{base}/code/preview-frame", data={"frame": "2"})
        assert "preview.png?v=" in r.text and "Frame 2 at half resolution" in r.text
        image = search1(r'src="(/files/bot/renders/[\w-]+/preview\.png[^"]*)"', r.text).group(1)
        assert c.get(image).status_code == 200 and c.get(image).headers["content-type"] == "image/png"


def test_vendored_assets_are_served_offline(tmp_path):
    with make_client(tmp_path) as c:
        page = c.get("/").text
        for asset in ("/static/vendor/htmx.min.js", "/static/vendor/sse.min.js", "/static/vendor/idiomorph.min.js",
                      "/static/vendor/pico.min.css", "/static/app.js"):
            assert asset in page, asset
        assert "cdn.jsdelivr.net" not in page and "kwarai-theme" in page and "drag-handle" not in page
        for asset in ("/static/vendor/htmx.min.js", "/static/vendor/sse.min.js", "/static/vendor/idiomorph.min.js",
                      "/static/vendor/idiomorph-htmx.js", "/static/vendor/pico.min.css",
                      "/static/vendor/Sortable.min.js"):
            assert c.get(asset).status_code == 200, asset


def test_preview_checks_the_form_as_it_is_being_edited(tmp_path):
    """The live preview receives the form with each refresh and validates a copy of the shot; nothing is saved."""
    from kwarai_video.models import Engine
    from kwarai_video.store import Workspace

    from .fakes import FakeRenderer, make_codegen

    app = create_app(Settings(_env_file=None, kwarai_workspace=tmp_path / "ws"), SeedanceClient("", BASE),
                     codegen=make_codegen()[0], renderers={Engine.THREEJS: FakeRenderer()})
    with TestClient(app) as c:
        c.post("/projects", data={"name": "Cubes"})
        c.post("/p/cubes/defaults", data={"default_engine": "threejs"})
        sid = first_shot_id(c.post("/p/cubes/shots").text, "cubes")
        base = f"/p/cubes/shots/{sid}"
        page = c.get(base).text
        assert 'hx-include="#shot-form"' in page and "input delay:600ms from:#shot-form" in page
        assert "No scene code and no prompt" in c.get(f"{base}/preview").text
        typed = c.get(f"{base}/preview",
                      params={"title": "Cube", "prompt": "a spinning cube", "engine": "threejs"}).text
        assert "No scene code and no prompt" not in typed and "LLM will write it" in typed
        assert "a spinning cube" in typed  # the LLM prompt preview follows the typed prompt too
        assert "No scene code and no prompt" in c.get(f"{base}/preview").text  # nothing was saved by the preview
        assert Workspace(tmp_path / "ws").load("cubes").shot(sid).prompt == ""
