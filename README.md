# kwarai-video

A local web studio for planning and rendering videos shot by shot. Each shot is produced by one of three engines:

- **Seedance 2.0** on **BytePlus ModelArk**: generative video from a prompt and seed media.
- **Blender**: an LLM writes a Blender Python (`bpy`) script for the shot, which is rendered locally in background mode.
- **Three.js**: an LLM writes a Three.js module for the shot, previewed live in the browser and rendered frame by frame in headless Chromium.

Engines can be mixed in one project. Every take ends up as an `mp4` plus its last frame, so stitching and
"continue from previous shot" work the same for all of them. For example, a Seedance shot can start from the
last frame of a Blender animation.

A **project** holds a script that is broken into **shots**. A Seedance shot has:

- a **prompt** (sent to the model) and a script excerpt (for your reference)
- a **generation mode**: text only, first frame, first + last frame, or references (up to 9 images, 3 videos and 3 audio clips)
- **seed media**: local files, public URLs, or ModelArk `asset://` ids
- **output parameters** (model variant, resolution, aspect ratio, duration, seed, audio, watermark), inherited from project defaults and overridable per shot
- an optional **continue from previous shot** link, which uses the previous take's last frame as this shot's first frame

Each generation is a **take**. Takes are downloaded locally (ModelArk URLs expire after 24 h); you pick one per shot, and the selected takes are stitched into `exports/final.mp4` with ffmpeg.

## Setup

```bash
uv sync                 # add --extra s3 for the video uploader, --extra threejs for Three.js shots
cp .env.example .env    # then set ARK_API_KEY (Seedance) and/or LLM_API_KEY (code-driven 3D)
uv run kwarai-video     # http://127.0.0.1:8000
```

`ffmpeg`/`ffprobe` must be on the PATH for media checks, stitching and encoding rendered frames. For code-driven
shots you also need:

- **Blender shots:** Blender 4.2 or newer on the PATH (or set `BLENDER_BIN`).
- **Three.js shots:** `uv sync --extra threejs && uv run playwright install chromium`. Three.js is loaded from a
  CDN (`THREEJS_CDN`, `THREEJS_VERSION`), so rendering needs network access to it.

The status bar at the top of every page shows what is configured.

## Code-driven 3D shots (Blender and Three.js)

Pick the engine in the shot editor, or set **Engine for new shots** in the project defaults. Then:

1. **Describe the shot** in the prompt: objects, motion, camera move, lighting, materials. The project's
   **visual style** notes and the shot's script excerpt are sent along, to keep shots consistent.
2. Open the shot's **Code** tab. **Generate with LLM** writes the scene code into `scenes/<shot>.py` (Blender) or
   `scenes/<shot>.js` (Three.js). The tab has a full code editor (Monaco, the editor of VS Code) with syntax
   highlighting and completions for the Blender API (`bpy.data.`, `bpy.ops.mesh.`, `KW[...]`), every `THREE.*`
   class, and the shot's asset names. **Ctrl+S** saves without reloading the page. To change the code with the
   LLM, type feedback ("slower camera, add fog") and click **Revise code**.
3. Three.js shots get a **live preview** next to the editor; it runs the saved code and reloads after each save.
4. **Render** produces a take. If the shot has no code yet, the LLM writes it first. If rendering fails and
   **Auto-repair** is on, the error output goes back to the LLM and the fixed code is rendered, up to
   `MAX_REPAIRS` times. The fix is saved to the scene file. Each take keeps the exact code it rendered and the
   render log.

Render settings (resolution, aspect ratio, duration up to 120 s, fps, seed, and the Blender engine and samples)
have project defaults and per-shot overrides, like the Seedance parameters.

### Scene assets: models, textures, HDRIs, fonts, reference images, soundtracks, background videos

Code-driven shots have a **Scene assets** panel. Upload files there, or attach a file already in the project's
`assets/` (e.g. a character shared by several shots). Each asset has a **name** used by the code, a **role**, and a
**note** telling the LLM what it is and how to use it ("the hero robot, faces +Z, walk cycle in clip Walk").

