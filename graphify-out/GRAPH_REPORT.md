# Graph Report - kwarai-video  (2026-12-29)

## Corpus Check
- 77 files · ~77,885 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 4 file(s) not represented in the graph (top: (none) 2, .example 1, .lock 1)

## Summary
- 1731 nodes · 6096 edges · 62 communities (47 shown, 15 thin omitted)
- Extraction: 84% EXTRACTED · 16% INFERRED · 0% AMBIGUOUS · INFERRED: 998 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `33538e33`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- MediaKind
- htmx.min.js
- payload.py
- runs.py
- kwarai_video/assets.py
- test_renderers.py
- projects.py
- Engine
- RenderError
- pytest
- test_web.py
- Shot
- JobManager
- test_edit_services.py
- .run_dir
- kwarai_video/models.py
- .load
- BlenderRenderer
- RunStatus
- CodeJobRunner
- deps.py
- routes/media.py
- shots.py
- threejs.py
- EditJobRunner
- idiomorph.min.js
- blender_harness.py
- test_code_jobs.py
- steps
- code-editor.js
- Workspace
- kwarai-video
- Transcript
- SeedanceError
- _next_frame
- edit/jobs.py
- app.js
- kwarai_video/__init__.py
- Reject
- _merge_usage
- pytest
- LICENSES.md
- kwarai-video
- app.py
- EditDoc
- load_project
- test_edit_web.py
- edit.py
- Cue
- subtitles.py
- silence.py
- Path
- RenderSettings
- build_cues
- upload_image
- config.py
- ProjectBroken
- Reject

## God Nodes (most connected - your core abstractions)
1. `Workspace` - 102 edges
2. `Shot` - 87 edges
3. `Project` - 67 edges
4. `Engine` - 66 edges
5. `back()` - 62 edges
6. `RenderSettings` - 60 edges
7. `JobManager` - 53 edges
8. `load_project()` - 49 edges
9. `EditJobRunner` - 46 edges
10. `EditDoc` - 41 edges

## Surprising Connections (you probably didn't know these)
- `test_vision_setting()` --uses--> `Settings`  [INFERRED]
  tests/test_codegen.py → src/kwarai_video/config.py
- `test_split_into_shots()` --calls--> `split_into_shots()`  [INFERRED]
  tests/test_web.py → src/kwarai_video/web/script.py
- `test_generator_retries_once_at_low_effort_after_reasoning_runs_out()` --uses--> `ReasoningExhausted`  [INFERRED]
  tests/test_codegen.py → src/kwarai_video/codegen.py
- `test_ready_requires_key_for_custom_endpoint()` --uses--> `AnthropicCompatibleLLM`  [INFERRED]
  tests/test_codegen.py → src/kwarai_video/codegen.py
- `make_codegen()` --uses--> `CodeGenerator`  [INFERRED]
  tests/fakes.py → src/kwarai_video/codegen.py

## Import Cycles
- None detected.

## Communities (62 total, 15 thin omitted)

### Community 0 - "MediaKind"
Cohesion: 0.19
Nodes (26): MediaKind, MediaRef, MediaSource, Role, ShotMode, _ordered_media(), prompt_labels(), FakeUploader (+18 more)

### Community 1 - "htmx.min.js"
Cohesion: 0.05
Nodes (135): A(), Ae(), an(), at(), B(), Be(), bn(), bt() (+127 more)

### Community 2 - "payload.py"
Cohesion: 0.11
Nodes (11): mime_type(), build_payload(), data_uri(), _item(), PayloadError, redact(), resolve_media_url(), make_uploader() (+3 more)

### Community 3 - "runs.py"
Cohesion: 0.11
Nodes (22): run_or_404(), attach(), header(), read(), Toast, shot_form_sent(), ShotForm, StaleForm (+14 more)

### Community 4 - "kwarai_video/assets.py"
Cohesion: 0.08
Nodes (39): asset_name(), _bounds_of(), clean_name(), default_role(), describe_saved(), fits(), _fmt_bounds(), _hdr_size() (+31 more)

### Community 5 - "test_renderers.py"
Cohesion: 0.11
Nodes (20): finalize(), kill(), progress(), RenderOutput, run_logged(), start_logged(), wait_logged(), _assets() (+12 more)

### Community 6 - "projects.py"
Cohesion: 0.16
Nodes (26): back(), has_params(), has_render(), params_from_form(), project_rev(), render_from_form(), create_project(), delete_project() (+18 more)

### Community 7 - "Engine"
Cohesion: 0.11
Nodes (17): get_settings(), Settings, SeedanceClient, create_app(), FakeBlenderRenderer, FakeRenderer, make_codegen(), test_blender_shot_gets_a_still_preview() (+9 more)

### Community 8 - "RenderError"
Cohesion: 0.23
Nodes (3): FrameEncoder, RenderError, tail()

### Community 9 - "pytest"
Cohesion: 0.09
Nodes (22): AnthropicCompatibleLLM, CodegenError, extract_code(), ReasoningExhausted, _llm_with(), _sse(), test_claude_request_adds_thinking_and_fallback(), handler() (+14 more)

