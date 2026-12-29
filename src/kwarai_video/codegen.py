"""LLM code generation for code-driven shots: Blender (bpy) scripts and Three.js modules.

The LLM is reached through the Anthropic Messages API shape, which MiniMax, Anthropic and several gateways
serve. Each engine has a fixed *contract* (what the harness provides and what the code must do) that is given to
the model as the system prompt; the harnesses in `kwarai_video.renderers` implement the other side of it.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .models import AssetRole, Engine, Project, RenderSettings, SceneAsset, Shot

log = logging.getLogger(__name__)

BLENDER_CONTRACT = """\
You write Python scripts for Blender {blender_version} that build and animate a 3D scene, rendered headlessly.

How your script is run:
- Blender runs in background mode (`blender -b`). Your script is executed once, before rendering, in a scene
  that is completely EMPTY: no objects, no camera, no lights and no world.
- `bpy` is already imported. A dict `KW` is also defined with: width, height, fps, frame_start (always 1),
  frame_end, duration (seconds), seed (int, use it to seed `random`), engine ("eevee", "cycles" or "workbench").
- The harness owns output settings. Do not change resolution, fps, frame range, file format or output path,
  and never call bpy.ops.render.*, save files, quit Blender or call sys.exit.

What your script must do:
- Create everything: geometry, materials (node-based Principled BSDF), lights, a World with a background, and a
  camera assigned to `bpy.context.scene.camera`.
- Animate over frames KW["frame_start"]..KW["frame_end"] with keyframes (`obj.keyframe_insert(...)`), drivers or
  constraints. Make motion smooth and purposeful, and keep the subject well framed by the camera throughout.
- Organise the scene: put each distinct thing that could be reused in another shot (a character, a prop, a set
  piece) in its own collection named after it (`bpy.data.collections.new("Robot")`, linked under the scene
  collection), with one root object that its other parts are parented to. Keep the camera and lights out of
  those collections.
- Prefer creating data directly through bpy.data (meshes, objects, materials) or bmesh. `bpy.ops` mesh
  primitives are fine, but never rely on selection or the active object you did not just set yourself.
- Use only Blender's bundled Python and modules. No network access and no add-ons. Do not read any file
  except the asset files listed in the request (if any).
- Write for the current Blender API: e.g. `Principled BSDF` input names like "Base Color", "Emission Color",
  "Emission Strength"; `scene.eevee` settings; materials need `use_nodes = True`.

Reply with one complete script in a single ```python fenced block, after your short plan."""

THREEJS_CONTRACT = """\
You write JavaScript ES modules for Three.js r{threejs_release} that build and animate a 3D scene. The scene is
rendered frame by frame (offline, not in real time) in a headless browser and encoded to video; the same module
also drives a live preview.

The module contract:
- `import * as THREE from 'three';` Add-ons are available as 'three/addons/...' (e.g.
  'three/addons/geometries/RoundedBoxGeometry.js', 'three/addons/math/SimplexNoise.js'). Nothing else can be
  imported and there is no network access. Do not load any file except the asset URLs listed in the request
  (if any).
- Export a default (optionally async) function:
      export default async function createScene({{ THREE, renderer, width, height, fps, duration, seed, random, assets }})
  `renderer` is an existing THREE.WebGLRenderer already sized to width x height; you may configure it
  (shadowMap, toneMapping, outputColorSpace, setClearColor) but must not resize it, replace it or touch the DOM.
  `random()` is a seeded PRNG returning [0, 1); use it instead of Math.random so renders are reproducible.
- Return `{{ scene, camera, update }}` where `update(t, dt, frame)` sets the state of the whole scene for time
  `t` seconds (0 <= t < duration). Derive ALL animation from `t` alone: never use Date, performance.now,
  requestAnimationFrame, setTimeout or THREE.Clock, and do not call renderer.render yourself.
- The camera aspect must be width / height. Keep the subject well framed for the whole duration.

Reply with one complete module in a single ```javascript fenced block, after your short plan."""


BLENDER_ASSETS = """

