"""The editing stage with the real ffmpeg (skipped where it is not installed): hearing the audio, finding the
pauses, and rendering cuts, subtitles and images. The speech-to-text engines are exercised against a stub
module and a fake binary, so no model is ever downloaded."""

import asyncio
import importlib.machinery
import stat
import subprocess
import sys
import types
import wave

import pytest

from kwarai_video.config import Settings
from kwarai_video.edit.models import Cue, Cut, EditDoc, EditSettings, Insertion
from kwarai_video.edit.render import render_edit
from kwarai_video.edit.silence import detect_silence
from kwarai_video.edit.transcribe import (
    FasterWhisper,
    TranscribeError,
    WhisperCpp,
    extract_audio,
    parse_whisper_cpp,
    pick_transcriber,
)
from kwarai_video.media import MediaKind, probe
from kwarai_video.renderers import RenderError

from .conftest import make_film, make_image, needs_ffmpeg, needs_libass

SPEECH = ((1.0, 4.0), (6.0, 9.0))  # tone while these last; silence elsewhere (see make_film)


def near(pairs, expected, tolerance=0.15):
    return len(pairs) == len(expected) and all(
        abs(a - x) <= tolerance and abs(b - y) <= tolerance for (a, b), (x, y) in zip(pairs, expected, strict=True)
    )


def mean_rgb(video, t: float, at: tuple[int, int] | None = None) -> tuple[int, int, int]:
    """The mean colour of the frame at `t` (of a 2x2 patch at `at`, when given)."""
    crop = f"crop=2:2:{at[0]}:{at[1]}," if at else ""
    raw = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{t}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            f"{crop}scale=1:1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    r, g, b = raw.stdout[:3]
    return r, g, b


def close(rgb, target, tolerance=14):
    return all(abs(a - b) <= tolerance for a, b in zip(rgb, target, strict=True))


def bright_pixels(video, t: float, crop: str) -> int:
    raw = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{t}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            f"{crop},format=gray",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    return sum(1 for v in raw if v > 200)


def streams_of(video, kind: str) -> list[str]:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            kind,
            "-show_entries",
            "stream=codec_name",
            "-of",
            "csv=p=0",
            str(video),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.split()


# ----- hearing the film -----------------------------------------------------------------------------
@needs_ffmpeg
def test_extract_audio_is_16khz_mono_pcm(tmp_path):
    film = make_film(tmp_path / "film.mp4", seconds=3, speech=((0.5, 2.0),))
    wav = extract_audio(film, tmp_path / "edit" / "audio.wav")
    with wave.open(str(wav)) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (1, 16000, 2)
        assert w.getnframes() == pytest.approx(3 * 16000, abs=1600)


@needs_ffmpeg
def test_detect_silence_finds_the_pauses(tmp_path):
    film = make_film(tmp_path / "film.mp4", speech=SPEECH)
    silences = detect_silence(film, noise_db=-50, min_duration=0.4, duration=10.0)
    assert near([(s.start, s.end) for s in silences], [(0, 1), (4, 6), (9, 10)])
    assert near([(s.start, s.end) for s in detect_silence(film, -50, 1.5, 10.0)], [(4, 6)])  # only the long pause


# ----- rendering ------------------------------------------------------------------------------------
@needs_ffmpeg
async def test_render_cuts_the_silence_and_keeps_audio_and_picture_in_step(tmp_path):
    film = make_film(tmp_path / "exports" / "final.mp4", speech=SPEECH)
    doc = EditDoc(
        settings=EditSettings(subtitles=False, loudnorm=False),
        cuts=[Cut(start=4, end=6), Cut(start=9, end=10), Cut(start=0, end=1, enabled=False)],
    )
    out = tmp_path / "exports" / "final_edited.mp4"
    record = await render_edit(
        film, probe(film, MediaKind.VIDEO), doc, tmp_path / "assets", tmp_path / "edit" / "render", out, "final"
    )
    assert record.duration == pytest.approx(7, abs=0.15) and record.cuts == 2
    pauses = detect_silence(out, -50, 0.4, 7.0)
    assert near([(s.start, s.end) for s in pauses], [(0, 1)], 0.2), "only the lead-in is silent after the cut"
    assert (tmp_path / "edit" / "render" / "render.log").is_file() and record.log_file == "render/render.log"
    assert not out.with_suffix(".srt").exists()  # subtitles are off


