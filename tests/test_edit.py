"""The editing stage without ffmpeg or a model: the EDL and its storage, cut planning, cues, the filter graph,
suggestion validation and image helpers."""

import io
import json
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from kwarai_video.edit.images import ImageError, aspect_for, asset_name_for, normalize_image, project_images
from kwarai_video.edit.models import (
    Cue,
    Cut,
    EditDoc,
    EditSettings,
    Insertion,
    Segment,
    SubtitleStyle,
    Transcript,
    Word,
)
from kwarai_video.edit.render import filter_graph, overlays_of, settings_version, subtitles_for
from kwarai_video.edit.silence import TimeMap, intersect, merge, parse_silence, plan_cuts, subtract, voice_gaps
from kwarai_video.edit.subtitles import ass_color, ass_time, build_cues, to_ass, to_srt, to_vtt
from kwarai_video.edit.suggest import SuggestError, parse_suggestions, snap_to_cue
from kwarai_video.media import MediaInfo
from kwarai_video.renderers import RenderError
from kwarai_video.store import EditBroken, file_stamp

from .conftest import make_image
from .fakes import fake_transcript

INFO = MediaInfo(size_bytes=1, width=320, height=180, fps=24, duration=10.0, codec="h264")


# ----- the EDL and its file -----------------------------------------------------------------------
def test_edit_doc_round_trips_through_yaml_and_keeps_unknown_keys(ws, project):
    doc = EditDoc.model_validate({"cuts": [Cut(start=1, end=2)], "typo": "kept", "nested": {"a": 1}})
    ws.save_edit(project.slug, doc)
    loaded = ws.load_edit(project.slug)
    assert loaded.cuts == doc.cuts and loaded.model_extra == {"typo": "kept", "nested": {"a": 1}}
    assert loaded.updated_at > loaded.created_at


def test_settings_refuse_values_that_make_no_sense():
    for bad in ({"min_silence": 0}, {"max_lines": 7}, {"highpass": 5000}, {"pip_scale": 2}, {"padding": -1}):
        with pytest.raises(ValidationError):
            EditSettings.model_validate(bad)
    with pytest.raises(ValidationError):
        SubtitleStyle(color="white")
    with pytest.raises(ValidationError):
        SubtitleStyle(align=5)


def test_edit_paths_stay_inside_their_folders(ws, project):
    with pytest.raises(ValueError):
        ws.edit_path(project.slug, "../project.yaml")
    with pytest.raises(ValueError):
        ws.edit_path(project.slug, "sub", "..", "..", "x")
    with pytest.raises(ValueError):
        ws.exports_file(project.slug, "../final.mp4")
    assert ws.edit_path(project.slug, "render", "subs.ass").parent == ws.edit_dir(project.slug) / "render"


