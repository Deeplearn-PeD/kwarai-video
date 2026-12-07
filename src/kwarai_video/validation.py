"""Check a shot before anything is spent on it: Seedance shots against the ModelArk input rules (a failed
task still costs credits), code-driven shots against what a render needs (LLM, renderer, asset files)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .media import MediaInfo, probe
from .models import AssetRole, Engine, MediaKind, MediaRef, MediaSource, Project, Role, Shot, ShotMode

MB = 1024 * 1024

MAX_REF_IMAGES = 9
MAX_REF_VIDEOS = 3
MAX_REF_AUDIOS = 3
MAX_TOTAL_SECONDS = 15.0


@dataclass
class Issue:
    level: str  # "error" | "warning"
    message: str

    @property
    def is_error(self) -> bool:
        return self.level == "error"


ROLE_KIND = {
    Role.FIRST_FRAME: MediaKind.IMAGE,
    Role.LAST_FRAME: MediaKind.IMAGE,
    Role.REFERENCE_IMAGE: MediaKind.IMAGE,
    Role.REFERENCE_VIDEO: MediaKind.VIDEO,
    Role.REFERENCE_AUDIO: MediaKind.AUDIO,
}

REFERENCE_ROLE = {
    MediaKind.IMAGE: Role.REFERENCE_IMAGE,
    MediaKind.VIDEO: Role.REFERENCE_VIDEO,
    MediaKind.AUDIO: Role.REFERENCE_AUDIO,
}


def default_role(mode: ShotMode, kind: MediaKind, existing: list[MediaRef]) -> Role:
    """Pick the natural role for a newly added media item given the shot mode."""
    if mode == ShotMode.FIRST_FRAME and kind == MediaKind.IMAGE:
        return Role.FIRST_FRAME
    if mode == ShotMode.FIRST_LAST_FRAME and kind == MediaKind.IMAGE:
        has_first = any(m.role == Role.FIRST_FRAME for m in existing)
        return Role.LAST_FRAME if has_first else Role.FIRST_FRAME
    return REFERENCE_ROLE[kind]


def normalize_roles(shot: Shot) -> None:
    """Re-map media roles after a mode change so they stay consistent with the mode."""
    if shot.mode in (ShotMode.REFERENCE, ShotMode.TEXT):
        for m in shot.media:
            m.role = REFERENCE_ROLE[m.kind]
    elif shot.mode == ShotMode.FIRST_FRAME:
        for m in shot.media:
            m.role = Role.FIRST_FRAME if m.kind == MediaKind.IMAGE else REFERENCE_ROLE[m.kind]
    elif shot.mode == ShotMode.FIRST_LAST_FRAME:
        images = [m for m in shot.media if m.kind == MediaKind.IMAGE]
        if not any(m.role in (Role.FIRST_FRAME, Role.LAST_FRAME) for m in images):
            first_slot = not shot.continue_from_previous
            for m in images:
                m.role = Role.FIRST_FRAME if first_slot else Role.LAST_FRAME
                first_slot = False
        for m in shot.media:
            if m.kind != MediaKind.IMAGE:
                m.role = REFERENCE_ROLE[m.kind]


def _check_image(name: str, info: MediaInfo, issues: list[Issue]) -> None:
    if info.size_bytes > 30 * MB:
        issues.append(Issue("error", f"{name}: image larger than 30 MB"))
    if info.width and info.height:
        w, h = info.width, info.height
        if not (300 <= w <= 6000 and 300 <= h <= 6000):
            issues.append(Issue("error", f"{name}: each side must be 300–6000 px (got {w}×{h})"))
        ratio = w / h
        if not 0.4 <= ratio <= 2.5:
            issues.append(Issue("error", f"{name}: aspect ratio {ratio:.2f} outside 0.4–2.5"))


def _check_video(name: str, info: MediaInfo, issues: list[Issue]) -> None:
    if info.size_bytes > 200 * MB:
        issues.append(Issue("error", f"{name}: video larger than 200 MB"))
    if info.duration is not None and not 2 <= info.duration <= 15.05:
        issues.append(Issue("error", f"{name}: video must be 2–15 s (got {info.duration:.1f} s)"))
    if info.fps is not None and not 23.9 <= info.fps <= 60.1:
        issues.append(Issue("error", f"{name}: frame rate must be 24–60 fps (got {info.fps:.1f})"))
    if info.codec and info.codec not in ("h264", "hevc"):
        issues.append(Issue("warning", f"{name}: codec {info.codec}; Seedance expects H.264 or H.265"))


def _check_audio(name: str, info: MediaInfo, issues: list[Issue]) -> None:
    if info.size_bytes > 15 * MB:
        issues.append(Issue("error", f"{name}: audio larger than 15 MB"))
    if info.duration is not None and not 2 <= info.duration <= 15.05:
        issues.append(Issue("error", f"{name}: audio must be 2–15 s (got {info.duration:.1f} s)"))


def validate_shot(  # Seedance shots
    project: Project,
    shot: Shot,
    assets_dir: Path | None = None,
    uploader_available: bool = False,
    probe_files: bool = True,
) -> list[Issue]:
    issues: list[Issue] = []
    try:
        params = shot.params.merged(project.default_params)
    except ValueError as exc:
        issues.append(Issue("error", f"Invalid parameters: {exc}"))
        params = None

    if not shot.prompt.strip():
        level = "error" if shot.mode == ShotMode.TEXT and not shot.continue_from_previous else "warning"
        issues.append(Issue(level, "Prompt is empty"))

    if params and params.return_last_frame is False:
        nxt = _next_shot(project, shot)
        if nxt and nxt.continue_from_previous:
            issues.append(Issue("warning", "Next shot continues from this one but return_last_frame is off"))

    if shot.continue_from_previous:
        if project.previous_shot(shot.id) is None:
            issues.append(Issue("error", "'Continue from previous shot' is set on the first shot"))
        if shot.mode == ShotMode.TEXT:
            issues.append(Issue("error", "'Continue from previous shot' needs a frame or reference mode"))

    # Kind/role consistency
    for m in shot.media:
        if ROLE_KIND[m.role] != m.kind:
            issues.append(Issue("error", f"{m.display_name}: role {m.role} does not fit a {m.kind}"))

    images = [m for m in shot.media if m.kind == MediaKind.IMAGE]
    videos = [m for m in shot.media if m.kind == MediaKind.VIDEO]
    audios = [m for m in shot.media if m.kind == MediaKind.AUDIO]
    roles = [m.role for m in shot.media]
    cont = 1 if shot.continue_from_previous else 0

    if shot.mode == ShotMode.TEXT:
        if shot.media:
            issues.append(Issue("error", "Text-only mode cannot have media; switch to a frame or reference mode"))
    elif shot.mode == ShotMode.FIRST_FRAME:
        firsts = roles.count(Role.FIRST_FRAME) + cont
        if firsts != 1 or len(shot.media) != roles.count(Role.FIRST_FRAME):
            issues.append(Issue("error", "First-frame mode needs exactly one first-frame image and no other media"
                                + (" (the previous shot already supplies it)" if cont else "")))
    elif shot.mode == ShotMode.FIRST_LAST_FRAME:
        firsts = roles.count(Role.FIRST_FRAME) + cont
        lasts = roles.count(Role.LAST_FRAME)
        if firsts != 1 or lasts != 1 or len(shot.media) != roles.count(Role.FIRST_FRAME) + lasts:
            issues.append(Issue("error", "First+last mode needs exactly one first-frame and one last-frame image"
                                + (" (the previous shot supplies the first frame)" if cont else "")))
    elif shot.mode == ShotMode.REFERENCE:
        if any(r in (Role.FIRST_FRAME, Role.LAST_FRAME) for r in roles):
            issues.append(Issue("error", "Reference mode cannot mix first/last frame roles"))
        if len(images) + cont > MAX_REF_IMAGES:
            issues.append(Issue("error", f"At most {MAX_REF_IMAGES} reference images"))
        if len(videos) > MAX_REF_VIDEOS:
            issues.append(Issue("error", f"At most {MAX_REF_VIDEOS} reference videos"))
        if len(audios) > MAX_REF_AUDIOS:
            issues.append(Issue("error", f"At most {MAX_REF_AUDIOS} reference audio clips"))
        if audios and not (images or videos or cont):
            issues.append(Issue("error", "Audio references need at least one image or video"))
        if not shot.media and not cont:
            issues.append(Issue("warning", "Reference mode with no media behaves like text-to-video"))

    # Per-file checks
    total = {MediaKind.VIDEO: 0.0, MediaKind.AUDIO: 0.0}
    for m in shot.media:
        if m.source == MediaSource.URL and not m.value.startswith(("http://", "https://")):
            issues.append(Issue("error", f"{m.display_name}: URL must start with http(s)://"))
        if m.source == MediaSource.FILE:
            if m.kind == MediaKind.VIDEO and not uploader_available:
                issues.append(Issue("error", f"{m.display_name}: local videos must be hosted at a public URL. "
                                              "Configure the S3 uploader or use a URL instead"))
            if assets_dir is None or not probe_files:
                continue
            path = assets_dir / m.value
            if not path.exists():
                issues.append(Issue("error", f"{m.display_name}: file missing from assets/"))
                continue
            info = probe(path, m.kind)
            if info.error:
                issues.append(Issue("warning", f"{m.display_name}: {info.error}"))
            {MediaKind.IMAGE: _check_image, MediaKind.VIDEO: _check_video, MediaKind.AUDIO: _check_audio}[m.kind](
                m.display_name, info, issues)
            if m.kind in total and info.duration:
                total[m.kind] += info.duration
    for kind, secs in total.items():
        if secs > MAX_TOTAL_SECONDS + 0.05:
            issues.append(Issue("error", f"Total {kind} reference length {secs:.1f} s exceeds 15 s"))
    return issues


def _next_shot(project: Project, shot: Shot) -> Shot | None:
    i = project.shot_index(shot.id)
    return project.shots[i + 1] if i + 1 < len(project.shots) else None


def has_errors(issues: list[Issue]) -> bool:
    return any(i.is_error for i in issues)


def validate_code_shot(
    project: Project,
    shot: Shot,
    code: str,
    llm_ready: bool,
    renderer_status: tuple[bool, str],
    assets_dir: Path | None = None,
    vision: bool = False,
) -> list[Issue]:
    """Checks for shots rendered from LLM-written code (Blender / Three.js)."""
    from .assets import fits

    issues: list[Issue] = []
    names = [a.name for a in shot.assets]
    for a in shot.assets:
        if assets_dir is not None and not (assets_dir / a.file).is_file():
            issues.append(Issue("error", f"Asset {a.name}: file {a.file} is missing from assets/"))
        if not fits(a.role, a.file):
            issues.append(Issue("error", f"Asset {a.name}: a {Path(a.file).suffix} file cannot be a {a.role.value}"))
        if not a.name or names.count(a.name) > 1:
            issues.append(Issue("error", f"Asset names must be unique and non-empty ({a.name or 'empty'})"))
        if a.role == AssetRole.MODEL and a.file.lower().endswith(".gltf") and "external buffers" in a.info:
            issues.append(Issue("warning", f"Asset {a.name}: .gltf with external files; .glb is safer"))
        if a.role == AssetRole.MODEL and "Draco" in a.info and shot.engine == Engine.THREEJS:
            issues.append(Issue("warning", f"Asset {a.name}: Draco-compressed glTF needs a DRACOLoader setup"))
        if a.role == AssetRole.REFERENCE and not vision and not a.note.strip():
            issues.append(Issue("warning", f"Reference {a.name}: this LLM is not sent images; "
                                           "describe what it shows in its note"))
        if Path(a.file).suffix.lower() == ".blend" and shot.engine != Engine.BLENDER:
            issues.append(Issue("error", f"Asset {a.name}: .blend files only work in Blender shots; use the .glb"))
    if sum(a.role == AssetRole.SOUNDTRACK for a in shot.assets) > 1:
        issues.append(Issue("error", "Only one soundtrack per shot"))
    backgrounds = [a for a in shot.assets if a.role == AssetRole.BACKGROUND]
    if len(backgrounds) > 1:
        issues.append(Issue("error", "Only one background video per shot"))
    if backgrounds and shot.engine != Engine.BLENDER:
        issues.append(Issue("error", "Background videos only work in Blender shots"))
    try:
        shot.render.merged(project.default_render)
    except ValueError as exc:
        issues.append(Issue("error", f"Invalid render settings: {exc}"))
    available, detail = renderer_status
    if not available:
        issues.append(Issue("error", f"{shot.engine.value} renderer unavailable: {detail}"))
    if not code.strip():
        if not (shot.prompt.strip() or shot.script_text.strip()):
            issues.append(Issue("error", "No scene code and no prompt to generate it from"))
        elif not llm_ready:
            issues.append(Issue("error", "No scene code yet and the LLM is not configured (set LLM_API_KEY)"))
        else:
            issues.append(Issue("warning", "No scene code yet; the LLM will write it when you render"))
    if shot.auto_repair and not llm_ready:
        issues.append(Issue("warning", "Auto-repair is on but the LLM is not configured"))
    if shot.continue_from_previous:
        issues.append(Issue("warning", "'Continue from previous shot' is ignored for code-driven shots"))
    return issues
