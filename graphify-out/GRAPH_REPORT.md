# Graph Report - kwarai-video  (2026-12-07)

## Corpus Check
- 61 files · ~51,051 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 6 file(s) not represented in the graph (top: (none) 2, .css 2, .example 1)

## Summary
- 1267 nodes · 4432 edges · 47 communities (33 shown, 14 thin omitted)
- Extraction: 81% EXTRACTED · 19% INFERRED · 0% AMBIGUOUS · INFERRED: 852 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `b88b42a9`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Shot
- htmx.min.js
- jobs.py
- runs.py
- kwarai_video/assets.py
- test_renderers.py
- projects.py
- Engine
- renderers/__init__.py
- pytest
- test_web.py
- CodeGenerator
- JobManager
- Sortable.min.js
- Workspace
- templating.py
- .load
- RenderSettings
- RunStatus
- CodeJobRunner
- code.py
- shot_or_404
- shots.py
- threejs.py
- deps.py
- idiomorph.min.js
- blender_harness.py
- test_code_jobs.py
- fakes.py
- steps
- code-editor.js
- TrashEntry
- kwarai-video
- .submit
- SeedanceError
- _next_frame
- slugify
- app.js
- kwarai_video/__init__.py
- Reject
- _merge_usage
- merge_media_order
- LICENSES.md
- kwarai-video

## God Nodes (most connected - your core abstractions)
1. `Shot` - 101 edges
2. `Workspace` - 82 edges
3. `Engine` - 80 edges
4. `RenderSettings` - 63 edges
5. `Project` - 55 edges
6. `JobManager` - 53 edges
7. `Run` - 43 edges
8. `back()` - 43 edges
9. `AssetRole` - 37 edges
10. `load_project()` - 36 edges

## Surprising Connections (you probably didn't know these)
- `test_vision_setting()` --uses--> `Settings`  [INFERRED]
  tests/test_codegen.py → src/kwarai_video/config.py
- `test_split_into_shots()` --calls--> `split_into_shots()`  [INFERRED]
  tests/test_web.py → src/kwarai_video/web/script.py
- `test_blender_lists_exports_and_reuses_objects()` --calls--> `inspect()`  [INFERRED]
  tests/test_renderers.py → src/kwarai_video/assets.py
- `test_client_errors_are_not_retried()` --uses--> `CodegenError`  [INFERRED]
  tests/test_codegen.py → src/kwarai_video/codegen.py
- `test_extract_strips_inline_reasoning_and_validates()` --uses--> `CodegenError`  [INFERRED]
  tests/test_codegen.py → src/kwarai_video/codegen.py

## Import Cycles
- None detected.

## Communities (47 total, 14 thin omitted)

### Community 0 - "Shot"
Cohesion: 0.05
Nodes (68): ffprobe_available(), kind_for_path(), MediaInfo, mime_type(), _parse_rate(), probe(), BlenderEngine, MediaKind (+60 more)

### Community 1 - "htmx.min.js"
Cohesion: 0.07
Nodes (111): A(), Ae(), an(), at(), B(), Be(), bn(), bt() (+103 more)

### Community 2 - "jobs.py"
Cohesion: 0.06
Nodes (13): _assets_section(), CodegenError, _describe(), ReasoningExhausted, env_files(), utcnow(), blender_version(), _ts() (+5 more)

### Community 3 - "runs.py"
Cohesion: 0.11
Nodes (27): describe_saved(), AlreadyActive, load_project(), run_or_404(), header(), Toast, shot_form_sent(), ShotForm (+19 more)

### Community 4 - "kwarai_video/assets.py"
Cohesion: 0.10
Nodes (29): asset_name(), _bounds_of(), default_role(), _fmt_bounds(), _hdr_size(), inspect(), _inspect_gltf(), visit() (+21 more)

### Community 5 - "test_renderers.py"
Cohesion: 0.10
Nodes (23): BlenderRenderer, progress(), collect_clips(), _has_audio(), stitch(), stitch_project(), StitchError, make_video() (+15 more)

