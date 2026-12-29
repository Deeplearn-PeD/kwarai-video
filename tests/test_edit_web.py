"""The editing page and its routes: transcribing, cuts, subtitles, images and rendering, through HTTP."""

import re
from pathlib import Path

import respx
from fastapi.testclient import TestClient

from kwarai_video.config import Settings
from kwarai_video.models import Engine
from kwarai_video.seedance import SeedanceClient
from kwarai_video.web.app import create_app

from .conftest import make_film, make_image, needs_ffmpeg
from .fake_ark import BASE
from .fakes import FakeImageMaker, FakeRenderer, FakeTranscriber, make_codegen
from .test_edit_services import PNG_BYTES, REPLY
from .test_web import search1, stream_in_thread, wait_until

SPEECH = ((1.0, 4.0), (6.0, 9.0))


def make_edit_client(tmp_path, transcriber=None, image_maker=None, llm_replies=(), **settings_kw):
    settings = Settings(
        _env_file=None,
        ark_api_key="key",
        ark_base_url=BASE,
        kwarai_workspace=tmp_path / "ws",
        poll_interval=0.01,
        **settings_kw,
    )
    gen, _ = make_codegen(*llm_replies)
    client = TestClient(
        create_app(
            settings,
            SeedanceClient("key", BASE),
            codegen=gen,
            renderers={Engine.THREEJS: FakeRenderer()},
            transcriber=transcriber or FakeTranscriber(),
            image_maker=image_maker or FakeImageMaker(),
        )
    )
    return client  # the LLM the app uses is `client.app.state.codegen.llm`


def workspace_of(client) -> Path:
    return Path(search1(r"Workspace: <code>([^<]+)</code>", client.get("/").text)[1])


def llm_calls(client) -> list:
    """The requests the app's LLM received."""
    return client.app.state.codegen.llm.calls


def film_of(client, slug, speech=SPEECH) -> None:
    """A stitched film for the project, where the app keeps its workspace."""
    make_film(workspace_of(client) / slug / "exports" / "final.mp4", speech=speech)


def rev_of(page) -> str:
    return search1(r'name="rev" value="([0-9a-f]+)"', page)[1]


def row_of(page, marker: str) -> str:
    """The table row containing `marker`."""
    return next(row for row in re.findall(r"<tr[^>]*>.*?</tr>", page, re.S) if marker in row)


def edit_page(client, slug) -> str:
    response = client.get(f"/p/{slug}/edit")
    assert response.status_code == 200
    return response.text


def job_id_of(page) -> str:
    return search1(r'data-job-events="/p/[\w-]+/edit/jobs/(\w+)/events"', page)[1]


def test_the_edit_page_needs_a_film_and_the_status_bar_lists_the_engines(tmp_path):
    with make_edit_client(tmp_path, transcriber=FakeTranscriber(available=False, reason="no model here")) as c:
        c.post("/projects", data={"name": "My Film"})
        page = c.get("/p/my-film/edit").text
        assert "Stitch it first" in page and "Transcribe the audio" not in page
        status = c.get("/status").text
        assert "Speech to text" in status and "no model here" in status and "fake image maker" in status
        project = c.get("/p/my-film").text
        assert "Edit the film" not in project  # nothing to edit yet: the Export section has no link
        assert c.get("/p/no-such/edit").status_code == 404


def test_a_broken_edit_file_is_reported(tmp_path):
    with make_edit_client(tmp_path) as c:
        c.post("/projects", data={"name": "My Film"})
        film_of(c, "my-film")
        page = edit_page(c, "my-film")
        (workspace_of(c) / "my-film" / "edit").mkdir()
        (workspace_of(c) / "my-film" / "edit" / "edit.yaml").write_text("cuts: [oops")
        response = c.get("/p/my-film/edit")
        assert response.status_code == 409 and "cannot be read" in response.text
        assert "Transcribe the audio" in page and "Suggest where images would help" in page
        assert 'id="edit-player"' in page and "2. Silence" in page and "5. Render" in page


