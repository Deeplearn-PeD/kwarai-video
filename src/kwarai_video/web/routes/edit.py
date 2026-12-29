"""The editing stage of a film: transcribing its audio, cutting the silences, subtitles, inserted images, and
rendering the edited film. Every decision lives in `edit/edit.yaml`; this is the UI for it."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, cast

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

from ...edit.images import ImageError, asset_name_for, download_image, normalize_image
from ...edit.jobs import FILM, EditBusy, EditJobRunner
from ...edit.models import (
    MODE_LABELS,
    PIP_LABELS,
    SOURCE_LABELS,
    SUBTITLE_MODE_LABELS,
    Cue,
    Cut,
    EditDoc,
    EditSettings,
    Insertion,
    InsertMode,
    InsertStatus,
    PipPosition,
    Quality,
    SilenceReport,
    Transcript,
)
from ...edit.render import settings_version
from ...edit.silence import TimeMap
from ...edit.subtitles import build_cues, cues_as_lines, to_srt
from ...media import IMAGE_EXTS, MediaInfo, MediaKind, probe
from ...store import EditBroken, Workspace, file_stamp
from ..deps import WS, EditJobs, load_project
from ..flash import back
from ..forms import StaleForm, check_rev, first_error
from ..templating import render

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
STALE_EDIT = ("The edit was changed elsewhere since you opened this page (another tab, a job that finished, or "
              "an edit to edit.yaml), so your change was not saved. Reload the page to see its current state.")
LANGUAGES = [("", "Detect automatically"), ("en", "English"), ("pt", "Portuguese"), ("es", "Spanish"),
             ("fr", "French"), ("de", "German"), ("it", "Italian"), ("ja", "Japanese"), ("ko", "Korean"),
             ("zh", "Chinese"), ("ru", "Russian"), ("ar", "Arabic"), ("hi", "Hindi"), ("nl", "Dutch")]
ALIGNMENTS = {2: "bottom centre", 1: "bottom left", 3: "bottom right", 8: "top centre", 7: "top left",
              9: "top right"}
KIND_LABELS = {"transcribe": "Transcribing", "silence": "Detecting silence", "suggest": "Suggesting images",
               "generate": "Generating an image", "render": "Rendering"}
TRANSCRIPT_FILE, SILENCE_FILE = "transcript.json", "silence.json"


class Reject(Exception):
    """Stops an edit with a message for the user; nothing is saved."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


# ----- reading the edit ----------------------------------------------------------------------
def load_doc(ws: Workspace, slug: str) -> EditDoc:
    try:
        return ws.load_edit(slug)
    except EditBroken as exc:
        raise HTTPException(409, f"edit/edit.yaml of '{exc.slug}' cannot be read: {exc.error}. "
                                 f"Fix the file ({exc.path}) or delete it and reload.") from None


def film_of(ws: Workspace, slug: str) -> Path | None:
    film = ws.exports_file(slug, FILM)
    return film if film.is_file() else None


def film_info(ws: Workspace, slug: str) -> MediaInfo | None:
    film = film_of(ws, slug)
    if film is None:
        return None
    info = probe(film, MediaKind.VIDEO)
    return None if info.error or not info.duration else info


def is_stale(ws: Workspace, slug: str, doc: EditDoc) -> bool:
    """Whether the film was stitched again since the edit analysed it."""
    return bool(doc.source_version) and file_stamp(ws.exports_file(slug, FILM)) != doc.source_version


def project_image_names(ws: Workspace, slug: str) -> list[str]:
    assets = ws.assets_dir(slug)
    return [p.name for p in sorted(assets.iterdir()) if p.suffix.lower() in IMAGE_EXTS] if assets.is_dir() else []


