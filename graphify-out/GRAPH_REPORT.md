# Graph Report - kwarai-video  (2026-12-29)

## Corpus Check
- 77 files · ~78,594 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 4 file(s) not represented in the graph (top: (none) 2, .example 1, .lock 1)

## Summary
- 1739 nodes · 6092 edges · 71 communities (53 shown, 18 thin omitted)
- Extraction: 84% EXTRACTED · 16% INFERRED · 0% AMBIGUOUS · INFERRED: 977 edges (avg confidence: 0.91)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `e5926394`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- Shot
- htmx.min.js
- app.py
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
- test_edit_services.py
- edit/models.py
- forms.py
- .load
- RenderSettings
- RunStatus
- CodeJobRunner
- code.py
- shot_or_404
- shots.py
- threejs.py
- Project
- idiomorph.min.js
- blender_harness.py
- test_code_jobs.py
- render
- steps
- code-editor.js
- Workspace
- kwarai-video
- FasterWhisper
- SeedanceError
- _next_frame
- edit/jobs.py
- app.js
- kwarai_video/__init__.py
- Reject
- deps.py
- pytest
- LICENSES.md
- kwarai-video
- stitch.py
- EditDoc
- load_project
- test_edit_web.py
- edit.py
- Cue
- render.py
- silence.py
- Path
- .render_frames
- Transcript
- fakes.py
- status_of
- EditBroken
- .submit
- files.py
- FakeLLM
- AnthropicCompatibleLLM
- LLM
- CodegenError
- make_image_maker
- pick_transcriber
- FirstAvailable
- split_into_shots

## God Nodes (most connected - your core abstractions)
1. `Workspace` - 101 edges
2. `Shot` - 87 edges
3. `Project` - 67 edges
4. `Engine` - 66 edges
5. `back()` - 62 edges
6. `RenderSettings` - 60 edges
7. `JobManager` - 53 edges
8. `load_project()` - 49 edges
9. `Run` - 40 edges
10. `EditDoc` - 40 edges

## Surprising Connections (you probably didn't know these)
- `test_vision_setting()` --uses--> `Settings`  [INFERRED]
  tests/test_codegen.py → src/kwarai_video/config.py
- `test_only_one_job_runs_per_project_and_a_job_can_be_cancelled()` --uses--> `EditBusy`  [INFERRED]
  tests/test_edit_services.py → src/kwarai_video/edit/jobs.py
- `runner_for()` --uses--> `EditJobRunner`  [INFERRED]
  tests/test_edit_services.py → src/kwarai_video/edit/jobs.py
- `test_suggestions_send_project_images_as_thumbnails_when_the_llm_can_see()` --uses--> `EditJobRunner`  [INFERRED]
  tests/test_edit_services.py → src/kwarai_video/edit/jobs.py
- `test_stitch_selected_takes()` --uses--> `MediaKind`  [INFERRED]
  tests/test_stitch.py → src/kwarai_video/models.py

## Import Cycles
- None detected.

## Communities (71 total, 18 thin omitted)

### Community 0 - "Shot"
Cohesion: 0.05
Nodes (61): kind_for_path(), mime_type(), BlenderEngine, MediaKind, MediaRef, MediaSource, ModelVariant, OutputParams (+53 more)

### Community 1 - "htmx.min.js"
Cohesion: 0.05
Nodes (135): A(), Ae(), an(), at(), B(), Be(), bn(), bt() (+127 more)

### Community 2 - "app.py"
Cohesion: 0.11
Nodes (6): env_files(), get_settings(), Settings, make_uploader(), NullUploader, S3Uploader

### Community 3 - "runs.py"
Cohesion: 0.17
Nodes (18): describe_saved(), run_or_404(), header(), Toast, blender_take(), cancel_run(), delete_run(), _events() (+10 more)

### Community 4 - "kwarai_video/assets.py"
Cohesion: 0.09
Nodes (31): asset_name(), _bounds_of(), clean_name(), default_role(), _fmt_bounds(), _hdr_size(), inspect(), _inspect_gltf() (+23 more)

### Community 5 - "test_renderers.py"
Cohesion: 0.18
Nodes (16): BlenderRenderer, progress(), _assets(), consume(), frames_of(), test_blender_composites_over_background_video(), test_blender_error_reports_traceback(), test_blender_imports_gltf_and_loads_texture() (+8 more)