### Community 6 - "projects.py"
Cohesion: 0.15
Nodes (28): back(), check_rev(), first_error(), has_params(), has_render(), params_from_form(), project_rev(), StaleForm (+20 more)

### Community 7 - "Engine"
Cohesion: 0.12
Nodes (21): get_settings(), Settings, Engine, SeedanceClient, create_app(), status_of(), FakeRenderer, fenced() (+13 more)

### Community 8 - "renderers/__init__.py"
Cohesion: 0.12
Nodes (11): conform_background(), add_soundtrack(), finalize(), FrameEncoder, kill(), RenderError, RenderOutput, run_logged() (+3 more)

### Community 9 - "pytest"
Cohesion: 0.10
Nodes (21): AnthropicCompatibleLLM, system_prompt(), _llm_with(), _sse(), test_claude_request_adds_thinking_and_fallback(), handler(), test_client_errors_are_not_retried(), test_connection_errors_are_retried_too() (+13 more)

### Community 10 - "test_web.py"
Cohesion: 0.13
Nodes (25): make_image(), first_shot_id(), make_client(), read_sse(), search1(), shots_of(), stream_in_thread(), test_deleted_things_go_to_the_trash_and_can_be_undone() (+17 more)

### Community 11 - "CodeGenerator"
Cohesion: 0.09
Nodes (10): CodeGenerator, CodeResult, extract_code(), _image_block(), LLM, FakeLLM, _asset_shot(), test_background_video_prompt_for_blender_only() (+2 more)

### Community 12 - "JobManager"
Cohesion: 0.12
Nodes (5): _chosen_run(), _duration(), JobManager, RunEvent, Run

### Community 13 - "Sortable.min.js"
Cohesion: 0.12
Nodes (24): a(), ae(), be(), D(), e(), f(), Ft(), g() (+16 more)

### Community 14 - "Workspace"
Cohesion: 0.12
Nodes (7): _atomic_write(), _stamp(), Workspace, test_stitch_selected_takes(), test_damaged_run_file_does_not_hide_the_others(), test_run_cache_reuses_a_parse_until_the_file_changes(), test_trash_shot_with_its_code_and_takes_then_restore()

### Community 15 - "templating.py"
Cohesion: 0.08
Nodes (7): attach(), read(), status(), clock(), render(), since(), usage_text()

### Community 16 - ".load"
Cohesion: 0.11
Nodes (11): content_version(), ProjectBroken, ProjectNotFound, _yaml_error(), test_broken_projects_are_reported_not_hidden(), test_edit_saves_on_exit_only_when_nothing_went_wrong(), test_missing_and_invalid_slugs(), test_projects_are_sorted_by_last_change() (+3 more)

### Community 17 - "RenderSettings"
Cohesion: 0.11
Nodes (4): brief(), RenderSettings, BlenderTools, relevant()

### Community 18 - "RunStatus"
Cohesion: 0.21
Nodes (18): RunStatus, FakeArk, add_shots(), client(), manager(), test_chained_shot_fails_without_previous_take(), test_chained_shot_waits_for_previous_last_frame(), test_download_is_retried() (+10 more)

### Community 19 - "CodeJobRunner"
Cohesion: 0.14
Nodes (9): CodeJob, CodeJobRunner, _sse(), collect(), shot_in(), test_job_can_be_cancelled(), test_job_failure_is_reported(), test_job_revises_existing_code_or_takes_instructions() (+1 more)

### Community 20 - "code.py"
Cohesion: 0.18
Nodes (13): shot_url(), safe_render(), cancel_job(), code_shot(), code_version(), generate_code(), job_events(), job_or_404() (+5 more)

### Community 21 - "shot_or_404"
Cohesion: 0.20
Nodes (15): clean_name(), fits(), shot_or_404(), assets_url(), attach_asset(), code_shot(), delete_asset(), update_asset() (+7 more)

### Community 22 - "shots.py"
Cohesion: 0.14
Nodes (11): new_id(), unknown_keys(), shot_rev(), add_shot(), delete_shot(), duplicate_shot(), move_shot(), _PreviewUploader (+3 more)