def context(request: Request, ws: Workspace, slug: str, edit_jobs: EditJobRunner, err: str | None = None) -> dict:
    """Everything the editing page shows."""
    project = load_project(ws, slug)
    doc = load_doc(ws, slug)
    info = film_info(ws, slug)
    transcript = ws.load_edit_json(slug, TRANSCRIPT_FILE, Transcript)
    report = ws.load_edit_json(slug, SILENCE_FILE, SilenceReport)
    job = edit_jobs.active(slug)
    last = edit_jobs.latest(slug)
    return {
        "project": project, "doc": doc, "info": info, "transcript": transcript, "report": report,
        "film_url": f"/files/{slug}/{FILM}" if film_of(ws, slug) is not None else None,
        "stale": is_stale(ws, slug, doc), "rev": ws.edit_version(slug),
        "job": job, "job_label": KIND_LABELS.get(job.kind, job.kind) if job else None,
        "last_failure": last if (last is not None and last.state == "failed" and job is None) else None,
        "images": project_image_names(ws, slug),
        "shown_cues": sum(1 for c in doc.cues if c.enabled and c.text.strip()),
        "accepted_count": len(doc.accepted()),
        "tmap": TimeMap(doc.enabled_cuts(), info.duration or 0.0) if info else None,
        "timeline": timeline(doc, transcript, report, info.duration) if info else None,
        "mode_labels": MODE_LABELS, "pip_labels": PIP_LABELS, "source_labels": SOURCE_LABELS,
        "subtitle_mode_labels": SUBTITLE_MODE_LABELS, "languages": LANGUAGES, "alignments": ALIGNMENTS,
        "outdated": bool(doc.render) and doc.render.settings_version != settings_version(doc),
        "err": err,
    }


def edit_url(slug: str, where: str = "") -> str:
    return f"/p/{slug}/edit" + (f"#{where}" if where else "")


def page(request: Request, ws: Workspace, slug: str, edit_jobs: EditJobRunner, err: str | None = None):
    return render(request, "edit.html", **context(request, ws, slug, edit_jobs, err))


def _number(value, default: float, name: str, low: float, high: float) -> float:
    """A number from a form field; a field left out or empty means `default`."""
    text = "" if value is None else str(value).strip()
    try:
        number = float(text or default)
    except ValueError:
        raise Reject(f"{name} must be a number") from None
    if not low <= number <= high:
        raise Reject(f"{name} must be between {low:g} and {high:g}")
    return number


def insertion_or_404(doc: EditDoc, insertion_id: str) -> Insertion:
    insertion = next((i for i in doc.insertions if i.id == insertion_id), None)
    if insertion is None:
        raise HTTPException(404, "insertion not found")
    return insertion


# ----- the timeline strip: an SVG whose blocks seek the player --------------------------------
def timeline(doc: EditDoc, transcript: Transcript | None, report: SilenceReport | None, duration: float | None):
    """The lanes of the timeline strip, with x positions in a 1000-unit viewBox."""
    if not duration:
        return None
    width = 1000.0

    def block(start: float, end: float, **more) -> dict:
        lo, hi = max(0.0, start), min(duration, end)
        return {"x": round(width * lo / duration, 1), "w": round(max(width * (hi - lo) / duration, 0.8), 1),
                "start": round(lo, 2), "end": round(hi, 2), **more}

    step = next((s for s in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600) if duration / s <= 12), 900)
    ticks = [{"x": round(width * t / duration, 1), "label": t} for t in range(0, int(duration) + 1, step)]
    return {
        "ticks": ticks,
        "speech": [block(s.start, s.end, text=s.text) for s in (transcript.segments if transcript else [])
                   if s.end > s.start],
        "silences": [block(s.start, s.end) for s in (report.silences if report else [])],
        "cuts": [block(c.start, c.end, enabled=c.enabled, manual=c.manual, id=c.id)
                 for c in doc.cuts if c.end > c.start],
        "insertions": [block(i.at, i.end, status=i.status, mode=i.mode, id=i.id, prompt=i.prompt)
                       for i in doc.insertions],
        "cues": [block(c.start, c.end) for c in doc.cues if c.text.strip()],
    }


# ----- pages and streams -----------------------------------------------------------------------
@router.get("/p/{slug}/edit", response_class=HTMLResponse)
def edit_page(request: Request, ws: WS, slug: str, edit_jobs: EditJobs):
    load_project(ws, slug)
    err = "Stitch the film first: the edit works on final.mp4" if film_of(ws, slug) is None else None
    return page(request, ws, slug, edit_jobs, err)


@router.get("/p/{slug}/edit/panels", response_class=HTMLResponse)
def panels(request: Request, ws: WS, slug: str, edit_jobs: EditJobs):
    """The whole editing stage, swapped in when a job finishes."""
    load_project(ws, slug)
    return render(request, "_edit_stage.html", **context(request, ws, slug, edit_jobs))