| Role | Files | What happens |
|---|---|---|
| 3D model | `.glb` `.gltf` `.obj` `.fbx` `.stl` `.ply` | Loaded by the scene code |
| Texture | `.png` `.jpg` `.webp` | Loaded by the scene code (materials, decals, backgrounds) |
| HDRI | `.hdr` `.exr` | Loaded by the scene code as environment lighting |
| Font | `.ttf` `.otf` | Loaded by the scene code for 3D text |
| Reference image | `.png` `.jpg` `.webp` | Shown to the LLM (style, layout, a sketch), never loaded into the scene |
| Soundtrack | `.wav` `.mp3` `.ogg` `.flac` `.m4a` `.aac` | Muxed onto the rendered take, trimmed to its length |
| Background video | `.mp4` `.mov` `.webm` `.mkv` | Blender only: the render is composited over it (see below) |

On upload each file is measured, and the LLM gets those facts with your note: image size, audio length, and for
models the mesh count, world-space size and centre, glTF animation names, and whether it is rigged. Images
default to textures; choose **Reference image** to show one to the LLM instead.

The code reaches the files by name: `KW["assets"]["robot"]` is a file path in Blender, and `assets.robot` is a
URL in Three.js (in both the live preview and the final render). After adding or changing assets, regenerate or
revise the code so it uses them. Prefer `.glb` over `.gltf`: a `.gltf` that references external `.bin` or texture
files only works if those files are uploaded too, with their original names.

**Rendering over existing footage (Blender).** Give a Blender shot a **Background video** and the render is laid
over it in Blender's compositor: the film is rendered transparent, and an Alpha Over node puts it on top of the
footage. Before rendering, ffmpeg conforms the video to the shot's frame rate and size (scaled and centre-cropped
to fill the frame) and to its length (from its first frame, holding the last frame if the clip is shorter), so
frame N of the footage is frame N of the render. The view transform is set to Standard so the footage keeps its
colours. The LLM is told not to cover the frame with skies or backdrops, and to use a shadow-catcher ground plane
(Cycles only) and holdout stand-ins where needed. The footage is not motion-tracked, so describe its camera
(static or moving, height, lens) and its lighting in the asset's note or the prompt.

### Save as asset: reuse objects from a Blender take

A successful Blender take can save the objects it built as project assets, so other shots reuse the same character
or prop instead of having the LLM rebuild it (shorter code, faster generation, a consistent look). Open
**Save as asset…** on the take (older takes first need **Find objects to save**). Then pick a collection or a root
object with its children, give it a name and a note for the LLM, and choose the formats:

- **.blend** for Blender shots. It keeps the exact Blender materials, shader nodes and modifiers; the LLM appends it
  with `bpy.data.libraries.load`.
- **.glb** for Three.js shots (and Blender). Procedural materials may not carry over exactly.

The take's exact code is re-run in Blender, posed at the first frame, and the chosen objects are exported into
`assets/`, centred on the origin with their base at z = 0 (optional), without their animation unless you keep it.
A small `<file>.json` next to each saved file holds its description and note, which the LLM receives when the asset
is attached to a shot ("Attach a project file" in the Scene assets panel). The LLM is asked to put each reusable
thing in its own collection, so new takes list their objects by name.

**Reference images and vision:** reference images are sent to the LLM as pictures when `LLM_VISION` allows it.
The default `auto` sends them to models known to accept images: MiniMax-M4 (the default) and Claude. For another
model, set `LLM_VISION=true` if it accepts images, or `false` if requests with images fail. Without vision the LLM
only gets each reference image's name, size and note, so describe the image in the note.

### The LLM

The LLM is reached through the Anthropic Messages API format, so any compatible endpoint works. The default is
**MiniMax M4**:

```bash
LLM_API_KEY=...                                  # or MINIMAX_API_KEY
LLM_BASE_URL=https://api.minimax.io/anthropic    # default
LLM_MODEL=MiniMax-M4                             # default
```

To use Claude, leave `LLM_BASE_URL` empty and set `LLM_MODEL=claude-opus-5-5`. The key can be `LLM_API_KEY`,
`ANTHROPIC_API_KEY` or an `ant auth login` profile. For Claude models the app also turns on adaptive thinking and
server-side refusal fallback.