@needs_libass
async def test_render_burns_subtitles_into_the_picture(tmp_path):
    film = make_film(tmp_path / "exports" / "final.mp4", speech=SPEECH)
    doc = EditDoc(cues=[Cue(start=1, end=3, text="Hello world"), Cue(start=5, end=6, text="off", enabled=False)])
    out = tmp_path / "exports" / "final_edited.mp4"
    await render_edit(film, probe(film, MediaKind.VIDEO), doc, tmp_path / "assets", tmp_path / "edit", out, "final")
    bottom = "crop=320:100:0:80"
    assert bright_pixels(out, 2, bottom) > 100 and bright_pixels(out, 0.5, bottom) == 0
    assert probe(out, MediaKind.VIDEO).duration == pytest.approx(10, abs=0.2)
    assert out.with_suffix(".srt").read_text().startswith("1\n00:00:01,000 --> 00:00:03,000\nHello world")
    assert "00:00:01.000 --> 00:00:03.000" in out.with_suffix(".vtt").read_text()
    ass = (tmp_path / "edit" / "subs.ass").read_text()
    assert "PlayResX: 320" in ass and "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,Hello world" in ass


@needs_ffmpeg
async def test_render_overlays_an_insert_and_a_picture_in_picture(tmp_path):
    film = make_film(tmp_path / "exports" / "final.mp4", speech=SPEECH)
    make_image(tmp_path / "assets" / "red.png", (320, 180), (230, 20, 20))
    make_image(tmp_path / "assets" / "green.png", (320, 180), (20, 230, 20))
    doc = EditDoc(
        settings=EditSettings(subtitles=False, ken_burns=False, image_fade=0.2),
        insertions=[
            Insertion(at=2, duration=2, asset="red.png"),
            Insertion(at=6, duration=2, mode="pip", position="br", asset="green.png", fade=False),
            Insertion(at=1, duration=1, asset="missing.png"),
            Insertion(at=4, duration=1, asset="red.png", status="suggested"),
        ],
    )
    out = tmp_path / "exports" / "final_edited.mp4"
    record = await render_edit(
        film, probe(film, MediaKind.VIDEO), doc, tmp_path / "assets", tmp_path / "edit", out, "final"
    )
    assert record.insertions == 2 and probe(out, MediaKind.VIDEO).duration == pytest.approx(10, abs=0.2)
    blue, red, green = (0, 0, 253), (230, 20, 20), (20, 230, 20)
    assert close(mean_rgb(out, 1), blue) and close(mean_rgb(out, 3), red) and close(mean_rgb(out, 5), blue)
    assert close(mean_rgb(out, 7, (100, 50)), blue) and close(mean_rgb(out, 7, (270, 140)), green)  # corner picture
    assert close(mean_rgb(out, 7, (270, 160)), blue)  # just below it
    assert close(mean_rgb(out, 4.5, (270, 140)), blue)  # and only during its moment


@needs_libass
async def test_render_soft_track_sidecars_and_preview(tmp_path):
    film = make_film(tmp_path / "exports" / "final.mp4", speech=SPEECH)
    info = probe(film, MediaKind.VIDEO)
    cues = [Cue(start=1, end=3, text="Hello"), Cue(start=5, end=7, text="again")]
    soft = EditDoc(settings=EditSettings(subtitle_mode="soft", loudnorm=False), cues=cues)
    out = tmp_path / "exports" / "soft.mp4"
    await render_edit(film, info, soft, tmp_path / "assets", tmp_path / "edit", out, "final")
    assert streams_of(out, "s") == ["mov_text"] and streams_of(out, "v") == ["h264"]
    assert bright_pixels(out, 2, "crop=320:100:0:80") == 0  # nothing burned in
    assert out.with_suffix(".srt").read_text().count("Hello") == 1

    sidecar = EditDoc(settings=EditSettings(subtitle_mode="sidecar"), cues=cues)
    out = tmp_path / "exports" / "side.mp4"
    await render_edit(film, info, sidecar, tmp_path / "assets", tmp_path / "edit", out, "preview")
    assert streams_of(out, "s") == [] and streams_of(out, "v") == ["h264"]
    small = probe(out, MediaKind.VIDEO)
    assert (small.width, small.height) == (640, 360)  # the preview is scaled to 640 wide
    assert "again" in out.with_suffix(".vtt").read_text()


