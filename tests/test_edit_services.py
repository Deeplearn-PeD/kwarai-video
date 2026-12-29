"""The steps of the editing stage as background jobs, the LLM that suggests images, and the image providers."""

import asyncio
import base64
import contextlib
import io
import json

import httpx
import pytest
import respx
from PIL import Image

from kwarai_video.config import Settings
from kwarai_video.edit.images import (
    ImageError,
    MiniMaxImages,
    NullImageMaker,
    OpenAIImages,
    asset_name_for,
    download_image,
    make_image_maker,
)
from kwarai_video.edit.jobs import EditBusy, EditJobRunner
from kwarai_video.edit.models import Cue, Cut, Insertion, Transcript
from kwarai_video.edit.suggest import Suggester
from kwarai_video.store import file_stamp

from .conftest import make_film, make_image, needs_ffmpeg
from .fakes import FakeImageMaker, FakeLLM, FakeTranscriber, fake_transcript

PNG = io.BytesIO()
Image.new("RGB", (8, 8), (1, 2, 3)).save(PNG, "PNG")
PNG_BYTES = PNG.getvalue()
REPLY = '[{"at": 1.4, "duration": 3, "reason": "the lighthouse", "prompt": "A lighthouse at dusk", "asset": null},\n'
REPLY += ' {"at": 6.2, "mode": "pip", "reason": "waves", "prompt": "Waves on rocks"}]'


def runner_for(ws, transcriber=None, llm=None, image_maker=None) -> EditJobRunner:
    return EditJobRunner(
        ws, transcriber or FakeTranscriber(), Suggester(llm or FakeLLM(), vision=False), image_maker or FakeImageMaker()
    )


def film_for(ws, slug) -> None:
    make_film(ws.exports_dir(slug) / "final.mp4", speech=((1.0, 4.0), (6.0, 9.0)))


async def settle(job):
    await job.task
    return job


# ----- the jobs --------------------------------------------------------------------------------------
@needs_ffmpeg
async def test_transcribing_writes_the_transcript_the_cues_and_the_voice_gap_cuts(ws, project):
    film_for(ws, project.slug)
    transcriber = FakeTranscriber()
    runner = runner_for(ws, transcriber)
    job = await settle(await runner.transcribe(project, "en"))
    assert job.state == "succeeded" and job.progress == 1 and job.result["segments"] == 2
    assert transcriber.calls[0]["language"] == "en" and transcriber.calls[0]["wav"].name == "audio.wav"
    doc = ws.load_edit(project.slug)
    assert doc.language == "en" and doc.source_version == file_stamp(ws.exports_file(project.slug, "final.mp4"))
    transcript = ws.load_edit_json(project.slug, "transcript.json", Transcript)
    assert transcript is not None and transcript.text.startswith("A lighthouse stands")
    assert [c.text for c in doc.cues] == ["A lighthouse stands on the cliff.", "Waves crash below."]
    assert [(round(c.start, 2), round(c.end, 2)) for c in doc.cuts] == [(0.25, 0.75), (3.83, 5.75), (8.25, 9.75)]
    assert runner.active(project.slug) is None and runner.latest(project.slug) is job
    again = await settle(await runner.transcribe(project, None))
    assert again.state == "succeeded" and transcriber.calls[1]["language"] is None  # auto-detect


@needs_ffmpeg
async def test_transcribing_keeps_what_was_done_by_hand_and_gives_the_script_as_a_hint(ws, project):
    film_for(ws, project.slug)
    with ws.editing(project.slug) as doc:
        doc.cues.append(Cue(start=0.1, end=0.9, text="typed", manual=True))
        doc.cuts.append(Cut(start=0.4, end=0.6, manual=True))
    transcriber = FakeTranscriber()
    await settle(await runner_for(ws, transcriber).transcribe(project, "en"))
    doc = ws.load_edit(project.slug)
    assert [c.text for c in doc.cues if c.manual] == ["typed"] and [c.id for c in doc.cues if not c.manual] != []
    assert any(c.manual for c in doc.cuts) and len(doc.cuts) == 3  # the typed cue covers the lead-in: no cut there
    assert transcriber.calls[0]["initial_prompt"] is None  # no script in the project
    with ws.edit(project.slug) as p:
        p.script = "## Dusk\nA lighthouse."
    await settle(await runner_for(ws, transcriber).transcribe(project, "en"))
    assert transcriber.calls[-1]["initial_prompt"] == "## Dusk\nA lighthouse."