### Community 10 - "test_web.py"
Cohesion: 0.14
Nodes (24): first_shot_id(), make_client(), read_sse(), search1(), shots_of(), stream_in_thread(), test_deleted_things_go_to_the_trash_and_can_be_undone(), test_failed_download_can_be_retried_from_the_takes_panel() (+16 more)

### Community 11 - "Shot"
Cohesion: 0.10
Nodes (24): CodeGenerator, CodeResult, system_prompt(), _chosen_run(), Engine, Project, Shot, _check_audio() (+16 more)

### Community 12 - "JobManager"
Cohesion: 0.09
Nodes (6): AlreadyActive, _duration(), JobManager, RunEvent, ValidationFailed, Run

### Community 13 - "test_edit_services.py"
Cohesion: 0.07
Nodes (28): download_image(), ImageError, make_image_maker(), MiniMaxImages, NullImageMaker, OpenAIImages, _yaml_error(), FakeImageMaker (+20 more)

### Community 14 - ".run_dir"
Cohesion: 0.24
Nodes (5): _stamp(), test_stitch_selected_takes(), test_damaged_run_file_does_not_hide_the_others(), test_run_cache_reuses_a_parse_until_the_file_changes(), test_trash_shot_with_its_code_and_takes_then_restore()

### Community 15 - "kwarai_video/models.py"
Cohesion: 0.09
Nodes (15): BlenderEngine, ModelVariant, OutputParams, ParamOverrides, unknown_keys(), clock(), since(), usage_text() (+7 more)

### Community 16 - ".load"
Cohesion: 0.15
Nodes (6): ProjectNotFound, test_broken_projects_are_reported_not_hidden(), test_edit_saves_on_exit_only_when_nothing_went_wrong(), test_missing_and_invalid_slugs(), test_projects_are_sorted_by_last_change(), test_unknown_keys_are_kept_and_written_back()

### Community 18 - "RunStatus"
Cohesion: 0.21
Nodes (17): FakeArk, add_shots(), client(), manager(), test_chained_shot_fails_without_previous_take(), test_chained_shot_waits_for_previous_last_frame(), test_download_is_retried(), test_expired_run() (+9 more)

### Community 19 - "CodeJobRunner"
Cohesion: 0.13
Nodes (11): CodeJob, CodeJobRunner, _sse(), fenced(), Stream, collect(), shot_in(), test_job_can_be_cancelled() (+3 more)

### Community 20 - "deps.py"
Cohesion: 0.05
Nodes (31): new_id(), Renderer, get_code_jobs(), get_codegen(), get_edit_jobs(), get_jobs(), get_project(), get_renderers() (+23 more)

### Community 21 - "routes/media.py"
Cohesion: 0.20
Nodes (12): kind_for_path(), default_role(), shot_url(), merge_media_order(), _auto_mode(), delete_media(), link_media(), move_media() (+4 more)

### Community 22 - "shots.py"
Cohesion: 0.12
Nodes (15): RenderOverrides, normalize_roles(), shot_or_404(), apply_shot_form(), safe_merge(), safe_render(), shot_rev(), add_shot() (+7 more)

### Community 23 - "threejs.py"
Cohesion: 0.15
Nodes (6): _asset_file(), harness_html(), playwright_status(), ThreeJSRenderer, serve(), test_harness_html_embeds_config_safely()

### Community 24 - "EditJobRunner"
Cohesion: 0.06
Nodes (8): LLM, ImageMaker, EditJob, EditJobRunner, _sse(), SilenceReport, Suggester, status_of()

### Community 25 - "idiomorph.min.js"
Cohesion: 0.28
Nodes (14): a(), c(), d(), e(), f(), h(), i(), l() (+6 more)

### Community 26 - "blender_harness.py"
Cohesion: 0.15
Nodes (9): animated(), bounds(), composite_over(), descendants(), describe(), export(), manifest(), recenter() (+1 more)

### Community 27 - "test_code_jobs.py"
Cohesion: 0.27
Nodes (16): RunStatus, SceneAsset, make_wav(), code_shot(), manager(), test_asset_validation(), test_assets_reach_renderer_and_soundtrack_is_muxed(), test_auto_repair_off_fails_immediately() (+8 more)

### Community 29 - "steps"
Cohesion: 0.13
Nodes (14): jobs, pytest, name, on, pull_request, push, branches, runs-on (+6 more)

### Community 30 - "code-editor.js"
Cohesion: 0.33
Nodes (13): checkForChanges(), describeCode(), hideNotice(), init(), jsItems(), loadLatest(), pythonItems(), save() (+5 more)

### Community 31 - "Workspace"
Cohesion: 0.15
Nodes (4): TrashEntry, Workspace, test_trash_and_restore_project(), test_trash_run_and_restore_its_selection()

### Community 32 - "kwarai-video"
Cohesion: 0.15
Nodes (12): Code-driven 3D shots (Blender and Three.js), Development, Editing the film: subtitles, silence cuts, images, Keeping your work safe, kwarai-video, Project layout on disk, Save as asset: reuse objects from a Blender take, Scene assets: models, textures, HDRIs, fonts, reference images, soundtracks, background videos (+4 more)