@needs_ffmpeg
async def test_render_reports_progress_and_a_cancelled_render_kills_ffmpeg(tmp_path):
    film = make_film(tmp_path / "exports" / "final.mp4", seconds=20, speech=((0, 20),))
    info = probe(film, MediaKind.VIDEO)
    seen = []
    out = tmp_path / "exports" / "final_edited.mp4"
    await render_edit(
        film, info, EditDoc(), tmp_path / "assets", tmp_path / "edit", out, "preview", on_progress=seen.append
    )
    assert seen and seen == sorted(seen) and seen[-1] == 1.0

    out.unlink()
    task = asyncio.create_task(render_edit(film, info, EditDoc(), tmp_path / "assets", tmp_path / "edit", out, "final"))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not out.exists() and (tmp_path / "edit" / "render.log").exists()


@needs_ffmpeg
async def test_a_render_that_cannot_work_says_why_and_leaves_no_half_file(tmp_path):
    film = make_film(tmp_path / "film.mp4", seconds=2, speech=((0, 2),))
    info = probe(film, MediaKind.VIDEO)
    out = tmp_path / "out.mp4"
    with pytest.raises(RenderError, match="ffmpeg failed") as failed:  # the film is gone
        await render_edit(
            tmp_path / "missing.mp4", info, EditDoc(), tmp_path / "assets", tmp_path / "edit", out, "final"
        )
    assert not out.exists() and failed.value.log.strip()


@needs_ffmpeg
async def test_an_unreadable_image_is_refused_before_ffmpeg_hangs_on_it(tmp_path):
    film = make_film(tmp_path / "film.mp4", seconds=2, speech=((0, 2),))
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "broken.png").write_bytes(b"this is not an image")
    doc = EditDoc(settings=EditSettings(subtitles=False), insertions=[Insertion(at=1, duration=1, asset="broken.png")])
    with pytest.raises(RenderError, match=r"broken\.png is not a readable image"):
        await asyncio.wait_for(
            render_edit(
                film,
                probe(film, MediaKind.VIDEO),
                doc,
                tmp_path / "assets",
                tmp_path / "edit",
                tmp_path / "out.mp4",
                "final",
            ),
            30,
        )
    assert not (tmp_path / "out.mp4").exists()


# ----- the speech-to-text engines ---------------------------------------------------------------------
def test_whisper_cpp_adapter_runs_the_binary(tmp_path):
    model = tmp_path / "ggml-tiny.bin"
    model.write_bytes(b"ggml")
    script = tmp_path / "whisper-cli"
    script.write_text("""#!/bin/sh
while [ $# -gt 0 ]; do case "$1" in -of) base="$2";; -l) lang="$2";; --prompt) prompt="$2";; esac; shift; done
echo "whisper_model_load: fake model" >&2
echo "progress =  50 %" >&2
cat > "$base.json" <<'EOF'
{"systeminfo": "fake", "language": "en",
 "transcription": [{"timestamps": {"from": "00:00:01,000", "to": "00:00:02,000"},
 "offsets": {"from": 100, "to": 200}, "text": " Hello world.", "tokens": [
 {"text": "[_BEG_]", "offsets": {"from": 0, "to": 20}}, {"text": " Hello", "offsets": {"from": 100, "to": 150}},
 {"text": " world.", "offsets": {"from": 150, "to": 200}}]}]}
EOF
echo "progress = 100 %" >&2
echo "$lang $prompt" > "$base.args"
""")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    cpp = WhisperCpp(str(script), model)
    assert cpp.status() == (True, "whisper.cpp ggml-tiny.bin")
    seen = []
    transcript = asyncio.run(
        cpp.transcribe(tmp_path / "audio.wav", 10.0, "en", "a lighthouse", on_progress=seen.append)
    )
    assert seen == [0.5, 1.0] and transcript.language == "en" and transcript.engine == "whisper.cpp"
    assert transcript.segments[0].text == "Hello world." and transcript.segments[0].start == 1.0
    assert [(w.text, w.start, w.end) for w in transcript.segments[0].words] == [
        ("Hello", 1.0, 1.5),
        ("world.", 1.5, 2.0),
    ]
    assert (tmp_path / "audio.args").read_text().strip() == "en a lighthouse"