### Community 6 - "projects.py"
Cohesion: 0.20
Nodes (22): load_project(), back(), project_rev(), create_project(), delete_project(), empty_project_trash(), empty_trash(), entry_or_404() (+14 more)

### Community 7 - "Engine"
Cohesion: 0.14
Nodes (15): Engine, SeedanceClient, create_app(), FakeBlenderRenderer, FakeRenderer, test_blender_shot_gets_a_still_preview(), test_code_driven_shot_flow(), test_code_job_runs_in_the_background_and_streams() (+7 more)

### Community 8 - "renderers/__init__.py"
Cohesion: 0.12
Nodes (10): add_soundtrack(), finalize(), FrameEncoder, kill(), RenderError, RenderOutput, run_logged(), start_logged() (+2 more)

### Community 9 - "pytest"
Cohesion: 0.18
Nodes (16): _llm_with(), _sse(), test_brief_includes_style_script_and_output(), test_claude_request_adds_thinking_and_fallback(), handler(), test_client_errors_are_not_retried(), test_connection_errors_are_retried_too(), handler() (+8 more)

### Community 10 - "test_web.py"
Cohesion: 0.17
Nodes (23): first_shot_id(), make_client(), read_sse(), search1(), shots_of(), stream_in_thread(), test_deleted_things_go_to_the_trash_and_can_be_undone(), test_failed_download_can_be_retried_from_the_takes_panel() (+15 more)

### Community 12 - "JobManager"
Cohesion: 0.08
Nodes (8): AlreadyActive, _chosen_run(), _duration(), JobManager, _merge_usage(), RunEvent, Run, utcnow()

### Community 13 - "test_edit_services.py"
Cohesion: 0.18
Nodes (16): TranscribeError, FakeImageMaker, FakeTranscriber, film_for(), runner_for(), settle(), test_a_failing_engine_fails_the_job_with_its_reason(), test_detecting_silence_with_ffmpeg_and_with_the_transcript() (+8 more)

### Community 14 - "edit/models.py"
Cohesion: 0.10
Nodes (16): Insertion, RenderRecord, Segment, Silence, Word, voice_gaps(), parse_whisper_cpp(), fake_transcript() (+8 more)

### Community 15 - "forms.py"
Cohesion: 0.15
Nodes (11): ParamOverrides, apply_shot_form(), first_error(), has_params(), has_render(), merge_media_order(), params_from_form(), render_from_form() (+3 more)

### Community 16 - ".load"
Cohesion: 0.13
Nodes (8): ProjectBroken, ProjectNotFound, test_broken_projects_are_reported_not_hidden(), test_edit_saves_on_exit_only_when_nothing_went_wrong(), test_missing_and_invalid_slugs(), test_projects_are_sorted_by_last_change(), test_trash_and_restore_project(), test_unknown_keys_are_kept_and_written_back()

### Community 17 - "RenderSettings"
Cohesion: 0.14
Nodes (3): RenderSettings, BlenderTools, relevant()

### Community 18 - "RunStatus"
Cohesion: 0.18
Nodes (17): FakeArk, add_shots(), client(), manager(), test_chained_shot_fails_without_previous_take(), test_chained_shot_waits_for_previous_last_frame(), test_download_is_retried(), test_expired_run() (+9 more)

### Community 19 - "CodeJobRunner"
Cohesion: 0.13
Nodes (13): CodeJob, CodeJobRunner, fenced(), make_codegen(), Stream, test_generator_generate_and_repair_messages(), test_generator_retries_once_at_low_effort_after_reasoning_runs_out(), collect() (+5 more)

### Community 20 - "code.py"
Cohesion: 0.17
Nodes (13): new_id(), safe_render(), cancel_job(), code_shot(), code_version(), generate_code(), job_events(), job_or_404() (+5 more)

### Community 21 - "shot_or_404"
Cohesion: 0.18
Nodes (16): fits(), shot_or_404(), shot_url(), assets_url(), attach_asset(), code_shot(), delete_asset(), update_asset() (+8 more)

### Community 22 - "shots.py"
Cohesion: 0.13
Nodes (12): unknown_keys(), safe_merge(), shot_form_sent(), shot_rev(), add_shot(), delete_shot(), duplicate_shot(), move_shot() (+4 more)