def test_a_broken_edit_file_is_reported_not_hidden(ws, project):
    path = ws.edit_dir(project.slug) / "edit.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("cuts: [unclosed", encoding="utf-8")
    with pytest.raises(EditBroken, match="YAML syntax error"):
        ws.load_edit(project.slug)
    path.write_text("- just a list", encoding="utf-8")
    with pytest.raises(EditBroken, match="mapping"):
        ws.load_edit(project.slug)


def test_editing_saves_versions_and_keeps_json_records(ws, project):
    fresh = ws.load_edit(project.slug)
    assert fresh.model_dump(exclude={"created_at", "updated_at"}) == EditDoc().model_dump(
        exclude={"created_at", "updated_at"}
    )
    assert ws.edit_version(project.slug)
    before = ws.edit_version(project.slug)
    with ws.editing(project.slug) as doc:
        doc.cuts.append(Cut(start=1, end=2, manual=True))
    assert ws.edit_version(project.slug) != before and ws.load_edit(project.slug).cuts[0].manual
    ws.save_edit_json(project.slug, "transcript.json", fake_transcript())
    assert ws.load_edit_json(project.slug, "transcript.json", type(fake_transcript())).segments
    assert ws.load_edit_json(project.slug, "missing.json", EditDoc) is None
    assert file_stamp(ws.exports_dir(project.slug) / "final.mp4") == ""


# ----- silence --------------------------------------------------------------------------------------
def test_parse_silence_reads_ffmpeg_lines():
    stderr = (
        "[silencedetect @ 0x1] silence_start: 1.5\n"
        "[silencedetect @ 0x1] silence_end: 2.25 | silence_duration: 0.75\n"
        "[silencedetect @ 0x1] silence_start: -0.02\n"
        "[silencedetect @ 0x1] silence_end: 0.4 | silence_duration: 0.42\n"
        "[silencedetect @ 0x1] silence_start: 8\n"
    )
    silences = parse_silence(stderr, 10.0)
    assert [(s.start, s.end) for s in silences] == [(1.5, 2.25), (0.0, 0.4), (8, 10)]


def test_voice_gaps_are_what_no_segment_covers():
    gaps = voice_gaps(fake_transcript(), 10.0, 0.5)
    assert [(g.start, g.end) for g in gaps] == [(0, 1.0), (3.6, 6.0), (8.0, 10)]


def test_plan_cuts_pads_protects_cues_and_snaps_to_frames():
    transcript = fake_transcript()
    gaps = voice_gaps(transcript, 10.0, 0.5)
    cues = [
        Cue(start=1.0, end=3.6, text="A lighthouse stands on the cliff."),
        Cue(start=6.0, end=8.0, text="Waves crash below."),
    ]
    cuts = plan_cuts(gaps, cues, padding=0.25, min_cut=0.5, fps=24, duration=10.0)
    assert [(c.start, c.end) for c in cuts[:1]] == [(0.25, 0.75)] and [(c.start, c.end) for c in cuts[2:]] == [
        (8.25, 9.75)
    ]
    assert (cuts[1].start, cuts[1].end) == pytest.approx((92 / 24, 5.75))  # 3.85 snaps to a frame
    assert all(round(c.start * 24) == c.start * 24 for c in cuts)


def test_plan_cuts_never_cuts_through_a_cue_and_skips_what_is_too_short():
    cue = Cue(start=6.0, end=8.0, text="speech")
    cuts = plan_cuts([(5.0, 8.0)], [cue], padding=0.25, min_cut=0.5, fps=24, duration=10.0)
    assert [(c.start, c.end) for c in cuts] == [(5.25, 6.0)]  # only the part before the cue is cut
    assert plan_cuts([(0, 0.6)], [], padding=0.25, min_cut=0.5, fps=24, duration=10.0) == []


def test_interval_helpers():
    assert subtract([(0, 10)], [(2, 3), (8, 9)]) == [(0, 2), (3, 8), (9, 10)]
    assert intersect([(0, 5), (6, 9)], [(4, 7)]) == [(4, 5), (6, 7)]
    assert merge([(4, 6), (0, 1), (1.0, 2)]) == [(0, 2), (4, 6)]


def test_time_map_translates_original_to_edited_time():
    tmap = TimeMap([Cut(start=2, end=4), Cut(start=6, end=7), Cut(start=8, end=9, enabled=False)], 10.0)
    assert tmap.kept == [(0, 2), (4, 6), (7, 10)] and tmap.has_cuts
    assert tmap.edited_duration == 7 and tmap.cut_duration == 3
    assert (tmap.to_edited(1), tmap.to_edited(3), tmap.to_edited(5), tmap.to_edited(8)) == (1, 2, 3, 5)
    assert tmap.to_original(5) == 8 and tmap.to_original(0) == 0 and tmap.to_original(7) == 10
    assert tmap.remap(1, 5) == [(1, 2), (2, 3)] and tmap.remap(2.5, 3.5) == []
    assert not TimeMap([], 10).has_cuts and TimeMap([], 10).to_edited(4) == 4


# ----- subtitles ------------------------------------------------------------------------------------
def test_build_cues_break_on_sentences_and_length():
    def words(*texts, start=0.0, step=0.3):
        return [Word(text=t, start=start + i * step, end=start + (i + 1) * step - 0.05) for i, t in enumerate(texts)]

    def segment(ws):
        return Segment(start=ws[0].start, end=ws[-1].end, text=" ".join(w.text for w in ws), words=ws)

    seg = segment(words("One", "two", "three.", "Four", "five", "six.", "Seven", "eight", "nine", "ten", "eleven."))
    cues = build_cues(Transcript(segments=[seg]), max_chars=42, max_lines=2, max_cue=6.0, min_cue=1.0, gap=0.08)
    assert [c.text for c in cues] == ["One two three.", "Four five six.", "Seven eight nine ten eleven."]
    assert cues[0].end == pytest.approx(0.82)  # held to the minimum length, but the next cue starts at 0.9
    long = segment(words(*["word"] * 20))
    cues = build_cues(Transcript(segments=[long]), max_chars=10, max_lines=1, max_cue=6.0, min_cue=0.2, gap=0.0)
    assert all(len(c.text) <= 10 for c in cues) and len(cues) == 10 and cues[0].text == "word word"


def test_build_cues_without_word_timestamps_use_the_segments():
    transcript = fake_transcript()
    for seg in transcript.segments:
        seg.words = []
    cues = build_cues(transcript)
    assert [c.text for c in cues] == ["A lighthouse stands on the cliff.", "Waves crash below."]
    assert (cues[0].start, cues[0].end) == (1.0, 3.6)


def test_writers_format_times_and_styles():
    assert to_srt([(1.5, 3.25, "Hi\nthere")]) == "1\n00:00:01,500 --> 00:00:03,250\nHi\nthere\n"
    assert to_vtt([(0, 1.0, "Hi")]) == "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHi\n"
    assert ass_time(3723.456) == "1:02:03.46" and ass_time(-1) == "0:00:00.00"
    assert ass_color("#FF8000") == "&H000080FF"
    style = SubtitleStyle(font="Noto Sans", size=40, bold=True, align=8, margin_v=20)
    ass = to_ass([(1, 2, "{braces} and \\ backslash")], style, 320, 180)
    assert "PlayResX: 320" in ass and "PlayResY: 180" in ass
    assert (
        "Style: Default,Noto Sans,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,8,"
        "40,40,20,1"
        in ass
    )
    assert ass.rstrip().endswith("Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,\\{braces\\} and \\\\ backslash")


# ----- the filter graph ------------------------------------------------------------------------------
def test_filter_graph_with_cuts_images_and_subtitles():
    tmap = TimeMap([Cut(start=4, end=6)], 10.0)
    doc = EditDoc(insertions=[Insertion(at=2, duration=1.5, asset="a.png"), Insertion(at=7, duration=2, mode="pip")])
    subs = subtitles_for(doc, tmap)
    assert subs.burned and not subs.soft
    work = Path("/tmp/opencode/x")
    overlays = overlays_of(doc, tmap, work)  # no files there: only the structure matters here
    graph = filter_graph(INFO, tmap, overlays, doc.settings, "final", subs)
    assert "[0:v]trim=0:4,setpts=PTS-STARTPTS[v0]" in graph and "[0:a]atrim=0:4,asetpts=PTS-STARTPTS[a0]" in graph
    assert "[0:v]trim=6:10,setpts=PTS-STARTPTS[v1]" in graph and "concat=n=2:v=1:a=1[base][a0]" in graph
    assert graph.endswith("[a0]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]")
    assert "ass=subs.ass[vout]" in graph and "scale=640:-2" not in graph


def test_filter_graph_images_modes_and_audio_options(tmp_path):
    for name in ("a.png", "b.png"):
        make_image(tmp_path / name, (64, 36))
    tmap = TimeMap([], 10.0)
    doc = EditDoc(
        settings=EditSettings(subtitles=False, ken_burns=False, pip_margin=20, loudnorm=False, highpass=80),
        insertions=[
            Insertion(at=2, duration=1.5, asset="a.png"),
            Insertion(at=7, duration=2, mode="pip", position="tl", asset="b.png", fade=False),
        ],
    )
    overlays = overlays_of(doc, tmap, tmp_path)
    assert [(o.at, round(o.duration, 2), o.mode, o.position) for o in overlays] == [
        (2, 1.5, "insert", "br"),
        (7, 2, "pip", "tl"),
    ]
    graph = filter_graph(INFO, tmap, overlays, doc.settings, "preview", subtitles_for(doc, tmap))
    assert "zoompan" not in graph and "scale=320:180,format=rgba,fade=t=in:st=0:d=0.3:alpha=1" in graph
    assert "[1:v]scale=640:360:force_original_aspect_ratio=increase,crop=640:360" in graph
    assert "setpts=PTS+2/TB[img1]" in graph and "overlay=0:0:eof_action=pass:enable='between(t,2,3.5)'[v1]" in graph
    assert "scale=102:-2,drawbox=x=0:y=0:w=iw:h=ih:color=white@0.9:t=2,format=rgba,setpts=PTS+7/TB[img2]" in graph
    assert "overlay=20:20:eof_action=pass:enable='between(t,7,9)'[v2]" in graph
    assert "[v2]scale=640:-2[small];[small]null[vout]" in graph and "[a0]highpass=f=80[aout]" in graph


def test_filter_graph_without_anything_passes_through():
    tmap = TimeMap([], 10.0)
    doc = EditDoc(settings=EditSettings(subtitles=False, loudnorm=False))
    graph = filter_graph(INFO, tmap, [], doc.settings, "final", subtitles_for(doc, tmap))
    assert graph == "[0:v]null[base];[0:a]anull[a0];[base]null[vout];[a0]anull[aout]"


def test_subtitles_are_clipped_to_what_survives_the_cuts():
    tmap = TimeMap([Cut(start=2, end=3), Cut(start=5, end=6)], 10.0)
    doc = EditDoc(
        cues=[
            Cue(start=1, end=4, text="straddles"),
            Cue(start=5, end=6, text="inside the cut"),
            Cue(start=5.5, end=7, text="half"),
            Cue(start=8, end=9, text="later", enabled=False),
            Cue(start=1.2, end=1.3, text="too short"),
        ]
    )
    assert subtitles_for(doc, tmap).lines == [(1, 2, "straddles"), (2, 3, "straddles"), (4, 5, "half")]


def test_overlays_skip_missing_files_and_cut_moments(tmp_path):
    make_image(tmp_path / "there.png")
    (tmp_path / "broken.png").write_bytes(b"nope")
    tmap = TimeMap([Cut(start=4, end=6)], 10.0)
    doc = EditDoc(
        insertions=[
            Insertion(at=2, duration=1, asset="missing.png"),
            Insertion(at=4.5, duration=1, asset="there.png"),
            Insertion(at=7, duration=1, asset="there.png", status="suggested"),
            Insertion(at=1, duration=1, asset="there.png"),
        ]
    )
    assert [(o.at, o.duration) for o in overlays_of(doc, tmap, tmp_path)] == [(1, 1)]
    doc.insertions.append(Insertion(at=8, duration=1, asset="broken.png"))
    with pytest.raises(RenderError, match=r"broken\.png is not a readable image"):
        overlays_of(doc, tmap, tmp_path)


def test_settings_version_follows_what_changes_the_film():
    doc = EditDoc(cuts=[Cut(start=1, end=2)], cues=[Cue(start=3, end=4, text="a")])
    version = settings_version(doc)
    assert settings_version(EditDoc(cuts=[Cut(start=1, end=2)], cues=[Cue(start=3, end=4, text="a")])) == version
    doc.cues[0].text = "b"
    assert settings_version(doc) != version
    version = settings_version(doc)
    doc.cuts[0].enabled = False  # an unticked cut changes the film...
    assert settings_version(doc) != version
    doc.render = None  # ...but the render record itself does not
    version = settings_version(doc)
    doc.source_version = "changed"
    assert settings_version(doc) == version


# ----- suggestions -----------------------------------------------------------------------------------
def test_parse_suggestions_validates_what_the_llm_says():
    cues = [
        Cue(start=1.0, end=3.6, text="A lighthouse stands on the cliff."),
        Cue(start=6.0, end=8.0, text="Waves crash below."),
    ]
    reply = """Here you go:
```json
[{"at": 1.4, "duration": 3, "mode": "insert", "reason": "the lighthouse", "prompt": "A lighthouse at dusk",
  "asset": "tower.png"},
 {"at": 6.0, "duration": 99, "mode": "pip", "reason": "waves", "prompt": "Waves on rocks", "asset": "nope.png"},
 {"at": 6.5, "duration": 2, "mode": "pip", "reason": "overlaps the other pip", "prompt": "x"},
 {"at": 40, "reason": "beyond the film", "prompt": "x"},
 {"at": "soon", "reason": "not a time", "prompt": "x"},
 "not an object"]
```"""
    found = parse_suggestions(reply, cues, 10.0, {"tower.png"}, 4.0)
    assert [(i.at, i.duration, i.mode, i.asset, i.status) for i in found] == [
        (1.0, 3.0, "insert", "tower.png", "suggested"),
        (6.0, 4.0, "pip", None, "suggested"),
    ]
    assert found[0].reason == "the lighthouse" and found[1].duration == 4.0  # 99 clamped to what is left of the film
    assert snap_to_cue(7.0, cues) == 6.0 and snap_to_cue(9.9, cues) == 9.9


def test_parse_suggestions_needs_a_json_list():
    for reply in ("I would add images at 2 s and 5 s.", '{"at": 2}'):
        with pytest.raises(SuggestError):
            parse_suggestions(reply, [], 10, set(), 4)
    assert parse_suggestions("[]", [], 10, set(), 4) == []
    many = [{"at": float(i), "duration": 1, "prompt": "x"} for i in range(20)]
    assert len(parse_suggestions(json.dumps(many), [], 100, set(), 4)) == 8


# ----- images ----------------------------------------------------------------------------------------
def test_normalize_image_checks_and_reencodes():
    rgb, png = io.BytesIO(), io.BytesIO()
    Image.new("RGB", (10, 10), (1, 2, 3)).save(rgb, "PNG")
    Image.new("RGBA", (10, 10), (1, 2, 3, 120)).save(png, "PNG")
    data, ext = normalize_image(rgb.getvalue())
    assert ext == ".jpg" and Image.open(io.BytesIO(data)).format == "JPEG"
    data, ext = normalize_image(png.getvalue())
    assert ext == ".png" and Image.open(io.BytesIO(data)).mode == "RGBA"
    with pytest.raises(ImageError, match="not a usable image"):
        normalize_image(b"not an image at all")


def test_image_helpers(tmp_path):
    assert aspect_for(1920, 1080) == "16:9" and aspect_for(1080, 1920) == "9:16" and aspect_for(1000, 1000) == "1:1"
    assert asset_name_for("A red lighthouse, at dusk!", ".jpg") == "a-red-lighthouse-at-dusk.jpg"
    make_image(tmp_path / "a.png", (30, 20))
    make_image(tmp_path / "b.jpg", (40, 10))
    (tmp_path / "broken.png").write_bytes(b"nope")
    (tmp_path / "model.glb").write_bytes(b"glb")
    assert project_images(tmp_path) == [("a.png", 30, 20), ("b.jpg", 40, 10)]