Asset files: `KW["assets"]` maps each asset name listed in the request to an absolute file path.
- .blend models (saved from earlier shots, with their Blender materials): append the collection(s) with
  `with bpy.data.libraries.load(path, link=False) as (src, dst): dst.collections = list(src.collections)`, then
  `bpy.context.scene.collection.children.link(c)` for each. The model sits at the origin with its base at z = 0;
  move, scale and animate its root object(s) (`[o for o in c.all_objects if o.parent is None]`). Reuse its look as
  is; do not rebuild it.
- Other 3D models: `bpy.ops.import_scene.gltf(filepath=...)` (.glb/.gltf), `bpy.ops.wm.obj_import`, `bpy.ops.wm.stl_import`,
  `bpy.ops.wm.ply_import`, `bpy.ops.import_scene.fbx`. Right after an import, the new objects are
  `bpy.context.selected_objects`: parent the roots to an Empty to place, scale and animate the model as one.
  glTF and OBJ are Y-up and the importers convert them to Blender's Z-up. Use the reported size to scale models.
  glTF animations become Actions on the imported objects; keep or retime their keyframes to fit the frame range.
- Textures: `bpy.data.images.load(path)` in an Image Texture node; set `image.colorspace_settings.name =
  "Non-Color"` for normal, roughness and other data maps.
- HDRIs: in the World node tree, an Environment Texture node with `bpy.data.images.load(path)` feeding Background.
- Fonts: `bpy.data.fonts.load(path)`, assigned to a text curve's `.font`."""

THREEJS_ASSETS = """

Asset files: `assets` maps each asset name listed in the request to a URL. Load them inside createScene with
`await loader.loadAsync(url)` so everything is ready before the first frame:
- glTF/GLB: `import {{ GLTFLoader }} from 'three/addons/loaders/GLTFLoader.js'`, then `scene.add(gltf.scene)`.
  To play a glTF animation, create a THREE.AnimationMixer, start the clip's action, and call `mixer.setTime(t)`
  in update() (never mixer.update with real time).
- OBJ / FBX / STL / PLY: OBJLoader, FBXLoader, STLLoader (returns a geometry), PLYLoader (returns a geometry) from
  'three/addons/loaders/...'.
- Textures: `await new THREE.TextureLoader().loadAsync(url)`; set `texture.colorSpace = THREE.SRGBColorSpace` for
  colour maps only.
- HDRIs: RGBELoader ('three/addons/loaders/RGBELoader.js') for .hdr, EXRLoader for .exr; set
  `texture.mapping = THREE.EquirectangularReflectionMapping`, then `scene.environment` (and `scene.background`).
- Fonts: TTFLoader ('three/addons/loaders/TTFLoader.js') gives JSON for `new Font(json)` ('three/addons/loaders/
  FontLoader.js'), used with TextGeometry ('three/addons/geometries/TextGeometry.js').
Scale and centre models using the reported sizes or a THREE.Box3 computed after loading."""

BLENDER_BACKGROUND = """

Background video: this shot is rendered OVER existing footage (described in the request). The harness renders
with a transparent film and composites your render on top of the video in the compositor, frame for frame, with
the Standard view transform so the footage keeps its colours.
- Only what your objects cover replaces the footage. The World is invisible to the camera but still lights the
  scene, so keep a World for lighting, and do not add skies, backdrops, walls or full-frame ground planes that
  would hide the footage, unless the request asks for them.
- To cast shadows onto the footage with Cycles, add a ground plane with `obj.is_shadow_catcher = True` where the
  footage's floor is. Eevee and Workbench have no shadow catcher; leave the ground out there.
- To hide parts of your objects behind things in the footage, use stand-in geometry with `obj.is_holdout = True`.
- The footage is not tracked: place the camera, its focal length and its motion to match what the request
  says about the footage, and match the lighting direction and colour to it.
- Do not touch the compositor, `film_transparent` or the view transform; the harness sets them."""

MAX_REFERENCE_IMAGES = 8
REFERENCE_MAX_SIDE = 1568


class CodegenError(RuntimeError):
    pass