### Community 23 - "threejs.py"
Cohesion: 0.14
Nodes (6): _asset_file(), harness_html(), playwright_status(), ThreeJSRenderer, serve(), test_harness_html_embeds_config_safely()

### Community 24 - "Project"
Cohesion: 0.14
Nodes (4): EditJob, EditJobRunner, _sse(), Project

### Community 25 - "idiomorph.min.js"
Cohesion: 0.28
Nodes (14): a(), c(), d(), e(), f(), h(), i(), l() (+6 more)

### Community 26 - "blender_harness.py"
Cohesion: 0.15
Nodes (9): animated(), bounds(), composite_over(), descendants(), describe(), export(), manifest(), recenter() (+1 more)

### Community 27 - "test_code_jobs.py"
Cohesion: 0.27
Nodes (16): RunStatus, SceneAsset, make_video(), code_shot(), manager(), test_asset_validation(), test_assets_reach_renderer_and_soundtrack_is_muxed(), test_auto_repair_off_fails_immediately() (+8 more)

### Community 28 - "render"
Cohesion: 0.11
Nodes (4): attach(), read(), status(), render()

### Community 29 - "steps"
Cohesion: 0.13
Nodes (14): jobs, pytest, name, on, pull_request, push, branches, runs-on (+6 more)

### Community 30 - "code-editor.js"
Cohesion: 0.33
Nodes (13): checkForChanges(), describeCode(), hideNotice(), init(), jsItems(), loadLatest(), pythonItems(), save() (+5 more)

### Community 31 - "Workspace"
Cohesion: 0.16
Nodes (6): TrashEntry, test_stitch_selected_takes(), test_damaged_run_file_does_not_hide_the_others(), test_run_cache_reuses_a_parse_until_the_file_changes(), test_trash_run_and_restore_its_selection(), test_trash_shot_with_its_code_and_takes_then_restore()

### Community 32 - "kwarai-video"
Cohesion: 0.10
Nodes (20): 1. Transcribe the audio, 2. Cut the silence, 3. Subtitles, 4. Add images, 5. Render, Code-driven 3D shots (Blender and Three.js), Development, Editing the film: subtitles, silence cuts, images (+12 more)

### Community 35 - "_next_frame"
Cohesion: 0.19
Nodes (4): Exited, _next_frame(), _png_complete(), test_frames_are_handed_over_once_complete()

### Community 36 - "edit/jobs.py"
Cohesion: 0.10
Nodes (9): _assets_section(), _describe(), asset_name_for(), file_stamp(), safe_filename(), slugify(), _stamp(), _ts() (+1 more)

### Community 41 - "deps.py"
Cohesion: 0.16
Nodes (11): Renderer, get_code_jobs(), get_codegen(), get_edit_jobs(), get_jobs(), get_project(), get_renderers(), get_settings() (+3 more)

### Community 42 - "pytest"
Cohesion: 0.12
Nodes (18): Cut, EditDoc, overlays_of(), settings_version(), subtitles_for(), TimeMap, make_image(), test_a_broken_edit_file_is_reported_not_hidden() (+10 more)

### Community 47 - "stitch.py"
Cohesion: 0.36
Nodes (5): collect_clips(), _has_audio(), stitch(), stitch_project(), StitchError

### Community 48 - "EditDoc"
Cohesion: 0.11
Nodes (25): EditSettings, detect_silence(), extract_audio(), ffprobe_available(), _parse_rate(), probe(), blender_version(), has_filter() (+17 more)

### Community 49 - "load_project"
Cohesion: 0.16
Nodes (25): EditBusy, check_rev(), add_insertion(), cancel_job(), delete_cue(), delete_cut(), delete_insertion(), detect_silence() (+17 more)

### Community 50 - "test_edit_web.py"
Cohesion: 0.22
Nodes (14): edit_page(), film_of(), job_id_of(), llm_calls(), make_edit_client(), rev_of(), row_of(), test_a_broken_edit_file_is_reported() (+6 more)

### Community 51 - "edit.py"
Cohesion: 0.12
Nodes (12): SilenceReport, context(), edit_page(), film_info(), film_of(), is_stale(), load_doc(), page() (+4 more)

### Community 52 - "Cue"
Cohesion: 0.14
Nodes (12): image_block(), _sse(), Cue, brief(), content(), _number(), parse_suggestions(), snap_to_cue() (+4 more)