`LLM_EFFORT` sets how much the model reasons before answering. By default it is `high` for Claude and `low` for
other models: at higher effort MiniMax-M4 can spend its whole output budget (`LLM_MAX_TOKENS`) planning a
detailed scene and never write the code. If a reply still runs out while planning, the app retries once at low
effort with an instruction to write the code right away. Generation usually takes one to a few minutes.

### The code contracts

The system prompts in `src/kwarai_video/codegen.py` define what the generated code must do; the harnesses in
`src/kwarai_video/renderers/` provide the other side.

- **Blender:** the script runs once in an empty scene (no objects, camera, lights or world), with `bpy` and a `KW`
  dict (`width`, `height`, `fps`, `frame_start`, `frame_end`, `duration`, `seed`, `engine`, `assets`). It builds the scene,
  sets `scene.camera` and animates with keyframes. The harness owns resolution, frame range and output, and renders
  PNG frames.
- **Three.js:** the module default-exports `createScene({ THREE, renderer, width, height, fps, duration, seed,
  random, assets })` returning `{ scene, camera, update(t, dt, frame) }`. All animation must come from `t`, so the
  offline render calls `update` for each frame time and never drops frames. Add-ons can be imported from
  `three/addons/...`.

## Things to know about Seedance 2.0

## Things to know about Seedance 2.0

- **Modes don't mix.** First frame, first+last frame and reference mode are mutually exclusive. The app validates this before sending anything.
- **Seed videos need a public URL.** ModelArk takes videos only by URL or asset id. To use a local video, configure the S3-compatible uploader in `.env` (BytePlus TOS, S3, R2, MinIO…). Local images and audio are sent inline as base64.
- **Real human faces** in reference images or videos are rejected unless they are authorised ModelArk assets (`asset://…`).
- **Limits:** clips are 4–15 s. Fast/Mini models support only 480p/720p. Reference videos and audio may total at most 15 s each. Request bodies are capped at 64 MB.
- In the prompt, refer to media as “Image 1”, “Video 1”, “Audio 1”. The shot editor shows each item's label.

## Project layout on disk

Projects live in `KWARAI_WORKSPACE` (default `~/kwarai-projects`) as plain folders, so they can be versioned with git:

```
my-film/
  project.yaml                 # the spec: script, defaults, shots, media, selected takes
  assets/                      # imported seed files
  assets/                      # also scene assets: models, textures, HDRIs, fonts, references, soundtracks
  scenes/<shot>.py | .js       # LLM-written (and hand-edited) code for Blender / Three.js shots
  renders/<shot>/<run>/        # task.json, video.mp4, last_frame.jpg (+ scene code and render.log for 3D takes)
  exports/final.mp4
```

You can edit `project.yaml` directly:

```yaml
name: Lighthouse
script: |
  ## Dusk
  A lighthouse on a cliff at dusk.
default_params:
  model: dreamina-seedance-2-0-260128
  resolution: 720p
  ratio: '16:9'
  duration: 5
  generate_audio: true
  watermark: false
  seed: -1
  return_last_frame: true
shots:
- id: a1b2c3d4
  title: Dusk
  prompt: Slow aerial dolly toward the lighthouse in Image 1, golden hour, waves below
  mode: reference
  media:
  - id: m1
    kind: image
    source: file
    value: lighthouse.png
    role: reference_image
  params: {duration: 8}
  continue_from_previous: false
```

A code-driven shot looks like this in `project.yaml`:

```yaml
- id: e5f6a7b8
  title: Orbit
  engine: threejs            # seedance | blender | threejs
  prompt: A small moon orbits a glowing planet; the camera slowly pushes in
  render: {duration: 8, fps: 30}
  auto_repair: true
  assets:
  - {id: 9a8b7c6d, role: model, file: robot.glb, name: robot, note: hero robot, faces +Z,
     info: 'glTF, 1 mesh(es), 2 material(s); size (0.8, 1.9, 0.6), center (0, 0.95, 0), Y-up'}
```

In-flight Seedance tasks are recorded in `task.json`. If the app restarts, it resumes polling them. Local renders
interrupted by a restart are marked failed and need to be re-run.

## Development

```bash
uv run pytest
```

Tests mock the ModelArk API with `respx` and use a fake LLM and renderer, so no API calls or credits are used.
`tests/test_renderers.py` also renders real scenes with Blender and headless Chromium when they are installed,
and skips those tests otherwise.