### Community 33 - "Transcript"
Cohesion: 0.07
Nodes (19): RenderRecord, Segment, Transcript, Word, FasterWhisper, FirstAvailable, parse_whisper_cpp(), pick_transcriber() (+11 more)

### Community 35 - "_next_frame"
Cohesion: 0.13
Nodes (5): BlenderTools, Exited, _next_frame(), _png_complete(), test_frames_are_handed_over_once_complete()

### Community 36 - "edit/jobs.py"
Cohesion: 0.08
Nodes (14): asset_name_for(), command(), _even(), filter_graph(), _n(), Overlay, Subtitles, write_subtitle_files() (+6 more)

### Community 42 - "pytest"
Cohesion: 0.08
Nodes (25): aspect_for(), project_images(), Cut, overlays_of(), subtitles_for(), TimeMap, voice_gaps(), make_image() (+17 more)

### Community 47 - "app.py"
Cohesion: 0.09
Nodes (13): detect_silence(), extract_audio(), ffprobe_available(), _parse_rate(), blender_version(), collect_clips(), _has_audio(), stitch() (+5 more)

### Community 48 - "EditDoc"
Cohesion: 0.11
Nodes (22): EditDoc, EditSettings, _follow(), render_edit(), settings_version(), probe(), make_film(), bright_pixels() (+14 more)

### Community 49 - "load_project"
Cohesion: 0.21
Nodes (22): EditBusy, load_project(), check_rev(), add_insertion(), cancel_job(), delete_cue(), delete_cut(), delete_insertion() (+14 more)

### Community 50 - "test_edit_web.py"
Cohesion: 0.17
Nodes (15): split_into_shots(), edit_page(), film_of(), job_id_of(), llm_calls(), make_edit_client(), rev_of(), row_of() (+7 more)

### Community 51 - "edit.py"
Cohesion: 0.13
Nodes (12): EditBroken, context(), edit_page(), film_info(), film_of(), load_doc(), page(), panels() (+4 more)

### Community 52 - "Cue"
Cohesion: 0.14
Nodes (10): image_block(), Cue, Insertion, brief(), content(), _number(), parse_suggestions(), snap_to_cue() (+2 more)

### Community 53 - "subtitles.py"
Cohesion: 0.14
Nodes (11): SubtitleStyle, ass_color(), ass_escape(), ass_time(), cues_as_lines(), _hms(), _pack(), to_ass() (+3 more)

### Community 54 - "silence.py"
Cohesion: 0.14
Nodes (11): Silence, intersect(), merge(), parse_silence(), plan_cuts(), SilenceError, subtract(), subtract_one() (+3 more)

### Community 55 - "Path"
Cohesion: 0.12
Nodes (4): utcnow(), _atomic_write(), content_version(), test_edit_paths_stay_inside_their_folders()

### Community 56 - "RenderSettings"
Cohesion: 0.19
Nodes (6): _assets_section(), brief(), _describe(), RenderSettings, conform_background(), add_soundtrack()

### Community 57 - "build_cues"
Cohesion: 0.20
Nodes (5): build_cues(), first_error(), apply_settings(), rebuild_cues(), settings_from_form()

### Community 58 - "upload_image"
Cohesion: 0.20
Nodes (4): normalize_image(), insertion_or_404(), _store_image(), upload_image()

## Knowledge Gaps
- **1 isolated node(s):** `kwarai-video`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 483 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **15 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Workspace` connect `Workspace` to `MediaKind`, `payload.py`, `runs.py`, `projects.py`, `Engine`, `test_web.py`, `Shot`, `JobManager`, `test_edit_services.py`, `.run_dir`, `.load`, `RunStatus`, `CodeJobRunner`, `deps.py`, `EditJobRunner`, `test_code_jobs.py`, `edit/jobs.py`, `app.py`, `EditDoc`, `load_project`, `edit.py`, `Path`, `build_cues`, `upload_image`?**
  _High betweenness centrality (0.082) - this node is a cross-community bridge._
- **Are the 39 inferred relationships involving `Workspace` (e.g. with `CodeJobRunner` and `EditJobRunner`) actually correct?**
  _`Workspace` has 39 INFERRED edges - model-reasoned connections that need verification._
- **What connects `kwarai-video` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `htmx.min.js` be split into smaller, more focused modules?**
  _Cohesion score 0.05094922737306843 - nodes in this community are weakly interconnected._
- **Why does `back()` connect `projects.py` to `runs.py`, `kwarai_video/assets.py`, `deps.py`, `routes/media.py`, `shots.py`, `load_project`, `edit.py`, `build_cues`, `upload_image`?**
  _High betweenness centrality (0.036) - this node is a cross-community bridge._
- **Are the 46 inferred relationships involving `Shot` (e.g. with `CodeJobRunner` and `_chosen_run()`) actually correct?**
  _`Shot` has 46 INFERRED edges - model-reasoned connections that need verification._
- **Should `payload.py` be split into smaller, more focused modules?**
  _Cohesion score 0.10984848484848485 - nodes in this community are weakly interconnected._