@needs_ffmpeg
async def test_only_one_job_runs_per_project_and_a_job_can_be_cancelled(ws, project):
    film_for(ws, project.slug)
    runner = runner_for(ws, FakeTranscriber(slow=0.3))
    job = await runner.transcribe(project, None)
    with pytest.raises(EditBusy, match="transcribe job is already running"):
        await runner.transcribe(project, None)
    assert await runner.cancel(job.id) is True
    assert job.task is not None
    with contextlib.suppress(asyncio.CancelledError):
        await job.task
    assert job.state == "cancelled" and runner.active(project.slug) is None
    assert not (ws.edit_dir(project.slug) / "transcript.json").exists()
    assert await runner.cancel(job.id) is False
    events = [event async for event in runner.events(job)]
    assert events[-1].startswith(b"event: failed") and b"cancelled" in events[-1]


@needs_ffmpeg
async def test_a_failing_engine_fails_the_job_with_its_reason(ws, project):
    film_for(ws, project.slug)
    runner = runner_for(ws, FakeTranscriber(available=False, reason="no model"))
    job = await settle(await runner.transcribe(project, None))
    assert job.state == "failed" and "no model" in job.error and job.result == {}


@needs_ffmpeg
async def test_detecting_silence_with_ffmpeg_and_with_the_transcript(ws, project):
    film_for(ws, project.slug)
    runner = runner_for(ws)
    with ws.editing(project.slug) as doc:
        doc.settings.silence_source = "ffmpeg"
        doc.settings.min_silence = 1.0
        doc.settings.padding = 0.1
    job = await settle(await runner.detect(project))
    doc = ws.load_edit(project.slug)
    assert job.state == "succeeded" and job.result["cuts"] == 1
    assert [(round(c.start, 1), round(c.end, 1)) for c in doc.cuts] == [(4.1, 5.9)]  # only the 2 s pause
    assert ws.load_edit_json(project.slug, "silence.json", type(fake_transcript())) is not None
    with ws.editing(project.slug) as doc:
        doc.settings.silence_source = "voice"
    await settle(await runner.detect(project))  # no transcript yet: nothing to cut, nothing to crash
    assert ws.load_edit(project.slug).cuts == []
    await settle(await runner.transcribe(project, None))
    with ws.editing(project.slug) as doc:
        doc.settings.silence_source = "both"
        doc.settings.min_silence = 0.5
        doc.settings.padding = 0.1
    job = await settle(await runner.detect(project))
    assert job.result == {"cuts": 3, "silences": 3} and len(ws.load_edit(project.slug).cuts) == 3


@needs_ffmpeg
async def test_suggesting_asks_the_llm_and_keeps_validated_suggestions(ws, project):
    film_for(ws, project.slug)
    llm = FakeLLM(REPLY)
    with ws.editing(project.slug) as doc:
        doc.cues = [
            Cue(start=1.0, end=3.6, text="A lighthouse stands on the cliff."),
            Cue(start=6.0, end=8.0, text="Waves crash below."),
        ]
        doc.insertions.append(Insertion(at=3, duration=1, asset="old.png", status="suggested"))
        doc.insertions.append(Insertion(at=9, duration=1, asset="kept.png", status="dismissed"))
    job = await settle(await runner_for(ws, llm=llm).suggest(project, "watercolour style"))
    doc = ws.load_edit(project.slug)
    assert job.state == "succeeded" and job.result["suggestions"] == 2
    assert [(i.at, i.duration, i.mode, i.status) for i in doc.insertions if i.status == "suggested"] == [
        (1.0, 3.0, "insert", "suggested"),
        (6.0, 4.0, "pip", "suggested"),
    ]
    assert [i.asset for i in doc.insertions if i.status == "dismissed"] == ["kept.png"]  # older verdicts stay
    system, messages = llm.calls[0]
    assert "ONLY a JSON array" in system and messages[0]["content"].startswith("Project: Test Film")
    assert (
        "watercolour style" in messages[0]["content"]
        and "[  6.00 -   8.00] Waves crash below." in messages[0]["content"]
    )


@needs_ffmpeg
async def test_suggesting_needs_cues_and_a_usable_reply(ws, project):
    llm = FakeLLM("I have no suggestions for you.")
    job = await settle(await runner_for(ws, llm=llm).suggest(project, ""))
    assert job.state == "failed" and "transcribe the film first" in job.error and llm.calls == []
    film_for(ws, project.slug)
    with ws.editing(project.slug) as doc:
        doc.cues = [Cue(start=1.0, end=3.6, text="A lighthouse stands on the cliff.")]
    job = await settle(await runner_for(ws, llm=llm).suggest(project, ""))
    assert job.state == "failed" and "no JSON list" in job.error and len(llm.calls) == 1
    job = await settle(await runner_for(ws, llm=FakeLLM("[]")).suggest(project, ""))
    assert job.state == "failed" and "suggested no images" in job.error