def test_parse_whisper_cpp_drops_special_tokens():
    data = {
        "language": "pt",
        "transcription": [
            {
                "offsets": {"from": 0, "to": 500},
                "text": " Oi.",
                "tokens": [
                    {"text": "[_BEG_]", "offsets": {"from": 0, "to": 10}},
                    {"text": " Oi", "offsets": {"from": 20, "to": 40}},
                ],
            }
        ],
    }
    transcript = parse_whisper_cpp(data, 60)
    assert transcript.language == "pt" and transcript.segments[0].end == 5.0
    assert [w.text for w in transcript.segments[0].words] == ["Oi"]


def test_faster_whisper_adapter_with_a_stub_module(tmp_path, monkeypatch):
    made = []

    class StubModel:
        def __init__(self, name, device, compute_type, download_root):
            made.append((name, device, compute_type, download_root))

        def transcribe(self, path, **options):
            info = types.SimpleNamespace(language="en", language_probability=0.9)
            words = [
                types.SimpleNamespace(word=w, start=t, end=t + 0.4, probability=0.9)
                for w, t in ((" Lighthouse", 1.0), (" at", 1.5), (" dusk.", 2.0))
            ]
            segment = types.SimpleNamespace(start=1.0, end=2.4, text=" Lighthouse at dusk.", words=words)
            return iter([segment]), info

    class StubFasterWhisper(types.ModuleType):
        WhisperModel = StubModel

    class StubCtranslate2(types.ModuleType):
        get_cuda_device_count = staticmethod(lambda: 0)

    stub = StubFasterWhisper("faster_whisper")
    stub.__spec__ = importlib.machinery.ModuleSpec("faster_whisper", None)
    ctranslate2 = StubCtranslate2("ctranslate2")
    ctranslate2.__spec__ = importlib.machinery.ModuleSpec("ctranslate2", None)
    monkeypatch.setitem(sys.modules, "faster_whisper", stub)
    monkeypatch.setitem(sys.modules, "ctranslate2", ctranslate2)
    engine = FasterWhisper("tiny", tmp_path / "models", device="auto", compute="auto")
    assert engine.status() == (True, "faster-whisper tiny on cpu (int8); the model is downloaded on first use")
    seen = []
    transcript = asyncio.run(engine.transcribe(tmp_path / "audio.wav", 10.0, "en", "hint", on_progress=seen.append))
    assert made == [("tiny", "cpu", "int8", str(tmp_path / "models"))]
    assert transcript.language == "en" and transcript.device == "cpu" and seen == [pytest.approx(0.24)]
    assert [(w.text, w.start) for w in transcript.segments[0].words] == [
        ("Lighthouse", 1.0),
        ("at", 1.5),
        ("dusk.", 2.0),
    ]
    asyncio.run(engine.transcribe(tmp_path / "audio.wav", 10.0))
    assert len(made) == 1  # the model stays in memory between calls


def test_missing_engines_say_why_and_the_settings_pick_one(tmp_path):
    cpp = WhisperCpp("no-such-whisper-binary", tmp_path / "ggml-tiny.bin")
    assert cpp.status() == (False, "no-such-whisper-binary not found (set WHISPER_BIN to the whisper.cpp binary)")
    assert WhisperCpp(sys.executable, tmp_path / "missing.bin").status()[1].startswith("model missing.bin not found")
    settings = Settings(
        _env_file=None, stt_engine="auto", whisper_bin="no-such-whisper-binary", whisper_cpp_model=tmp_path / "m.bin"
    )
    auto = pick_transcriber(settings)
    assert auto.engine == "auto"
    if not auto.status()[0]:  # nothing installed on this machine
        assert "faster-whisper" in auto.status()[1] and "whisper.cpp" in auto.status()[1]
        with pytest.raises(TranscribeError, match="no speech-to-text engine"):
            asyncio.run(auto.transcribe(tmp_path / "audio.wav", 1.0))
    assert pick_transcriber(Settings(_env_file=None, stt_engine="whisper.cpp")).engine == "whisper.cpp"
    assert pick_transcriber(Settings(_env_file=None, stt_engine="faster-whisper")).engine == "faster-whisper"
    with pytest.raises(ValueError, match="unknown STT_ENGINE"):
        pick_transcriber(Settings(_env_file=None, stt_engine="cloud"))