### Community 53 - "render.py"
Cohesion: 0.10
Nodes (21): SubtitleStyle, command(), _even(), filter_graph(), _follow(), _n(), Overlay, render_edit() (+13 more)

### Community 54 - "silence.py"
Cohesion: 0.15
Nodes (10): intersect(), merge(), parse_silence(), plan_cuts(), SilenceError, subtract(), subtract_one(), test_interval_helpers() (+2 more)

### Community 55 - "Path"
Cohesion: 0.13
Nodes (3): _atomic_write(), Workspace, test_edit_paths_stay_inside_their_folders()

### Community 57 - "Transcript"
Cohesion: 0.11
Nodes (6): Transcript, build_cues(), content_version(), apply_settings(), save_settings_response(), settings_from_form()

### Community 58 - "fakes.py"
Cohesion: 0.10
Nodes (11): aspect_for(), download_image(), ImageError, normalize_image(), OpenAIImages, project_images(), png_data_uri(), test_download_image_checks_the_url_the_size_and_the_content() (+3 more)

### Community 59 - "status_of"
Cohesion: 0.15
Nodes (3): ImageMaker, Transcriber, status_of()

### Community 62 - "files.py"
Cohesion: 0.37
Nodes (7): asset_file(), edit_file(), export_file(), _file(), final_file(), preview_file(), render_file()

### Community 63 - "FakeLLM"
Cohesion: 0.18
Nodes (7): system_prompt(), FakeLLM, _asset_shot(), test_background_video_prompt_for_blender_only(), test_brief_and_system_prompt_list_assets(), test_reference_images_sent_only_with_vision(), test_system_prompts_describe_contracts()

### Community 66 - "CodegenError"
Cohesion: 0.29
Nodes (5): CodegenError, extract_code(), ReasoningExhausted, test_extract_prefers_engine_language_and_largest_block(), test_extract_strips_inline_reasoning_and_validates()

### Community 67 - "make_image_maker"
Cohesion: 0.36
Nodes (4): make_image_maker(), MiniMaxImages, NullImageMaker, test_the_image_maker_follows_the_settings()

### Community 68 - "pick_transcriber"
Cohesion: 0.43
Nodes (4): pick_transcriber(), WhisperCpp, test_missing_engines_say_why_and_the_settings_pick_one(), test_whisper_cpp_adapter_runs_the_binary()

## Knowledge Gaps
- **1 isolated node(s):** `kwarai-video`
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 490 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **18 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Workspace` connect `Path` to `Shot`, `app.py`, `runs.py`, `projects.py`, `Engine`, `test_web.py`, `CodeGenerator`, `JobManager`, `test_edit_services.py`, `.load`, `RunStatus`, `CodeJobRunner`, `test_code_jobs.py`, `Workspace`, `edit/jobs.py`, `deps.py`, `pytest`, `stitch.py`, `EditDoc`, `load_project`, `edit.py`, `Transcript`, `status_of`?**
  _High betweenness centrality (0.078) - this node is a cross-community bridge._
- **Are the 38 inferred relationships involving `Workspace` (e.g. with `CodeJobRunner` and `JobManager`) actually correct?**
  _`Workspace` has 38 INFERRED edges - model-reasoned connections that need verification._
- **What connects `kwarai-video` to the rest of the system?**
  _1 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Shot` be split into smaller, more focused modules?**
  _Cohesion score 0.05142428785607196 - nodes in this community are weakly interconnected._
- **Why does `Shot` connect `Shot` to `projects.py`, `pytest`, `test_web.py`, `CodeGenerator`, `JobManager`, `forms.py`, `RunStatus`, `CodeJobRunner`, `code.py`, `shot_or_404`, `shots.py`, `test_code_jobs.py`, `Workspace`, `edit/jobs.py`, `deps.py`, `Path`, `.render_frames`, `.submit`, `FakeLLM`?**
  _High betweenness centrality (0.041) - this node is a cross-community bridge._
- **Are the 46 inferred relationships involving `Shot` (e.g. with `CodeJobRunner` and `_chosen_run()`) actually correct?**
  _`Shot` has 46 INFERRED edges - model-reasoned connections that need verification._
- **Should `htmx.min.js` be split into smaller, more focused modules?**
  _Cohesion score 0.05094922737306843 - nodes in this community are weakly interconnected._