### Community 23 - "threejs.py"
Cohesion: 0.12
Nodes (6): _asset_file(), harness_html(), playwright_status(), ThreeJSRenderer, serve(), test_harness_html_embeds_config_safely()

### Community 24 - "deps.py"
Cohesion: 0.14
Nodes (10): Renderer, get_code_jobs(), get_codegen(), get_jobs(), get_project(), get_renderers(), get_settings(), get_threejs() (+2 more)

### Community 25 - "idiomorph.min.js"
Cohesion: 0.28
Nodes (14): a(), c(), d(), e(), f(), h(), i(), l() (+6 more)

### Community 26 - "blender_harness.py"
Cohesion: 0.15
Nodes (9): animated(), bounds(), composite_over(), descendants(), describe(), export(), manifest(), recenter() (+1 more)

### Community 27 - "test_code_jobs.py"
Cohesion: 0.31
Nodes (14): make_wav(), code_shot(), manager(), test_asset_validation(), test_assets_reach_renderer_and_soundtrack_is_muxed(), test_auto_repair_off_fails_immediately(), test_background_validation(), test_background_video_reaches_blender_renderer_only() (+6 more)

### Community 28 - "fakes.py"
Cohesion: 0.15
Nodes (3): FakeBlenderRenderer, make_glb(), Stream

### Community 29 - "steps"
Cohesion: 0.13
Nodes (14): jobs, pytest, name, on, pull_request, push, branches, runs-on (+6 more)

### Community 30 - "code-editor.js"
Cohesion: 0.33
Nodes (13): checkForChanges(), describeCode(), hideNotice(), init(), jsItems(), loadLatest(), pythonItems(), save() (+5 more)

### Community 32 - "kwarai-video"
Cohesion: 0.15
Nodes (12): Code-driven 3D shots (Blender and Three.js), Development, Keeping your work safe, kwarai-video, Project layout on disk, Save as asset: reuse objects from a Blender take, Scene assets: models, textures, HDRIs, fonts, reference images, soundtracks, background videos, Setup (+4 more)

### Community 35 - "_next_frame"
Cohesion: 0.20
Nodes (4): Exited, _next_frame(), _png_complete(), test_frames_are_handed_over_once_complete()

## Knowledge Gaps
- **1 isolated node(s):** `kwarai-video`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 344 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **14 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Workspace` connect `Workspace` to `Shot`, `.submit`, `jobs.py`, `runs.py`, `slugify`, `test_renderers.py`, `projects.py`, `Engine`, `test_web.py`, `JobManager`, `.load`, `RunStatus`, `CodeJobRunner`, `deps.py`, `test_code_jobs.py`, `TrashEntry`?**
  _High betweenness centrality (0.083) - this node is a cross-community bridge._
- **Are the 67 inferred relationships involving `Shot` (e.g. with `_assets_section()` and `brief()`) actually correct?**
  _`Shot` has 67 INFERRED edges - model-reasoned connections that need verification._
- **What connects `kwarai-video` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Shot` be split into smaller, more focused modules?**
  _Cohesion score 0.0546831955922865 - nodes in this community are weakly interconnected._
- **Why does `Shot` connect `Shot` to `.submit`, `jobs.py`, `projects.py`, `Engine`, `test_web.py`, `CodeGenerator`, `JobManager`, `Workspace`, `.load`, `RenderSettings`, `RunStatus`, `CodeJobRunner`, `code.py`, `shot_or_404`, `shots.py`, `deps.py`, `test_code_jobs.py`, `TrashEntry`?**
  _High betweenness centrality (0.068) - this node is a cross-community bridge._
- **Are the 31 inferred relationships involving `Workspace` (e.g. with `CodeJobRunner` and `JobManager`) actually correct?**
  _`Workspace` has 31 INFERRED edges - model-reasoned connections that need verification._
- **Should `htmx.min.js` be split into smaller, more focused modules?**
  _Cohesion score 0.07452258965999069 - nodes in this community are weakly interconnected._