@needs_ffmpeg
def test_transcribing_then_cutting_subtitling_and_rendering_through_the_page(tmp_path):
    with make_edit_client(tmp_path) as c:
        c.post("/projects", data={"name": "My Film"})
        film_of(c, "my-film")
        assert "Transcription started" in c.post("/p/my-film/edit/transcribe", data={"language": "en"}).text
        wait_until(lambda: "2 segments" in edit_page(c, "my-film"))
        page = edit_page(c, "my-film")
        assert "fake fake-1" in page and "A lighthouse stands on the cliff." in page
        assert "3 cut(s): 0:03.9 removed" in page and page.count('class="cut ') == 3
        assert "subtitles of the original (.srt)" in page and page.count('class="cue ') >= 2
        assert "edited length <strong>0:06.1</strong>" in page
        srt = c.get("/p/my-film/edit/transcript.srt")
        assert srt.headers["content-type"].startswith("application/x-subrip") and "Waves crash below." in srt.text

        # ----- cuts: untick the first, add one by hand, remove it again, refuse a stale form
        cut_ids = re.findall(r'name="cut_(\w+)_present"', page)
        rev = rev_of(page)
        data = {f"cut_{cid}_present": "" for cid in cut_ids}
        data.update({f"cut_{cid}": "on" for cid in cut_ids[1:]})
        data.update(
            {
                f"cut_{cid}_start": v
                for cid, v in zip(cut_ids, re.findall(r'name="cut_\w+_start" value="([\d.]+)"', page), strict=True)
            }
        )
        data.update(
            {
                f"cut_{cid}_end": v
                for cid, v in zip(cut_ids, re.findall(r'name="cut_\w+_end" value="([\d.]+)"', page), strict=True)
            }
        )
        data.update({"rev": rev, "new_start": "0.4", "new_end": "0.5"})
        assert "Cuts saved" in c.post("/p/my-film/edit/cuts", data=data).text
        page = edit_page(c, "my-film")
        assert "4 cut(s): 0:03.5 removed" in page and "0:00.1 · manual" in page
        manual_id = search1(r'name="cut_(\w+)_present"', row_of(page, "manual"))[1]
        assert "Cut removed" in c.post(f"/p/my-film/edit/cuts/{manual_id}/delete").text
        page = edit_page(c, "my-film")
        stale = c.post("/p/my-film/edit/cuts", data={"rev": "stale", "new_start": "1", "new_end": "2"})
        assert "changed elsewhere" in stale.text
        bad = c.post("/p/my-film/edit/cuts", data={"rev": rev_of(page), "new_start": "5", "new_end": "3"})
        assert "must end after it starts" in bad.text
        assert len(re.findall(r'name="cut_(\w+)_present"', edit_page(c, "my-film"))) == 3

        # ----- subtitles: edit a text, add one, rebuild keeps the typed one
        page = edit_page(c, "my-film")
        cue_ids = re.findall(r'name="cue_(\w+)_present"', page)
        data = {f"cue_{cid}_present": "" for cid in cue_ids}
        data.update({f"cue_{cid}": "on" for cid in cue_ids})
        data.update(
            {
                f"cue_{cid}_text": t
                for cid, t in zip(cue_ids, ["A lighthouse, edited.", "Waves crash below."], strict=True)
            }
        )
        data.update({"rev": rev_of(page), "new_start": "0.1", "new_end": "0.5", "new_text": "Typed by hand"})
        assert "Subtitles saved" in c.post("/p/my-film/edit/cues", data=data).text
        page = edit_page(c, "my-film")
        assert "A lighthouse, edited." in page and "3 of 3 subtitles shown" in page
        assert (
            "Rebuilt 3 subtitles"
            in c.post(
                "/p/my-film/edit/cues/rebuild", data={"rev": rev_of(page), "max_chars": "84", "max_lines": "2"}
            ).text
        )
        page = edit_page(c, "my-film")
        assert "A lighthouse, edited." not in page and "Typed by hand" in page

        # ----- settings: a value that does not validate is refused; others are saved
        bad = c.post("/p/my-film/edit/settings", data={"rev": rev_of(page), "where": "silence", "min_silence": "abc"})
        assert "Input should be" in bad.text
        assert (
            "Settings saved"
            in c.post(
                "/p/my-film/edit/settings",
                data={"rev": rev_of(page), "where": "silence", "padding": "0.1", "min_silence": "1.5"},
            ).text
        )
        page = edit_page(c, "my-film")
        assert "3 cut(s)" in page and 'value="1.5"' in page  # saved, but the cuts are only replanned on detection

        # ----- "Save & detect" plans the cuts again with the new rules
        assert "Detecting silence" in c.post("/p/my-film/edit/silence", data={"rev": rev_of(page)}).text
        wait_until(lambda: "2 cut(s)" in edit_page(c, "my-film"))
        page = edit_page(c, "my-film")
        assert "2 cut(s): 0:04.0 removed" in page and "manual" not in page.split("Untick")[1].split("</table>")[0]

        # ----- render a preview, then the final cut
        assert "Rendering a preview started" in c.post("/p/my-film/edit/render", data={"quality": "preview"}).text
        wait_until(lambda: "download mp4" in edit_page(c, "my-film"))
        page = edit_page(c, "my-film")
        assert "preview · " in page and "edit_preview.mp4" in page and "ffmpeg log" in page
        assert c.get("/files/my-film/exports/edit_preview.mp4").status_code == 200
        assert c.get("/files/my-film/exports/edit_preview.srt").status_code == 200
        assert c.get("/files/my-film/exports/..%2Fproject.yaml").status_code in (404, 400)
        assert c.get("/files/my-film/edit/render/render.log").status_code == 200
        assert c.get("/p/my-film/edit").text.count("<video") == 2  # the original and the render
        assert c.post("/p/my-film/edit/render", data={"quality": "final"}).status_code == 200
        wait_until(lambda: "final_edited.mp4" in edit_page(c, "my-film"))
        assert c.get("/files/my-film/exports/final_edited.mp4").status_code == 200
        assert c.get("/files/my-film/exports/final_edited.vtt").status_code == 200
        page = edit_page(c, "my-film")
        assert "3 subtitles burned in" in page and "0 images" in page