@needs_ffmpeg
async def test_suggestions_send_project_images_as_thumbnails_when_the_llm_can_see(ws, project):
    film_for(ws, project.slug)
    make_image(ws.assets_dir(project.slug) / "tower.png", (20, 10))
    (ws.assets_dir(project.slug) / "robot.glb").write_bytes(b"glb")
    with ws.editing(project.slug) as doc:
        doc.cues = [Cue(start=1.0, end=3.6, text="A lighthouse stands on the cliff.")]
    llm = FakeLLM(REPLY)
    runner = EditJobRunner(ws, FakeTranscriber(), Suggester(llm, vision=True), FakeImageMaker())
    await settle(await runner.suggest(project, ""))
    content = llm.calls[0][1][0]["content"]
    assert isinstance(content, list) and [b["type"] for b in content] == ["text", "image", "text"]
    assert content[0]["text"] == "Project image `tower.png`:" and content[2]["text"].startswith("Project: Test Film")
    llm2 = FakeLLM(REPLY)
    with ws.editing(project.slug) as doc:
        doc.insertions = []
    runner = EditJobRunner(ws, FakeTranscriber(), Suggester(llm2, vision=False), FakeImageMaker())
    await settle(await runner.suggest(project, ""))
    content = llm2.calls[0][1][0]["content"]
    assert isinstance(content, str) and "`tower.png` (20x10)" in content and "robot.glb" not in content


@needs_ffmpeg
async def test_generating_an_image_makes_it_a_project_asset(ws, project):
    film_for(ws, project.slug)
    image_maker = FakeImageMaker()
    with ws.editing(project.slug) as doc:
        doc.insertions = [Insertion(at=2, duration=2, prompt="A red lighthouse")]
    ins_id = ws.load_edit(project.slug).insertions[0].id
    job = await settle(await runner_for(ws, image_maker=image_maker).generate(project, ins_id, "A red lighthouse"))
    doc = ws.load_edit(project.slug)
    assert job.state == "succeeded" and image_maker.prompts == [("A red lighthouse", "16:9")]
    assert (
        doc.insertions[0].asset == asset_name_for("A red lighthouse", ".png") and doc.insertions[0].status == "accepted"
    )
    assert (ws.assets_dir(project.slug) / doc.insertions[0].asset).is_file()
    job = await settle(
        await runner_for(ws, image_maker=FakeImageMaker(available=False, reason="no key")).generate(
            project, ins_id, "x"
        )
    )
    assert job.state == "failed" and job.error == "images cannot be generated: no key"


@needs_ffmpeg
async def test_rendering_records_the_output_and_refuses_without_a_film(ws, project):
    runner = runner_for(ws)
    job = await settle(await runner.render(project, "preview"))
    assert job.state == "failed" and "stitch" in job.error.lower()
    film_for(ws, project.slug)
    with ws.editing(project.slug) as doc:
        doc.cuts = [Cut(start=4, end=6)]
        doc.settings.subtitles = False
        doc.settings.loudnorm = False
    job = await settle(await runner.render(project, "preview"))
    doc = ws.load_edit(project.slug)
    assert job.state == "succeeded" and job.progress == 1 and job.result["output"] == "edit_preview.mp4"
    assert doc.render is not None and doc.render.quality == "preview" and doc.render.cuts == 1
    assert (
        doc.render.duration == pytest.approx(8, abs=0.2)
        and (ws.exports_dir(project.slug) / "edit_preview.mp4").is_file()
    )
    await settle(await runner.render(project, "final"))
    assert ws.load_edit(project.slug).render.output == "final_edited.mp4"
    events = [event async for event in runner.events(job)]
    assert events[0].startswith(b"event: state") and events[-1].startswith(b"event: done")