class ReasoningExhausted(CodegenError):
    """The model spent its whole output budget reasoning and never wrote an answer."""


PLANNING_NOTE = """

Work fast: think briefly, then answer. Your reply must be a short plan of at most 6 bullet points (the objects,
their motion, the camera and the lighting), followed immediately by the complete code. Settle on a clear, stylised
approach on the first try; do not deliberate over exact colours, shader details or alternatives, and do not
mentally simulate the render. A simpler scene that works is better than an elaborate one; the user will ask for
refinements afterwards."""

RETRY_NOTE = ("Your previous attempt spent its entire output budget on planning and wrote no code. This time, plan "
              "in a few sentences at most and write the complete code right away. A simpler, stylised version of the "
              "scene is fine.")


class LLM(Protocol):
    """Minimal chat interface: return the model's text reply.

    `on_text`, when given, receives the reply's text as it streams in (so a UI can show it), and `on_restart` is
    called when a failed request is about to be sent again, so that the text received so far can be discarded.
    """

    @property
    def ready(self) -> bool: ...

    async def complete(self, system: str, messages: list[dict], effort: str | None = None,
                       on_text: Callable[[str], None] | None = None,
                       on_restart: Callable[[], None] | None = None) -> str: ...

    #: tokens used by the last `complete` call (input_tokens, output_tokens...), for cost tracking
    last_usage: dict | None

    async def aclose(self) -> None: ...


# HTTP statuses worth sending the same request again for.
RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


class AnthropicCompatibleLLM:
    """Talks to any Anthropic Messages-compatible endpoint (MiniMax by default) through the Anthropic SDK."""

    def __init__(self, api_key: str, base_url: str, model: str, max_tokens: int = 32000, effort: str = "",
                 timeout: float = 600.0, http_client=None, max_retries: int = 3, retry_delay: float = 1.0):
        self.api_key, self.base_url, self.model = api_key, base_url, model
        self.max_tokens, self.effort, self.timeout = max_tokens, effort, timeout
        self.max_retries, self.retry_delay = max_retries, retry_delay
        self._http_client = http_client  # an anthropic.DefaultAsyncHttpxClient, e.g. with a mock transport
        self._client = None
        self.last_usage: dict | None = None

    @property
    def ready(self) -> bool:
        # Without a key we can still talk to Anthropic if the SDK finds credentials (env var or `ant` profile).
        return bool(self.api_key) or not self.base_url

    @property
    def is_claude(self) -> bool:
        return self.model.startswith("claude-")

    @property
    def default_effort(self) -> str:
        """LLM_EFFORT, or a per-model default. MiniMax-M4 otherwise tends to reason until it hits max_tokens."""
        return self.effort or ("high" if self.is_claude else "low")

    def _get_client(self):
        if self._client is None:
            import anthropic

            # Retries are handled here (with backoff and a hook for streaming listeners), not by the SDK.
            kwargs: dict = {"timeout": self.timeout, "max_retries": 0}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            if self.base_url:
                kwargs["base_url"] = self.base_url
            if self._http_client is not None:
                kwargs["http_client"] = self._http_client
            try:
                self._client = anthropic.AsyncAnthropic(**kwargs)
            except anthropic.AnthropicError as exc:
                raise CodegenError(f"LLM client not configured: {exc}") from exc
        return self._client

    async def _stream(self, client, params: dict, on_text: Callable[[str], None] | None):
        manager = client.beta.messages.stream(**params) if self.is_claude else client.messages.stream(**params)
        async with manager as stream:
            if on_text is not None:
                async for delta in stream.text_stream:
                    on_text(delta)
            return await stream.get_final_message()

    async def complete(self, system: str, messages: list[dict], effort: str | None = None,
                       on_text: Callable[[str], None] | None = None,
                       on_restart: Callable[[], None] | None = None) -> str:
        import anthropic

        client = self._get_client()
        effort = effort or self.default_effort
        params: dict = {"model": self.model, "max_tokens": self.max_tokens, "system": system, "messages": messages,
                        "output_config": {"effort": effort}}
        if self.is_claude:
            # Claude: adaptive thinking + effort, and server-side fallback if a request is declined.
            params.update(thinking={"type": "adaptive"}, betas=["server-side-fallback-2026-07-01"],
                          fallbacks="default")
        for attempt in range(self.max_retries + 1):
            try:
                message = await self._stream(client, params, on_text)
                break
            except anthropic.APIStatusError as exc:
                retryable = exc.status_code in RETRY_STATUS and attempt < self.max_retries
                if not retryable:
                    raise CodegenError(f"LLM request failed (HTTP {exc.status_code}): {exc.message}") from exc
                retry_after = exc.response.headers.get("retry-after") if exc.response is not None else None
                delay = float(retry_after) if retry_after and retry_after.isdigit() else self.retry_delay * 2 ** attempt
            except anthropic.APIConnectionError as exc:  # network errors and timeouts
                if attempt >= self.max_retries:
                    raise CodegenError(
                        f"could not reach the LLM at {self.base_url or 'api.anthropic.com'}: {exc}") from exc
                delay = self.retry_delay * 2 ** attempt
            # The request failed on the way; a generation can take minutes, so tell the listener to start over.
            log.warning("LLM request failed (attempt %d of %d); retrying in %.1f s", attempt + 1,
                        self.max_retries + 1, delay)
            if on_restart is not None:
                on_restart()
            await asyncio.sleep(delay)
        if message.stop_reason == "refusal":
            raise CodegenError("the LLM declined this request")
        text = "".join(getattr(b, "text", "") for b in message.content if b.type == "text")
        if message.stop_reason == "max_tokens" and not text.strip():
            raise ReasoningExhausted(
                f"the LLM spent its whole output budget ({message.usage.output_tokens} tokens) planning and wrote no "
                "code; try a simpler prompt, raise LLM_MAX_TOKENS, or lower LLM_EFFORT")
        if message.stop_reason == "max_tokens" and "```" in text and text.count("```") % 2:
            raise CodegenError("the LLM reply was cut off (max tokens); raise LLM_MAX_TOKENS or simplify the shot")
        self.last_usage = {k: v for k, v in message.usage.model_dump().items() if isinstance(v, int)}
        return text

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()