@needs_ffmpeg
def test_images_suggested_generated_fetched_uploaded_and_accepted(tmp_path):
    with respx.mock(assert_all_called=False) as router:
        router.route(host="testserver").pass_through()
        with make_edit_client(tmp_path, llm_replies=[REPLY, REPLY]) as c:
            c.post("/projects", data={"name": "My Film"})
            film_of(c, "my-film")
            assert "Transcribe the film first" in c.post("/p/my-film/edit/suggest", data={"instructions": ""}).text
            c.post("/p/my-film/edit/transcribe", data={"language": "en"})
            wait_until(lambda: "2 segments" in edit_page(c, "my-film"))
            make_image(workspace_of(c) / "my-film" / "assets" / "tower.png")
            assert c.post("/p/my-film/edit/suggest", data={"instructions": "watercolour"}).status_code == 200
            wait_until(
                lambda: (
                    "Suggested by the LLM" in edit_page(c, "my-film")
                    or "suggested by the LLM" in edit_page(c, "my-film")
                )
            )
            page = edit_page(c, "my-film")
            assert (
                "watercolour" in llm_calls(c)[0][1][0]["content"]
                and "the lighthouse" in page
                and "Project images: 1" in page
            )
            first, second = re.findall(r'id="ins-(\w+)"', page)[:2]
            # accept the first with a project image, dismiss the second
            rev = rev_of(page)
            c.post(
                f"/p/my-film/edit/insertions/{first}",
                data={
                    "rev": rev,
                    "at": "1",
                    "duration": "2",
                    "mode": "insert",
                    "asset": "tower.png",
                    "prompt": "p",
                    "fade_present": "",
                    "status": "accepted",
                },
            )
            c.post(
                f"/p/my-film/edit/insertions/{second}",
                data={"rev": rev_of(edit_page(c, "my-film")), "status": "dismissed"},
            )
            page = edit_page(c, "my-film")
            assert "In the film" in page and "Dismissed (1)" in page and 'class="insertion accepted"' in page
            # generate one from the prompt, fetch one from the web, upload one
            router.post("https://img.example/v1/images/generations").respond(
                200, json={"data": [{"b64_json": "ignored"}]}
            )
            assert (
                c.post(
                    f"/p/my-film/edit/insertions/{second}/generate",
                    data={"rev": rev_of(page), "prompt": "A red lighthouse"},
                ).status_code
                == 200
            )
            wait_until(
                lambda: (
                    'class="insertion accepted"' in edit_page(c, "my-film")
                    and "Dismissed (1)" not in edit_page(c, "my-film")
                )
            )
            page = edit_page(c, "my-film")
            assert "a-red-lighthouse.png" in page
            router.get("https://img.example/pic.png").respond(200, content=PNG_BYTES)
            c.post(
                f"/p/my-film/edit/insertions/{first}/url",
                data={"rev": rev_of(page), "url": "https://img.example/pic.png"},
            )
            page = edit_page(c, "my-film")
            assert "pic.jpg" in page
            router.get("https://img.example/nope").respond(404)
            assert (
                "answered 404"
                in c.post(
                    f"/p/my-film/edit/insertions/{first}/url",
                    data={"rev": rev_of(page), "url": "https://img.example/nope"},
                ).text
            )
            upload = c.post(
                f"/p/my-film/edit/insertions/{first}/upload",
                data={"rev": rev_of(page), "prompt": "uploaded"},
                files={"file": ("mine.png", PNG_BYTES, "image/png")},
            )
            assert upload.status_code == 200 and "uploaded.jpg" in edit_page(c, "my-film")  # re-encoded as JPEG
            assert c.post(
                f"/p/my-film/edit/insertions/{first}/upload",
                data={"rev": rev_of(page)},
                files={"file": ("x.txt", b"nope", "text/plain")},
            ).text.count("not a usable image")
            page = edit_page(c, "my-film")
            assert (
                c.post("/p/my-film/edit/insertions/nope", data={"rev": rev_of(page), "status": "accepted"}).status_code
                == 404
            )
            assert (
                "changed elsewhere"
                in c.post(f"/p/my-film/edit/insertions/{first}", data={"rev": "stale", "status": "accepted"}).text
            )
            # add one by hand and remove it
            c.post(
                "/p/my-film/edit/insertions",
                data={"rev": rev_of(edit_page(c, "my-film")), "at": "8.5", "duration": "1"},
            )
            page = edit_page(c, "my-film")
            new_id = re.findall(r'id="ins-(\w+)"', page)[-1]
            assert c.post(f"/p/my-film/edit/insertions/{new_id}/delete").status_code == 200
            assert new_id not in edit_page(c, "my-film")
            # render it all
            c.post("/p/my-film/edit/render", data={"quality": "preview"})
            wait_until(lambda: "download mp4" in edit_page(c, "my-film"))
            assert "2 images" in edit_page(c, "my-film")