# ----- images from the web and from a model ----------------------------------------------------------
@respx.mock
async def test_download_image_checks_the_url_the_size_and_the_content():
    respx.get("https://img.example/pic.png").respond(200, content=PNG_BYTES)
    assert await download_image("https://img.example/pic.png") == PNG_BYTES
    respx.get("https://img.example/missing.png").respond(404)
    with pytest.raises(ImageError, match="answered 404"):
        await download_image("https://img.example/missing.png")
    with pytest.raises(ImageError, match="larger than"):
        await download_image("https://img.example/pic.png", max_bytes=10)
    with pytest.raises(ImageError, match="only http"):
        await download_image("file:///etc/passwd")
    respx.get("https://img.example/down.png").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(ImageError, match="could not download"):
        await download_image("https://img.example/down.png")


def png_data_uri() -> str:
    return "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()


@respx.mock
async def test_openai_compatible_provider():
    provider = OpenAIImages("key", "https://images.example/v1", "gpt-image-1")
    assert provider.status() == (True, "gpt-image-1 at https://images.example/v1")
    assert OpenAIImages("", "https://x/v1").status() == (False, "set IMAGE_API_KEY")
    route = respx.post("https://images.example/v1/images/generations").respond(
        200, json={"data": [{"b64_json": base64.b64encode(PNG_BYTES).decode()}]}
    )
    data, ext = await provider.generate("a lighthouse", "16:9")
    assert Image.open(io.BytesIO(data)).format == "JPEG" and ext == ".jpg"  # re-encoded, without transparency
    body = json.loads(route.calls[0].request.content)
    assert body == {"model": "gpt-image-1", "prompt": "a lighthouse", "n": 1, "size": "1536x1024"}
    assert route.calls[0].request.headers["Authorization"] == "Bearer key"
    respx.get("https://cdn.example/x.png").respond(200, content=PNG_BYTES)
    respx.post("https://images.example/v1/images/generations").respond(
        200, json={"data": [{"url": "https://cdn.example/x.png"}]}
    )
    assert await OpenAIImages("key", "https://images.example/v1", "dall-e-3").generate("waves", "1:1") == (data, ".jpg")
    assert json.loads(respx.calls[-2].request.content)["response_format"] == "b64_json"  # older models take the hint
    respx.post("https://images.example/v1/images/generations").respond(500, text="boom")
    with pytest.raises(ImageError, match="answered 500"):
        await provider.generate("x", "1:1")
    respx.post("https://images.example/v1/images/generations").respond(200, json={"data": [{}]})
    with pytest.raises(ImageError, match="no image"):
        await provider.generate("x", "1:1")
    await provider.aclose()


@respx.mock
async def test_minimax_provider():
    provider = MiniMaxImages("key")
    assert provider.status() == (True, "MiniMax image-01")
    assert MiniMaxImages("").status() == (False, "set IMAGE_API_KEY (or LLM_API_KEY for MiniMax)")
    route = respx.post("https://api.minimax.io/v1/image_generation").respond(
        200, json={"data": {"image_urls": [png_data_uri()]}}
    )
    data, ext = await provider.generate("a lighthouse", "9:16")
    assert Image.open(io.BytesIO(data)).format == "JPEG" and ext == ".jpg"
    assert json.loads(route.calls[0].request.content) == {
        "model": "image-01",
        "prompt": "a lighthouse",
        "aspect_ratio": "9:16",
        "response_format": "base64",
        "n": 1,
    }
    respx.get("https://cdn.minimax.io/y.png").respond(200, content=PNG_BYTES)
    respx.post("https://api.minimax.io/v1/image_generation").respond(
        200, json={"data": {"image_urls": ["https://cdn.minimax.io/y.png"]}}
    )
    data, ext = await provider.generate("waves", "16:9")
    assert Image.open(io.BytesIO(data)).format == "JPEG" and ext == ".jpg"
    respx.post("https://api.minimax.io/v1/image_generation").respond(401, text="nope")
    with pytest.raises(ImageError, match="answered 401"):
        await provider.generate("x", "16:9")


def test_the_image_maker_follows_the_settings():
    assert isinstance(make_image_maker(Settings(_env_file=None)), NullImageMaker)
    assert make_image_maker(Settings(_env_file=None)).status()[0] is False
    openai = make_image_maker(Settings(_env_file=None, image_provider="OpenAI", image_api_key="k", image_model="m"))
    assert isinstance(openai, OpenAIImages) and openai.base_url == "https://api.openai.com/v1" and openai.model == "m"
    minimax = make_image_maker(Settings(_env_file=None, image_provider="minimax", llm_api_key="llm-key"))
    assert isinstance(minimax, MiniMaxImages) and minimax.api_key == "llm-key"
    with pytest.raises(ValueError, match="unknown IMAGE_PROVIDER"):
        make_image_maker(Settings(_env_file=None, image_provider="midjourney"))