@router.get("/p/{slug}/edit/jobs/{job_id}/events")
async def job_events(request: Request, slug: str, job_id: str, ws: WS, edit_jobs: EditJobs):
    job = edit_jobs.get(job_id)
    if job is None or job.slug != slug:
        raise HTTPException(404, "no such job (the app may have been restarted since)")
    return StreamingResponse(edit_jobs.events(job), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/p/{slug}/edit/jobs/{job_id}/cancel")
async def cancel_job(request: Request, slug: str, job_id: str, ws: WS, edit_jobs: EditJobs):
    load_project(ws, slug)
    job = edit_jobs.get(job_id)
    if job is None or job.slug != slug:
        raise HTTPException(404, "no such job (the app may have been restarted since)")
    cancelled = await edit_jobs.cancel(job_id)
    if request.headers.get("x-fetch"):
        return JSONResponse({"ok": cancelled, "job": job.snapshot()})
    return back(edit_url(slug), msg="Cancelled" if cancelled else None,
                warn=None if cancelled else "Nothing to cancel: the job had already finished")


# ----- transcribing ------------------------------------------------------------------------------
@router.post("/p/{slug}/edit/transcribe")
async def transcribe(request: Request, ws: WS, slug: str, edit_jobs: EditJobs,
                     language: Annotated[str, Form()] = ""):
    project = load_project(ws, slug)
    if film_of(ws, slug) is None:
        return back(edit_url(slug), err="Stitch the film first: the edit works on final.mp4")
    available, detail = edit_jobs.transcriber.status()
    if not available:
        return back(edit_url(slug), err=f"Speech to text is not available: {detail}")
    language = language if language in {code for code, _ in LANGUAGES if code} else ""
    with ws.editing(slug) as doc:
        doc.language = language or None
    try:
        job = await edit_jobs.transcribe(project, language or None)
    except EditBusy as exc:
        return back(edit_url(slug), err=str(exc))
    if request.headers.get("x-fetch"):
        return JSONResponse({"job": job.snapshot()}, status_code=202)
    return back(edit_url(slug), msg="Transcription started; the transcript appears when it is done")


@router.get("/p/{slug}/edit/transcript.srt")
def transcript_srt(ws: WS, slug: str):
    """The subtitles of the original film, for another player or platform."""
    load_project(ws, slug)
    doc = load_doc(ws, slug)
    return Response(to_srt(cues_as_lines(doc.cues)), media_type="application/x-subrip",
                    headers={"Content-Disposition": f'attachment; filename="{slug}-original.srt"'})


# ----- silence ------------------------------------------------------------------------------------
@router.post("/p/{slug}/edit/silence")
async def detect_silence(request: Request, ws: WS, slug: str, edit_jobs: EditJobs):
    """Detect the silences with the settings in the form (the "Save & detect" button of the silence panel)."""
    project = load_project(ws, slug)
    form = await request.form()
    if film_of(ws, slug) is None:
        return back(edit_url(slug, "silence"), err="Stitch the film first: the edit works on final.mp4")
    if rejected := save_settings_response(ws, slug, form, "silence"):
        return rejected
    doc = load_doc(ws, slug)
    needs_transcript = doc.settings.silence_source in ("voice", "both")
    if needs_transcript and ws.load_edit_json(slug, TRANSCRIPT_FILE, Transcript) is None:
        return back(edit_url(slug, "silence"), err="Transcribe the film first: voice gaps come from the transcript")
    try:
        job = await edit_jobs.detect(project)
    except EditBusy as exc:
        return back(edit_url(slug, "silence"), err=str(exc))
    if request.headers.get("x-fetch"):
        return JSONResponse({"job": job.snapshot()}, status_code=202)
    return back(edit_url(slug, "silence"), msg="Detecting silence; the cuts appear when it is done")


@router.post("/p/{slug}/edit/cuts")
async def save_cuts(request: Request, ws: WS, slug: str, rev: Annotated[str, Form()] = "",
                    new_start: Annotated[str, Form()] = "", new_end: Annotated[str, Form()] = ""):
    form = await request.form()
    try:
        with ws.editing(slug) as doc:
            check_rev(form, ws.edit_version(slug), STALE_EDIT)
            for cut in doc.cuts:
                if f"cut_{cut.id}_present" not in form:
                    continue
                cut.start = _number(form.get(f"cut_{cut.id}_start"), cut.start, "Cut start", 0, 1e6)
                cut.end = _number(form.get(f"cut_{cut.id}_end"), cut.end, "Cut end", 0, 1e6)
                if cut.end <= cut.start:
                    raise Reject("A cut must end after it starts")
                cut.enabled = f"cut_{cut.id}" in form
            if str(new_start).strip() and str(new_end).strip():
                start = _number(new_start, 0, "Cut start", 0, 1e6)
                end = _number(new_end, 0, "Cut end", 0, 1e6)
                if end <= start:
                    raise Reject("A cut must end after it starts")
                doc.cuts.append(Cut(start=start, end=end, manual=True))
            doc.cuts.sort(key=lambda c: c.start)
    except StaleForm as exc:
        return back(edit_url(slug, "silence"), err=str(exc))
    except Reject as exc:
        return back(edit_url(slug, "silence"), err=exc.message)
    return back(edit_url(slug, "silence"), msg="Cuts saved")


@router.post("/p/{slug}/edit/cuts/{cut_id}/delete")
def delete_cut(request: Request, ws: WS, slug: str, cut_id: str):
    with ws.editing(slug) as doc:
        doc.cuts = [c for c in doc.cuts if c.id != cut_id]
    return back(edit_url(slug, "silence"), msg="Cut removed")


# ----- settings -----------------------------------------------------------------------------------
def settings_from_form(form, current: EditSettings) -> dict:
    """The settings form as field values (strings: pydantic checks them), with the current value as default."""

    def text(name, old):
        return str(form.get(name, old))

    def flag(name, old):
        return form[name] in ("on", "true", "1") if f"{name}_present" in form else old

    style = current.style
    return {
        "silence_source": text("silence_source", current.silence_source),
        "silence_db": text("silence_db", current.silence_db),
        "min_silence": text("min_silence", current.min_silence),
        "padding": text("padding", current.padding),
        "subtitles": flag("subtitles", current.subtitles),
        "subtitle_mode": text("subtitle_mode", current.subtitle_mode),
        "max_chars": text("max_chars", current.max_chars),
        "max_lines": text("max_lines", current.max_lines),
        "max_cue": text("max_cue", current.max_cue),
        "min_cue": text("min_cue", current.min_cue),
        "cue_gap": text("cue_gap", current.cue_gap),
        "style": {"font": text("font", style.font), "size": text("size", style.size),
                  "color": text("color", style.color), "outline_color": text("outline_color", style.outline_color),
                  "outline": text("outline", style.outline), "shadow": text("shadow", style.shadow),
                  "bold": flag("bold", style.bold), "margin_v": text("margin_v", style.margin_v),
                  "align": text("align", style.align)},
        "image_duration": text("image_duration", current.image_duration),
        "image_fade": text("image_fade", current.image_fade),
        "ken_burns": flag("ken_burns", current.ken_burns),
        "pip_scale": text("pip_scale", current.pip_scale),
        "pip_margin": text("pip_margin", current.pip_margin),
        "loudnorm": flag("loudnorm", current.loudnorm),
        "highpass": text("highpass", current.highpass),
    }


CUE_RULES = ("max_chars", "max_lines", "max_cue", "min_cue", "cue_gap")


def apply_settings(ws: Workspace, slug: str, doc: EditDoc, form) -> None:
    """Save the settings a form carries (fields it leaves out keep their value). Call inside `ws.editing`.
    When the cue rules change, the subtitles are rebuilt from the transcript; the ones typed by hand stay."""
    if not any(k in form for k in settings_from_form(form, doc.settings)):
        return
    doc.settings = EditSettings.model_validate(settings_from_form(form, doc.settings))
    if any(k in form for k in CUE_RULES):
        transcript = ws.load_edit_json(slug, TRANSCRIPT_FILE, Transcript)
        if transcript is not None:
            s = doc.settings
            doc.cues = sorted([*(c for c in doc.cues if c.manual), *build_cues(
                transcript, s.max_chars, s.max_lines, s.max_cue, s.min_cue, s.cue_gap)], key=lambda c: c.start)


def save_settings_response(ws: Workspace, slug: str, form, where: str):
    """Apply the settings a form carries (fields it leaves out keep their value) and answer a redirect with
    a toast; `None` when everything is fine. A form may also say where to return (`where`)."""
    where = str(form.get("where") or where)
    if where not in ("silence", "subtitles", "images", "settings", "render", "transcript"):
        where = "settings"
    try:
        with ws.editing(slug) as doc:
            check_rev(form, ws.edit_version(slug), STALE_EDIT)
            apply_settings(ws, slug, doc, form)
    except StaleForm as exc:
        return back(edit_url(slug, where), err=str(exc))
    except ValueError as exc:
        return back(edit_url(slug, where), err=first_error(exc))
    return None


@router.post("/p/{slug}/edit/settings")
async def save_settings(request: Request, ws: WS, slug: str):
    form = await request.form()
    if rejected := save_settings_response(ws, slug, form, "settings"):
        return rejected
    return back(edit_url(slug, str(form.get("where") or "settings")), msg="Settings saved")


# ----- subtitles ---------------------------------------------------------------------------------
@router.post("/p/{slug}/edit/cues")
async def save_cues(request: Request, ws: WS, slug: str, rev: Annotated[str, Form()] = "",
                    new_start: Annotated[str, Form()] = "", new_end: Annotated[str, Form()] = "",
                    new_text: Annotated[str, Form()] = ""):
    form = await request.form()
    try:
        with ws.editing(slug) as doc:
            check_rev(form, ws.edit_version(slug), STALE_EDIT)
            for cue in doc.cues:
                if f"cue_{cue.id}_present" not in form:
                    continue
                cue.text = str(form.get(f"cue_{cue.id}_text", cue.text)).strip()
                cue.enabled = f"cue_{cue.id}" in form
                cue.start = _number(form.get(f"cue_{cue.id}_start"), cue.start, "Start", 0, 1e6)
                cue.end = _number(form.get(f"cue_{cue.id}_end"), cue.end, "End", 0, 1e6)
                if cue.end <= cue.start:
                    raise Reject("A subtitle must end after it starts")
            if str(new_text).strip() and str(new_start).strip() and str(new_end).strip():
                start = _number(new_start, 0, "Start", 0, 1e6)
                end = _number(new_end, 0, "End", 0, 1e6)
                if end <= start:
                    raise Reject("A subtitle must end after it starts")
                doc.cues.append(Cue(start=start, end=end, text=new_text.strip(), manual=True))
                doc.cues.sort(key=lambda c: c.start)
    except StaleForm as exc:
        return back(edit_url(slug, "subtitles"), err=str(exc))
    except Reject as exc:
        return back(edit_url(slug, "subtitles"), err=exc.message)
    return back(edit_url(slug, "subtitles"), msg="Subtitles saved")


@router.post("/p/{slug}/edit/cues/rebuild")
async def rebuild_cues(request: Request, ws: WS, slug: str):
    """New cues from the transcript with the settings in the form ("Save & rebuild"); the ones typed by hand stay."""
    transcript = ws.load_edit_json(slug, TRANSCRIPT_FILE, Transcript)
    if transcript is None:
        return back(edit_url(slug, "subtitles"), err="There is no transcript to build subtitles from")
    form = await request.form()
    try:
        with ws.editing(slug) as doc:
            check_rev(form, ws.edit_version(slug), STALE_EDIT)
            apply_settings(ws, slug, doc, form)
            s = doc.settings
            doc.cues = sorted([*(c for c in doc.cues if c.manual), *build_cues(
                transcript, s.max_chars, s.max_lines, s.max_cue, s.min_cue, s.cue_gap)], key=lambda c: c.start)
            count = len(doc.cues)
    except StaleForm as exc:
        return back(edit_url(slug, "subtitles"), err=str(exc))
    except ValueError as exc:
        return back(edit_url(slug, "subtitles"), err=first_error(exc))
    return back(edit_url(slug, "subtitles"), msg=f"Rebuilt {count} subtitles from the transcript")


@router.post("/p/{slug}/edit/cues/{cue_id}/delete")
def delete_cue(request: Request, ws: WS, slug: str, cue_id: str):
    with ws.editing(slug) as doc:
        doc.cues = [c for c in doc.cues if c.id != cue_id]
    return back(edit_url(slug, "subtitles"), msg="Subtitle removed")


# ----- inserted images ---------------------------------------------------------------------------
@router.post("/p/{slug}/edit/suggest")
async def suggest(request: Request, ws: WS, slug: str, edit_jobs: EditJobs,
                  instructions: Annotated[str, Form()] = ""):
    project = load_project(ws, slug)
    if film_of(ws, slug) is None:
        return back(edit_url(slug), err="Stitch the film first: the edit works on final.mp4")
    if not edit_jobs.suggester.ready:
        return back(edit_url(slug, "images"), err="The LLM is not configured; set LLM_API_KEY in .env")
    if ws.load_edit_json(slug, TRANSCRIPT_FILE, Transcript) is None:
        return back(edit_url(slug, "images"), err="Transcribe the film first: the suggestions come from what is said")
    try:
        job = await edit_jobs.suggest(project, instructions)
    except EditBusy as exc:
        return back(edit_url(slug, "images"), err=str(exc))
    if request.headers.get("x-fetch"):
        return JSONResponse({"job": job.snapshot()}, status_code=202)
    return back(edit_url(slug, "images"), msg="The LLM is reading the transcript; suggestions appear when it is done")


@router.post("/p/{slug}/edit/insertions")
def add_insertion(request: Request, ws: WS, slug: str, rev: Annotated[str, Form()] = "",
                  at: Annotated[str, Form()] = "", duration: Annotated[str | None, Form()] = None,
                  asset: Annotated[str | None, Form()] = "", prompt: Annotated[str | None, Form()] = ""):
    try:
        doc = load_doc(ws, slug)
        start = _number(at, 0, "Start", 0, 1e6)
        length = _number(duration, doc.settings.image_duration, "Duration", 0.5, 120)
        with ws.editing(slug) as doc:
            check_rev({"rev": rev}, ws.edit_version(slug), STALE_EDIT)
            asset = (asset or "").strip()
            doc.insertions.append(Insertion(at=start, duration=length,
                                            asset=asset if (ws.assets_dir(slug) / asset).is_file() else None,
                                            prompt=(prompt or "").strip()))
    except StaleForm as exc:
        return back(edit_url(slug, "images"), err=str(exc))
    except Reject as exc:
        return back(edit_url(slug, "images"), err=exc.message)
    return back(edit_url(slug, "images"), msg="Image insertion added")


@router.post("/p/{slug}/edit/insertions/{insertion_id}")
async def update_insertion(request: Request, ws: WS, slug: str, insertion_id: str, rev: Annotated[str, Form()] = ""):
    form = await request.form()
    try:
        with ws.editing(slug) as doc:
            check_rev(form, ws.edit_version(slug), STALE_EDIT)
            ins = insertion_or_404(doc, insertion_id)
            if "at" in form:
                ins.at = _number(form["at"], ins.at, "Start", 0, 1e6)
            if "duration" in form:
                ins.duration = _number(form["duration"], ins.duration, "Duration", 0.5, 120)
            if str(form.get("mode")) in MODE_LABELS:
                ins.mode = cast(InsertMode, str(form["mode"]))
            if str(form.get("position")) in PIP_LABELS:
                ins.position = cast(PipPosition, str(form["position"]))
            if "prompt" in form:
                ins.prompt = str(form["prompt"]).strip()
            if "fade_present" in form:
                ins.fade = "fade" in form
            if "asset" in form:
                asset = str(form["asset"])
                ins.asset = asset if asset and (ws.assets_dir(slug) / asset).is_file() else None
            if str(form.get("status")) in ("accepted", "dismissed", "suggested"):
                ins.status = cast(InsertStatus, str(form["status"]))
    except StaleForm as exc:
        return back(edit_url(slug, "images"), err=str(exc))
    except Reject as exc:
        return back(edit_url(slug, "images"), err=exc.message)
    return back(edit_url(slug, "images"), msg="Image insertion saved")


@router.post("/p/{slug}/edit/insertions/{insertion_id}/delete")
def delete_insertion(request: Request, ws: WS, slug: str, insertion_id: str):
    with ws.editing(slug) as doc:
        doc.insertions = [i for i in doc.insertions if i.id != insertion_id]
    return back(edit_url(slug, "images"), msg="Image insertion removed")


def _store_image(ws: Workspace, slug: str, insertion_id: str, data: bytes, filename: str, prompt: str) -> str:
    """Check an image, keep it as a project asset and use it for the insertion. Returns the asset's name."""
    checked, ext = normalize_image(data)
    name = ws.import_asset(slug, asset_name_for(prompt or Path(filename).stem, ext), checked)
    with ws.editing(slug) as doc:
        ins = insertion_or_404(doc, insertion_id)
        ins.asset, ins.status = name, "accepted"
        if prompt and not ins.prompt:
            ins.prompt = prompt
    return name


@router.post("/p/{slug}/edit/insertions/{insertion_id}/upload")
async def upload_image(request: Request, ws: WS, slug: str, insertion_id: str,
                       file: Annotated[UploadFile, File()], prompt: Annotated[str, Form()] = ""):
    data = await file.read(50 * 1024 * 1024 + 1)
    if len(data) > 50 * 1024 * 1024:
        return back(edit_url(slug, "images"), err="That file is larger than 50 MB")
    try:
        name = _store_image(ws, slug, insertion_id, data, file.filename or "image", prompt)
    except ImageError as exc:
        return back(edit_url(slug, "images"), err=str(exc))
    except HTTPException:
        return back(edit_url(slug, "images"), err="That insertion no longer exists")
    return back(edit_url(slug, "images"), msg=f"Using {name}")


@router.post("/p/{slug}/edit/insertions/{insertion_id}/url")
async def image_from_url(request: Request, ws: WS, slug: str, insertion_id: str,
                         url: Annotated[str, Form()], prompt: Annotated[str, Form()] = ""):
    try:
        data = await download_image(url.strip())
        name = _store_image(ws, slug, insertion_id, data, url.strip().split("?")[0].rstrip("/").rsplit("/", 1)[-1],
                            prompt)
    except ImageError as exc:
        return back(edit_url(slug, "images"), err=str(exc))
    except HTTPException:
        return back(edit_url(slug, "images"), err="That insertion no longer exists")
    return back(edit_url(slug, "images"), msg=f"Downloaded {name}")


@router.post("/p/{slug}/edit/insertions/{insertion_id}/generate")
async def generate_image(request: Request, ws: WS, slug: str, insertion_id: str, edit_jobs: EditJobs,
                         prompt: Annotated[str, Form()] = ""):
    project = load_project(ws, slug)
    available, detail = edit_jobs.image_maker.status()
    if not available:
        return back(edit_url(slug, "images"), err=f"Images cannot be generated: {detail}")
    if not prompt.strip():
        return back(edit_url(slug, "images"), err="Write a prompt for the image first")
    try:
        job = await edit_jobs.generate(project, insertion_id, prompt)
    except EditBusy as exc:
        return back(edit_url(slug, "images"), err=str(exc))
    if request.headers.get("x-fetch"):
        return JSONResponse({"job": job.snapshot()}, status_code=202)
    return back(edit_url(slug, "images"), msg="Generating the image; it appears on the insertion when it is done")


# ----- rendering ---------------------------------------------------------------------------------
@router.post("/p/{slug}/edit/render")
async def render_edited(request: Request, ws: WS, slug: str, edit_jobs: EditJobs,
                        quality: Annotated[str, Form()] = "preview"):
    project = load_project(ws, slug)
    if film_of(ws, slug) is None:
        return back(edit_url(slug), err="Stitch the film first: the edit works on final.mp4")
    level: Quality = quality if quality in ("preview", "final") else "preview"
    try:
        job = await edit_jobs.render(project, level)
    except EditBusy as exc:
        return back(edit_url(slug, "render"), err=str(exc))
    if request.headers.get("x-fetch"):
        return JSONResponse({"job": job.snapshot()}, status_code=202)
    label = "Rendering the final cut" if level == "final" else "Rendering a preview"
    return back(edit_url(slug, "render"), msg=f"{label} started; it appears here when it is done")
