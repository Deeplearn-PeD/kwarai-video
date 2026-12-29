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

Once the takes are stitched, the Export section gets an **Edit the film** link. It opens the editing stage for
`exports/final.mp4`: transcribe its audio, cut the parts without voice, add subtitles, illustrate the narrative
with images, and render. The edit is non-destructive: the original film is never changed, every decision is kept
in `edit/edit.yaml` (hand-editable, like `project.yaml`), and rendering produces a new `final_edited.mp4`.
Everything runs on this machine with ffmpeg and an on-device Whisper; the LLM only *suggests* where images
would help, and an image model is called only when you ask for an image to be generated.

**Setup.** ffmpeg (a build with libass for burned-in subtitles) and a speech-to-text engine:
`uv sync --extra stt` for faster-whisper (on an NVIDIA GPU also
`uv pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`; otherwise it runs on the CPU), or a whisper.cpp binary
(`WHISPER_BIN`) with a `ggml-*.bin` model in `WHISPER_MODEL_DIR`. Generating images is optional and needs
`IMAGE_PROVIDER` (`openai` for any OpenAI-compatible image endpoint, or `minimax`). The status bar shows what is
available as **Speech to text** and **Image generation**, with the reason when something is not.

### The editing page

The original film plays on the left, above a **timeline strip** of the whole film: speech, silence, cuts,
subtitles and images, each in its lane. Click anything there, in the transcript, in a cut or in a subtitle, and
the player jumps to that moment. All times you see are in the *original* film; the edited length is shown next
to it. The panels on the right follow the order of the work. Each step runs as a background job with a progress
bar and a **Cancel** button (one job at a time per project); when it finishes, the page updates by itself.

### 1. Transcribe the audio

Pick a **Language** (or detect automatically) and click **Transcribe the audio**. ffmpeg extracts the audio
and the speech-to-text engine hears it, with the project's script as a hint (which helps with its names and
terms). faster-whisper downloads its model on the first run (`WHISPER_MODEL`, `large-v3-turbo` by default,
about 1.6 GB; `small` is a quick test on the CPU). What was heard is kept verbatim in
`edit/transcript.json`, with word timestamps, and shown under **Transcript**.

The subtitles are built from it at once, and so are the cuts for the parts without voice, so you could render
right away. Transcribing again rebuilds both, but keeps what you typed by hand.

### 2. Cut the silence

Under **Find**, choose what counts as silence: **gaps in the transcript** (the default: no voice, even over
music), **ffmpeg silencedetect** (no sound at all, with its **Threshold** in dB), or both. **Shortest cut** is
the smallest cut worth making and **Padding kept** is left before and after every speech region, so words are
never clipped. **Save** keeps these rules; **Save & detect** replans the cuts with them.

The table lists the cuts with their times. Untick one to keep that pause, change its from and to (seconds in
the original film), remove it with ✕, or add one in the last row, then **Save cuts**. A cut is never placed
through a subtitle (a cue marks speech), its ends sit on the frame grid (so picture and sound stay in step),
and cuts you added by hand survive every detection.

### 3. Subtitles

The cues come from the transcript's words: a sentence end or a pause ends a cue, and lines fit the width you
allow. The form sets how they look: the **Font** (any family fontconfig knows), **Size**, **Colour**,
**Outline** and its colour, **Shadow**, **Position**, **Margin** and **Bold**; and how they are shown: burned
into the picture, as a toggleable track in the file, or as sidecar files only. Under **Line rules** are the
characters per line, the maximum lines, the longest and shortest cue and the gap between cues; changing them
rebuilds the cues (**Save & rebuild subtitles**), keeping the ones you typed by hand.

In the list, click a cue's time to hear it, fix its text, untick it to hide it, remove it with ✕, or add one
in the last row, then **Save subtitles**. A hidden or empty cue still marks speech, so silence is never cut
through it. **subtitles of the original (.srt)** downloads the subtitles for the unedited film.

### 4. Add images

Type any extra instructions (a style, "no text", what to avoid) and click **Suggest where images would help**.
The LLM reads the transcript and proposes up to 8 moments, each with a reason, a prompt for an image, and a
project image when one fits (as thumbnails when `LLM_VISION` allows it). Each suggestion is a card with the
moment (click it to jump there), the reason, and the image: pick a **project image**, **Upload** one, **Fetch**
one from a URL, or **Generate** it from the prompt. Then **Accept** it, or **Dismiss** it (dismissed ones can
be restored).

**Show as** picks how the image appears: a **full-frame insert**, which covers the picture while the voice
continues (with a slow zoom so the still does not look frozen), or a **picture-in-picture** in a corner, when
seeing the speaker still matters. **At** and **For** set when and how long; **Fade in and out** softens the
edges. **Add an image by hand** does the same without the LLM. Uploaded, fetched and generated images become
files in the project's `assets/`.

### 5. Render

**Preview** renders a small, fast film (640 pixels wide) to check the edit; **Final cut** renders the full
quality with the same encoding as the stitch. Either way it is one ffmpeg pass: the cuts, the images, the
subtitles and, under **Settings**, loudness normalisation (−16 LUFS) and an optional high-pass filter. The
result plays on the page with links to download the mp4, the `.srt` and `.vtt` sidecars, and the ffmpeg log;
the files are in `exports/`. The page tells you when the edit changed since the last render.

### When the film changes

If the takes are stitched again, the edit warns you that its times may be off, and the Render button stays
disabled until the film is transcribed again. A form filled in from a page that changed elsewhere is refused, as
in the rest of the app; reload it. `edit/edit.yaml` can be edited by hand: a file that cannot be read is reported
with the reason, and unknown keys are kept.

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
