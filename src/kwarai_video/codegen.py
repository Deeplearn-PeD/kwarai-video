"""LLM code generation for code-driven shots: Blender (bpy) scripts and Three.js modules.

The LLM is reached through the Anthropic Messages API shape, which MiniMax, Anthropic and several gateways
serve. Each engine has a fixed *contract* (what the harness provides and what the code must do) that is given to
the model as the system prompt; the renderers in `kwarai_video.render` implement the other side of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from .models import Engine, Project, RenderSettings, Shot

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
- Prefer creating data directly through bpy.data (meshes, objects, materials) or bmesh. `bpy.ops` mesh
  primitives are fine, but never rely on selection or the active object you did not just set yourself.
- Use only Blender's bundled Python and modules. No network access, no external files, textures or add-ons.
- Write for the current Blender API: e.g. `Principled BSDF` input names like "Base Color", "Emission Color",
  "Emission Strength"; `scene.eevee` settings; materials need `use_nodes = True`.

Reply with one complete script in a single ```python fenced block. Put any short explanation before the block."""

THREEJS_CONTRACT = """\
You write JavaScript ES modules for Three.js r{threejs_release} that build and animate a 3D scene. The scene is
rendered frame by frame (offline, not in real time) in a headless browser and encoded to video; the same module
also drives a live preview.

The module contract:
- `import * as THREE from 'three';` Add-ons are available as 'three/addons/...' (e.g.
  'three/addons/geometries/RoundedBoxGeometry.js', 'three/addons/math/SimplexNoise.js'). Nothing else can be
  imported and there is no network access: no external textures, models, fonts or HDR files.
- Export a default (optionally async) function:
      export default async function createScene({{ THREE, renderer, width, height, fps, duration, seed, random }})
  `renderer` is an existing THREE.WebGLRenderer already sized to width x height; you may configure it
  (shadowMap, toneMapping, outputColorSpace, setClearColor) but must not resize it, replace it or touch the DOM.
  `random()` is a seeded PRNG returning [0, 1); use it instead of Math.random so renders are reproducible.
- Return `{{ scene, camera, update }}` where `update(t, dt, frame)` sets the state of the whole scene for time
  `t` seconds (0 <= t < duration). Derive ALL animation from `t` alone: never use Date, performance.now,
  requestAnimationFrame, setTimeout or THREE.Clock, and do not call renderer.render yourself.
- The camera aspect must be width / height. Keep the subject well framed for the whole duration.

Reply with one complete module in a single ```javascript fenced block. Put any short explanation before the
block."""


class CodegenError(RuntimeError):
    pass


class LLM(Protocol):
    """Minimal chat interface: return the model's text reply."""

    @property
    def ready(self) -> bool: ...

    async def complete(self, system: str, messages: list[dict]) -> str: ...

    async def aclose(self) -> None: ...


