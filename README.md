# kwarai-video

A local web studio for planning and rendering AI-generated videos with **Seedance 2.0** on **BytePlus ModelArk**.

A **project** holds a script that is broken into **shots**. Each shot has:

- a **prompt** (sent to the model) and a script excerpt (for your reference)
- a **generation mode**: text only, first frame, first + last frame, or references (up to 9 images, 3 videos and 3 audio clips)
- **seed media**: local files, public URLs, or ModelArk `asset://` ids
- **output parameters** (model variant, resolution, aspect ratio, duration, seed, audio, watermark), inherited from project defaults and overridable per shot
- an optional **continue from previous shot** link, which uses the previous take's last frame as this shot's first frame

Each generation is a **take**. Takes are downloaded locally (ModelArk URLs expire after 24 h); you pick one per shot, and the selected takes are stitched into `exports/final.mp4` with ffmpeg.

## Setup

```bash
uv sync                 # add --extra s3 to enable the video uploader
cp .env.example .env    # then set ARK_API_KEY
uv run kwarai-video     # http://127.0.0.1:8000
```

`ffmpeg`/`ffprobe` must be on the PATH for media checks and stitching.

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
  renders/<shot>/<run>/        # task.json, video.mp4, last_frame.jpg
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

In-flight tasks are recorded in `task.json`. If the app restarts, it resumes polling them.

## Development

```bash
uv run pytest
```

Tests mock the ModelArk API with `respx`. No API calls or credits are used.
