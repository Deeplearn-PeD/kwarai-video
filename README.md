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

For the editing stage (subtitles, silence cuts, images) you also need a speech-to-text engine on this machine:

- **faster-whisper** (default): `uv sync --extra stt`. On an NVIDIA GPU, also
  `uv pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`; without them it runs on the CPU.
- **whisper.cpp:** a [whisper.cpp](https://github.com/ggml-org/whisper.cpp) binary (`WHISPER_BIN`) and a
  `ggml-*.bin` model in `WHISPER_MODEL_DIR`.

The interface itself works offline: its libraries are bundled. Only the code editor (Monaco) and Three.js come
from a CDN; without network access the editor falls back to a plain text area.

The status bar at the top of every page shows what is configured and refreshes itself, and lists runs that are
in progress (with a link to their shot).

Settings are read from environment variables or a `.env` file, looked for in the current directory and then in
`~/.config/kwarai-video/.env`; `KW_ENV_FILE` points at a specific file. The footer of every page says which file
was read.

## Code-driven 3D shots (Blender and Three.js)

Pick the engine in the shot editor, or set **Engine for new shots** in the project defaults. Then:

1. **Describe the shot** in the prompt: objects, motion, camera move, lighting, materials. The project's
   **visual style** notes and the shot's script excerpt are sent along, to keep shots consistent. The
   **Check & request preview** panel follows the form as you type, so problems show before anything is spent.
2. Open the shot's **Code** tab. **Generate with LLM** asks the LLM for the scene code in the background: the reply
   streams into the tab while it is written, you can keep working or cancel, and the editor takes the code when
   it is complete. It lands in `scenes/<shot>.py` (Blender) or `scenes/<shot>.js` (Three.js). The tab has a full
   code editor (Monaco, the editor of VS Code) with syntax highlighting and completions for the Blender API
   (`bpy.data.`, `bpy.ops.mesh.`, `KW[...]`), every `THREE.*` class, and the shot's asset names. **Ctrl+S** saves
   without reloading the page. To change the code with the LLM, type feedback ("slower camera, add fog") and
   click **Revise code**.
3. Next to the editor, Three.js shots get a **live preview** that runs the saved code in real time (with
   play/pause and a scrubber) and reloads after each save. Blender shots get **Preview frame**: one half-size
   frame of the saved code, rendered in a few seconds, to check framing and lighting without a full render.
4. **Render** produces a take. If the shot has no code yet, the LLM writes it first. If rendering fails and
   **Auto-repair** is on, the error output goes back to the LLM and the fixed code is rendered, up to
   `MAX_REPAIRS` times. The fix is saved to the scene file. Each take keeps the exact code it rendered and the
   render log. While a take is being rendered, the **Takes** panel shows its progress and the tail of its log,
   and updates by itself the moment something changes.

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

## Keeping your work safe

- **Nothing is deleted for good at once.** Projects, shots and takes go to a trash folder (`.trash/`, in the
  workspace for projects and in the project for shots and takes). The message that confirms a deletion has an
  **Undo** button, and every list has a **Trash** section with **Restore** until you empty it. Restoring a shot
  puts it back at its position with its takes and scene code.
- **One run per shot.** Starting a run for a shot that already has one in progress is refused, so a double click
  or a second browser tab cannot pay for the same generation twice.
- **Generate saves the form first.** The Generate and Render buttons send the shot form along, so what you see
  in the editor is what is generated. A form that was filled in from a page since changed elsewhere (another
  tab, or an edit to `project.yaml`) is refused rather than overwriting that change; reload the page.
- **A paid take is not lost on a network error.** Downloads are retried with backoff. If they still fail, the
  take keeps the address of its video and gets a **Retry download** button; ModelArk hosts the file for about
  24 h.
- **Transient LLM errors are retried** (rate limits, overloaded or unavailable servers, connection errors).
- **A mistake in `project.yaml` is shown, not hidden or undone.** A file that cannot be read is listed under
  **Needs fixing** on the index page, with the reason. Keys this version does not know (a misspelt field, say)
  are kept as they are when the project is saved, and the project page points them out.

## The storyboard

The project page shows every shot as a card with the last frame of its selected take and its length, and the
Export section the total length of the film. Drag the handle on a card (or use the arrow buttons) to reorder
shots; the order of a shot's seed media, which numbers them as "Image 1", "Video 1"..., can be changed the same
way. The ◐ button in the header switches between a light and a dark theme; the choice is remembered.

## Editing the film: subtitles, silence cuts, images

Once the takes are stitched, **Edit the film** (in the Export section) opens the editing stage. It works on
`exports/final.mp4` and never touches it: every decision is kept in `edit/edit.yaml` (hand-editable, like
`project.yaml`), and rendering produces a new `final_edited.mp4`. All of it runs on this machine with ffmpeg
and an on-device Whisper; the LLM only *suggests* where images would help.

1. **Transcribe.** ffmpeg extracts the audio and the speech-to-text engine hears it (the project's script is
   given as a hint, which helps with names and terms). The transcript is kept verbatim in
   `edit/transcript.json`, with word timestamps.
2. **Silence.** The parts without voice (gaps in the transcript, so music does not fool it) or without sound
   (ffmpeg's `silencedetect`) become cuts: padded so words are never clipped, never through a subtitle, and
   snapped to the frame grid so picture and sound stay in step. Untick a cut to keep that pause; add your own.
3. **Subtitles.** Cues are built from the words (a sentence end or a pause ends a cue; lines that fit), and can
   be edited here. They are burned into the picture with the font, size, colour and position you choose (an ASS
   style rendered by libass), or muxed as a toggleable track; `.srt` and `.vtt` sidecars are written either way.
4. **Images.** **Suggest where images would help** sends the transcript to the LLM, which answers with moments,
   a reason and a prompt for each. For each one, pick a project image, upload one, fetch one from a URL, or
   generate it (`IMAGE_PROVIDER`: any OpenAI-compatible image endpoint, or MiniMax). A full-frame insert shows
   the image while the voice continues (with a slow zoom); a picture-in-picture keeps the speaker visible.
5. **Render.** One ffmpeg pass: cut, overlay the images, burn the subtitles, normalise loudness. A preview is
   small and fast; the final cut uses the stitch's encoding settings.

Everything is shown on a timeline strip of the original film (speech, silence, cuts, subtitles, images); click
anything to jump there. If the film is stitched again, the edit says so: the times may be off until it is
transcribed again.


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
  assets/                      # imported seed files, scene assets, and images inserted in the edit
  scenes/<shot>.py | .js       # LLM-written (and hand-edited) code for Blender / Three.js shots
  renders/<shot>/<run>/        # task.json, video.mp4, last_frame.jpg (+ scene code and render.log for 3D takes)
  renders/<shot>/preview.png   # the last still preview of a Blender shot
  .trash/                      # deleted shots and takes, until the trash is emptied
  exports/final.mp4            # the stitched film (never changed by the edit)
  exports/final_edited.mp4     # the edited film, with .srt / .vtt sidecars (+ edit_preview.mp4)
  edit/edit.yaml               # the edit decision list: settings, cuts, subtitle cues, image insertions
  edit/transcript.json         # what the speech-to-text step heard (segments, word timestamps)
  edit/silence.json            # what ffmpeg's silencedetect found
  edit/audio.wav, render/      # the extracted audio, and the files of the last render (subs.ass, render.log)
```

Add `.trash/` to `.gitignore` in projects you version.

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

`task.json` also records what a take used: the parameters, the exact prompt, the address of the video, and the
tokens spent by ModelArk or the LLM (shown on the take).

## Development

```bash
uv run pytest          # no API calls: ModelArk is mocked, the LLM and renderers are fakes
uv run ruff check .    # lint
uv run pyright         # type-check
```

Tests mock the ModelArk API with `respx` and use a fake LLM, renderer, speech-to-text engine and image maker,
so no API calls, model downloads or credits are used. `tests/test_renderers.py` also renders real scenes with
Blender and headless Chromium when they are installed, and skips those tests otherwise. CI installs Chromium so
the Three.js path is always exercised. The editing stage (`tests/test_edit*.py`) renders real films with ffmpeg
on a synthetic film with a tone where there is speech and silence elsewhere.

The web layer is `src/kwarai_video/web/`: `app.py` wires the services, `routes/` holds one module per area
(projects, shots, media, scene code, assets, takes, files, the edit), and `static/` the browser code along
with the bundled libraries in `static/vendor/` (see `LICENSES.md` there). The editing stage is
`src/kwarai_video/edit/`: `models.py` (the EDL), `transcribe.py`, `silence.py`, `subtitles.py`, `suggest.py`,
`images.py`, `render.py` and `jobs.py`.