class AnthropicCompatibleLLM:
    """Talks to any Anthropic Messages-compatible endpoint (MiniMax by default) through the Anthropic SDK."""

    def __init__(self, api_key: str, base_url: str, model: str, max_tokens: int = 32000, effort: str = "high",
                 timeout: float = 600.0, http_client=None):
        self.api_key, self.base_url, self.model = api_key, base_url, model
        self.max_tokens, self.effort, self.timeout = max_tokens, effort, timeout
        self._http_client = http_client  # an anthropic.DefaultAsyncHttpxClient, e.g. with a mock transport
        self._client = None

    @property
    def ready(self) -> bool:
        # Without a key we can still talk to Anthropic if the SDK finds credentials (env var or `ant` profile).
        return bool(self.api_key) or not self.base_url

    @property
    def is_claude(self) -> bool:
        return self.model.startswith("claude-")

    def _get_client(self):
        if self._client is None:
            import anthropic

            kwargs: dict = {"timeout": self.timeout}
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

    async def complete(self, system: str, messages: list[dict]) -> str:
        import anthropic

        client = self._get_client()
        params: dict = {"model": self.model, "max_tokens": self.max_tokens, "system": system, "messages": messages}
        try:
            if self.is_claude:
                # Claude: adaptive thinking + effort, and server-side fallback if a request is declined.
                params.update(thinking={"type": "adaptive"}, output_config={"effort": self.effort},
                              betas=["server-side-fallback-2026-07-01"], fallbacks="default")
                async with client.beta.messages.stream(**params) as stream:
                    message = await stream.get_final_message()
            else:
                async with client.messages.stream(**params) as stream:
                    message = await stream.get_final_message()
        except anthropic.APIStatusError as exc:
            raise CodegenError(f"LLM request failed (HTTP {exc.status_code}): {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise CodegenError(f"could not reach the LLM at {self.base_url or 'api.anthropic.com'}: {exc}") from exc
        if message.stop_reason == "refusal":
            raise CodegenError("the LLM declined this request")
        text = "".join(getattr(b, "text", "") for b in message.content if b.type == "text")
        if message.stop_reason == "max_tokens" and "```" in text and text.count("```") % 2:
            raise CodegenError("the LLM reply was cut off (max tokens); raise LLM_MAX_TOKENS or simplify the shot")
        return text

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()


@dataclass
class CodeResult:
    code: str
    explanation: str
    raw: str


FENCE = re.compile(r"```[ \t]*([\w+-]*)[^\n]*\n(.*?)```", re.S)
LANGS = {Engine.BLENDER: {"python", "py", "python3"}, Engine.THREEJS: {"javascript", "js", "mjs", "jsx"}}


def extract_code(text: str, engine: Engine) -> CodeResult:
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
    return CodeResult(code=code, explanation=explanation, raw=text)


def system_prompt(engine: Engine, threejs_version: str = "0.170.0", blender_version: str = "4.2+") -> str:
    if engine == Engine.BLENDER:
        return BLENDER_CONTRACT.format(blender_version=blender_version)
    if engine == Engine.THREEJS:
        release = threejs_version.split(".")[1] if threejs_version.count(".") >= 1 else threejs_version
        return THREEJS_CONTRACT.format(threejs_release=release)
    raise ValueError(f"engine {engine} does not use generated code")


def brief(project: Project, shot: Shot, settings: RenderSettings) -> str:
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
    output = (f"Output: {width}x{height} px, {settings.fps} fps, {settings.duration:g} s "
              f"({settings.frame_count} frames)")
    if shot.engine == Engine.BLENDER:
        output += f", render engine {settings.blender_engine.value} at {settings.samples} samples"
    parts.append(output + ".")
    return "\n\n".join(parts)


class CodeGenerator:
    def __init__(self, llm: LLM, threejs_version: str = "0.170.0", blender_version: str = "4.2+"):
        self.llm = llm
        self.threejs_version = threejs_version
        self.blender_version = blender_version

    @property
    def ready(self) -> bool:
        return self.llm.ready

    def _system(self, engine: Engine) -> str:
        return system_prompt(engine, self.threejs_version, self.blender_version)

    async def generate(self, project: Project, shot: Shot, settings: RenderSettings) -> CodeResult:
        """Write scene code from scratch for a shot."""
        msg = brief(project, shot, settings) + "\n\nWrite the complete code for this shot."
        return await self._ask(shot.engine, [{"role": "user", "content": msg}])

    async def revise(self, project: Project, shot: Shot, settings: RenderSettings, code: str,
                     feedback: str) -> CodeResult:
        """Change existing code according to the user's feedback."""
        return await self._ask(shot.engine, _with_code(project, shot, settings, code,
                                                       f"Revise the code as follows:\n{feedback.strip()}"))

    async def repair(self, project: Project, shot: Shot, settings: RenderSettings, code: str,
                     error_log: str) -> CodeResult:
        """Fix code that failed to render, given the renderer's error output."""
        instruction = ("Rendering this code failed. Fix the error while keeping the intended scene and motion.\n\n"
                       f"Renderer output (tail):\n```\n{error_log.strip()[-6000:]}\n```")
        return await self._ask(shot.engine, _with_code(project, shot, settings, code, instruction))

    async def _ask(self, engine: Engine, messages: list[dict]) -> CodeResult:
        reply = await self.llm.complete(self._system(engine), messages)
        return extract_code(reply, engine)

    async def aclose(self) -> None:
        await self.llm.aclose()


def _with_code(project: Project, shot: Shot, settings: RenderSettings, code: str, instruction: str) -> list[dict]:
    lang = "python" if shot.engine == Engine.BLENDER else "javascript"
    msg = (f"{brief(project, shot, settings)}\n\nCurrent code:\n```{lang}\n{code.strip()}\n```\n\n{instruction}\n\n"
           "Reply with the complete updated code, not a diff.")
    return [{"role": "user", "content": msg}]
