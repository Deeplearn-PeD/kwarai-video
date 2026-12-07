"""Reading the editor's forms, shared by the routes that save a shot or a project's defaults."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from ..models import Engine, ParamOverrides, Project, RenderOverrides, Shot, ShotMode
from ..store import content_version
from ..validation import normalize_roles

PARAM_FIELDS = ["model", "resolution", "ratio", "duration", "seed"]
BOOL_FIELDS = ["generate_audio", "watermark", "return_last_frame"]
RENDER_FIELDS = ["resolution", "ratio", "duration", "fps", "seed", "blender_engine", "samples"]
PROJECT_FORM_FIELDS = ("name", "description", "script", "default_engine", "default_params", "default_render",
                       "style")


class StaleForm(Exception):
    """The form was filled in from a page that no longer shows the current state of what it edits."""


STALE_SHOT = ("This shot was changed elsewhere since you opened this page (another tab, or an edit to "
              "project.yaml), so your changes were not saved. Reload the page to see its current state.")
STALE_PROJECT = ("The project details were changed elsewhere since you opened this page (another tab, or an edit "
                 "to project.yaml), so your changes were not saved. Reload the page to see its current state.")


def params_from_form(form, inherit: bool) -> dict:
    data: dict = {}
    for f in PARAM_FIELDS:
        v = str(form.get(f, "")).strip()
        if v == "" and inherit:
            continue
        if v != "":
            data[f] = v
    for f in BOOL_FIELDS:
        v = str(form.get(f, "")).strip()
        if inherit:
            if v in ("true", "false"):
                data[f] = v == "true"
        else:
            data[f] = v in ("on", "true")
    return data


def render_from_form(form) -> dict:
    """Render settings use `render_`-prefixed form fields so they can share a form with Seedance params."""
    data: dict = {}
    for f in RENDER_FIELDS:
        v = str(form.get(f"render_{f}", "")).strip()
        if v != "":
            data[f] = v
    return data


def has_params(form) -> bool:
    return any(f in form for f in PARAM_FIELDS + BOOL_FIELDS)


def has_render(form) -> bool:
    return any(f"render_{f}" in form for f in RENDER_FIELDS)


def first_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        e = exc.errors()[0]
        return str(e.get("msg", exc)).removeprefix("Value error, ")
    return str(exc)


def safe_render(shot: Shot, project: Project):
    try:
        return shot.render.merged(project.default_render)
    except ValueError:
        return None


def safe_merge(shot: Shot, project: Project):
    try:
        return shot.params.merged(project.default_params)
    except ValueError:
        return None


def shot_rev(shot: Shot) -> str:
    """Identifies the state of everything the shot form edits (not which take is selected: that changes on its
    own when a render finishes, and must not make the open form look stale)."""
    return content_version(shot.model_dump_json(exclude={"selected_run"}).encode())


def project_rev(project: Project) -> str:
    """Identifies the state of everything the project details / defaults forms edit."""
    return content_version(project.model_dump_json(include=set(PROJECT_FORM_FIELDS)).encode())


def check_rev(form, current: str, message: str) -> None:
    sent = str(form.get("rev", "") or "")
    if sent and sent != current:
        raise StaleForm(message)


class ShotForm:
    def __init__(self, error: str | None, engine_switched: bool):
        self.error = error
        self.engine_switched = engine_switched


def shot_form_sent(form) -> bool:
    """Whether a request carries the shot form's own fields (Generate includes them to save first)."""
    return "title" in form or "prompt" in form


def apply_shot_form(project: Project, shot: Shot, form) -> ShotForm:
    """Apply the shot editor's fields to `shot`.

    Only the sections shown for the shot's engine are in the form; the others are left untouched. A setting that
    does not validate is not applied, but everything else is, so the user does not lose the rest of the edit.
    """
    shot.title = str(form.get("title", shot.title)).strip() or shot.title
    shot.script_text = str(form.get("script_text", ""))
    shot.prompt = str(form.get("prompt", ""))
    shot.notes = str(form.get("notes", ""))
    shot.continue_from_previous = form.get("continue_from_previous") == "on"
    if "auto_repair_present" in form:
        shot.auto_repair = form.get("auto_repair") == "on"
    new_mode = ShotMode(str(form.get("mode", shot.mode)))
    if new_mode != shot.mode:
        shot.mode = new_mode
        normalize_roles(shot)
    error = None
    try:
        overrides = ParamOverrides.model_validate(params_from_form(form, inherit=True)) if has_params(form) else None
        render = RenderOverrides.model_validate(render_from_form(form)) if has_render(form) else None
        if overrides is not None:
            overrides.merged(project.default_params)  # validates the combination
            shot.params = overrides
        if render is not None:
            render.merged(project.default_render)
            shot.render = render
    except (ValidationError, ValueError) as exc:
        error = first_error(exc)
    new_engine = Engine(str(form.get("engine", shot.engine)))
    switched = new_engine != shot.engine
    if switched:
        shot.engine = new_engine
    return ShotForm(error, switched)


def merge_media_order(items: list[Any], order: str, id_of=lambda m: m.id) -> list[Any]:
    """Reorder `items` to match the comma-separated ids in `order`; raises ValueError if they are not the same set."""
    ids = [i for i in order.split(",") if i]
    known = {id_of(m) for m in items}
    if len(ids) != len(items) or set(ids) != known:
        raise ValueError("the order does not match the items")
    by_id = {id_of(m): m for m in items}
    return [by_id[i] for i in ids]