@dataclass
class CodeResult:
    code: str
    explanation: str
    raw: str
    usage: dict | None = None  # tokens used by the LLM call that produced it, for cost tracking


FENCE = re.compile(r"```[ \t]*([\w+-]*)[^\n]*\n(.*?)```", re.S)
LANGS = {Engine.BLENDER: {"python", "py", "python3"}, Engine.THREEJS: {"javascript", "js", "mjs", "jsx"}}


def extract_code(text: str, engine: Engine, usage: dict | None = None) -> CodeResult:
    """Pull the scene code out of an LLM reply: the largest fenced block, preferring the engine's language."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)  # reasoning some models put inline
    blocks = [(lang.lower(), body) for lang, body in FENCE.findall(text)]
    preferred = [b for lang, b in blocks if lang in LANGS[engine]] or [b for _, b in blocks]
    if preferred:
        code = max(preferred, key=len).strip()
        explanation = text[: text.find("```")].strip()
    else:
        code, explanation = text.strip(), ""
    if not code:
        raise CodegenError("the LLM reply contained no code")
    if engine == Engine.THREEJS and "export default" not in code:
        raise CodegenError("the generated module has no `export default` createScene function")
    if engine == Engine.BLENDER and "bpy" not in code:
        raise CodegenError("the generated script does not use bpy")
    return CodeResult(code=code, explanation=explanation, raw=text, usage=usage)


def system_prompt(engine: Engine, threejs_version: str = "0.170.0", blender_version: str = "4.2+") -> str:
    if engine == Engine.BLENDER:
        return BLENDER_CONTRACT.format(blender_version=blender_version)
    if engine == Engine.THREEJS:
        release = threejs_version.split(".")[1] if threejs_version.count(".") >= 1 else threejs_version
        return THREEJS_CONTRACT.format(threejs_release=release)
    raise ValueError(f"engine {engine} does not use generated code")


def brief(project: Project, shot: Shot, settings: RenderSettings, vision: bool = False) -> str:
    """The shot description given to the LLM."""
    width, height = settings.size
    parts = [f"Project: {project.name}"]
    if project.description:
        parts.append(f"Project description: {project.description}")
    if project.style:
        parts.append(f"Visual style for the whole project:\n{project.style}")
    parts.append(f"Shot: {shot.title}")
    if shot.script_text.strip():
        parts.append(f"Script excerpt (narrative context):\n{shot.script_text.strip()}")
    parts.append(f"What the shot must show:\n{shot.prompt.strip() or shot.script_text.strip()}")
    if section := _assets_section(shot, vision):
        parts.append(section)
    output = (f"Output: {width}x{height} px, {settings.fps} fps, {settings.duration:g} s "
              f"({settings.frame_count} frames)")
    if shot.engine == Engine.BLENDER:
        output += f", render engine {settings.blender_engine.value} at {settings.samples} samples"
    parts.append(output + ".")
    return "\n\n".join(parts)


def _describe(asset: SceneAsset) -> str:
    text = f"`{asset.name}` ({asset.file}"
    text += f"; {asset.info})" if asset.info else ")"
    return text + (f": {asset.note.strip()}" if asset.note.strip() else "")


def _assets_section(shot: Shot, vision: bool) -> str:
    scene = [a for a in shot.assets if a.role.in_scene]
    refs = [a for a in shot.assets if a.role == AssetRole.REFERENCE]
    sound = [a for a in shot.assets if a.role == AssetRole.SOUNDTRACK]
    background = [a for a in shot.assets if a.role == AssetRole.BACKGROUND]
    lines: list[str] = []
    if scene:
        lines.append("Asset files to use in the scene (look them up by name):")
        for role in (AssetRole.MODEL, AssetRole.TEXTURE, AssetRole.HDRI, AssetRole.FONT):
            lines += [f"- {role.value}: {_describe(a)}" for a in scene if a.role == role]
    if refs:
        how = ("attached as images" if vision
               else "you cannot see them, so rely on these descriptions")
        lines.append(f"Reference images ({how}); match what they show, do not load them as files:")
        lines += [f"- {_describe(a)}" for a in refs[:MAX_REFERENCE_IMAGES]]
    if sound:
        lines.append("Soundtrack (added to the video after rendering; time key moments to it if the notes say so):")
        lines += [f"- {_describe(a)}" for a in sound]
    if background and shot.engine == Engine.BLENDER:
        lines.append("Background video (your render is composited over it; it is scaled and cropped to fill the "
                     "frame and starts at frame 1, and its last frame is held if it is shorter than the shot):")
        lines += [f"- {_describe(a)}" for a in background[:1]]
    return "\n".join(lines)


def image_block(path: Path) -> dict | None:
    """An image file as a base64 block for the LLM (shrunk to REFERENCE_MAX_SIDE); None if it cannot be read."""
    from PIL import Image

    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((REFERENCE_MAX_SIDE, REFERENCE_MAX_SIDE))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=85)
    except OSError:
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(buf.getvalue()).decode()}}


_image_block = image_block  # the name the code generator used before the editing stage shared it


class CodeGenerator:
    def __init__(self, llm: LLM, threejs_version: str = "0.170.0", blender_version: str = "4.2+",
                 vision: bool = False):
        self.llm = llm
        self.threejs_version = threejs_version
        self.blender_version = blender_version
        self.vision = vision  # send reference images to the LLM as images

    @property
    def ready(self) -> bool:
        return self.llm.ready

    def system(self, engine: Engine, shot: Shot | None = None) -> str:
        text = system_prompt(engine, self.threejs_version, self.blender_version) + PLANNING_NOTE
        if shot is not None and any(a.role.in_scene for a in shot.assets):
            text += BLENDER_ASSETS if engine == Engine.BLENDER else THREEJS_ASSETS.format()
        if engine == Engine.BLENDER and shot is not None and any(a.role == AssetRole.BACKGROUND for a in shot.assets):
            text += BLENDER_BACKGROUND
        return text

    def brief(self, project: Project, shot: Shot, settings: RenderSettings) -> str:
        return brief(project, shot, settings, self.vision)

    async def generate(self, project: Project, shot: Shot, settings: RenderSettings,
                       assets_dir: Path | None = None, instructions: str = "",
                       on_text: Callable[[str], None] | None = None,
                       on_restart: Callable[[], None] | None = None) -> CodeResult:
        """Write scene code from scratch for a shot, following the user's extra `instructions` if any."""
        text = self.brief(project, shot, settings)
        if instructions.strip():
            text += f"\n\nAdditional instructions for this version:\n{instructions.strip()}"
        text += "\n\nWrite the complete code for this shot."
        return await self._ask(shot, self._content(shot, text, assets_dir), on_text, on_restart)

    async def revise(self, project: Project, shot: Shot, settings: RenderSettings, code: str,
                     feedback: str, assets_dir: Path | None = None,
                     on_text: Callable[[str], None] | None = None,
                     on_restart: Callable[[], None] | None = None) -> CodeResult:
        """Change existing code according to the user's feedback."""
        text = self._with_code(project, shot, settings, code, f"Revise the code as follows:\n{feedback.strip()}")
        return await self._ask(shot, self._content(shot, text, assets_dir), on_text, on_restart)

    async def repair(self, project: Project, shot: Shot, settings: RenderSettings, code: str,
                     error_log: str, on_text: Callable[[str], None] | None = None) -> CodeResult:
        """Fix code that failed to render, given the renderer's error output."""
        instruction = ("Rendering this code failed. Fix the error while keeping the intended scene and motion.\n\n"
                       f"Renderer output (tail):\n```\n{error_log.strip()[-6000:]}\n```")
        text = self._with_code(project, shot, settings, code, instruction)
        return await self._ask(shot, text, on_text)

    def _content(self, shot: Shot, text: str, assets_dir: Path | None) -> str | list[dict]:
        """The user message: reference images first (when the LLM can see images), then the text."""
        refs = [a for a in shot.assets if a.role == AssetRole.REFERENCE][:MAX_REFERENCE_IMAGES]
        if not (self.vision and refs and assets_dir):
            return text
        blocks: list[dict] = []
        for a in refs:
            block = _image_block(assets_dir / a.file)
            if block:
                blocks += [{"type": "text", "text": f"Reference image `{a.name}`:"}, block]
        return blocks + [{"type": "text", "text": text}] if blocks else text

    def _with_code(self, project: Project, shot: Shot, settings: RenderSettings, code: str,
                   instruction: str) -> str:
        lang = "python" if shot.engine == Engine.BLENDER else "javascript"
        return (f"{self.brief(project, shot, settings)}\n\nCurrent code:\n```{lang}\n{code.strip()}\n```\n\n"
                f"{instruction}\n\nReply with the complete updated code, not a diff.")

    async def _ask(self, shot: Shot, content: str | list[dict],
                   on_text: Callable[[str], None] | None = None,
                   on_restart: Callable[[], None] | None = None) -> CodeResult:
        system = self.system(shot.engine, shot)
        llm = self.llm
        llm.last_usage = None
        try:
            reply = await llm.complete(system, [{"role": "user", "content": content}], on_text=on_text,
                                       on_restart=on_restart)
        except ReasoningExhausted:
            # One retry with the lowest effort and an explicit instruction to stop planning and write code.
            if on_restart is not None:
                on_restart()
            if isinstance(content, str):
                content = f"{content}\n\n{RETRY_NOTE}"
            else:
                content = [*content, {"type": "text", "text": RETRY_NOTE}]
            reply = await llm.complete(system, [{"role": "user", "content": content}], effort="low",
                                       on_text=on_text, on_restart=on_restart)
        return extract_code(reply, shot.engine, usage=llm.last_usage)

    async def aclose(self) -> None:
        await self.llm.aclose()