@needs_ffmpeg
def test_a_job_streams_its_progress_and_can_be_cancelled_from_the_page(tmp_path):
    with make_edit_client(tmp_path, transcriber=FakeTranscriber(slow=0.4)) as c:
        c.post("/projects", data={"name": "My Film"})
        film_of(c, "my-film")
        c.post("/p/my-film/edit/transcribe", data={"language": "en"})
        page = edit_page(c, "my-film")
        job_id = job_id_of(page)
        assert "Transcribing" in page and "Cancel" in page
        events = stream_in_thread(
            c, f"/p/my-film/edit/jobs/{job_id}/events", lambda ev: any(e == "progress" for e, _ in ev)
        )
        assert events[0][0] == "state" and any(e == "progress" for e, _ in events)
        assert c.post("/p/my-film/edit/jobs/nope/cancel").status_code == 404
        assert c.get("/p/my-film/edit/jobs/nope/events").status_code == 404
        c.post(f"/p/my-film/edit/jobs/{job_id}/cancel")
        wait_until(lambda: "Transcribing" not in edit_page(c, "my-film"))
        assert "Transcribing" not in edit_page(c, "my-film") and "2 segments" not in edit_page(c, "my-film")
        # a second job is refused while one runs
        c.post("/p/my-film/edit/transcribe", data={"language": "en"})
        assert "already running" in c.post("/p/my-film/edit/transcribe", data={"language": "en"}).text
        c.post(f"/p/my-film/edit/jobs/{job_id_of(edit_page(c, 'my-film'))}/cancel")
        wait_until(lambda: "Transcribing" not in edit_page(c, "my-film"))


@needs_ffmpeg
def test_a_restitched_film_makes_the_edit_stale(tmp_path):
    with make_edit_client(tmp_path) as c:
        c.post("/projects", data={"name": "My Film"})
        film_of(c, "my-film")
        c.post("/p/my-film/edit/transcribe", data={"language": "en"})
        wait_until(lambda: "2 segments" in edit_page(c, "my-film"))
        page = edit_page(c, "my-film")
        assert "stitched again" not in page and "<button disabled" not in page.split("5. Render")[1].split("</form>")[0]
        film_of(c, "my-film", speech=((0.5, 3.0),))
        page = edit_page(c, "my-film")
        assert "stitched again since it was transcribed" in page
        assert "disabled" in page.split("5. Render")[1].split("</form>")[0]
        assert c.post("/p/my-film/edit/render", data={"quality": "preview"}).status_code == 200
        wait_until(lambda: "download mp4" in edit_page(c, "my-film"))  # rendering is possible, just discouraged
