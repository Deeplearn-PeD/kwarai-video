"""Workspace: hand-edited project.yaml files, the run cache, edit locks and the trash."""

import json

import pytest

from kwarai_video.models import Engine, Run, RunStatus, Shot, unknown_keys
from kwarai_video.store import ProjectBroken, ProjectNotFound, content_version


def test_broken_projects_are_reported_not_hidden(ws):
    ws.create_project("Good")
    ws.create_project("Broken")
    path = ws.project_dir("broken") / "project.yaml"
    path.write_text("name: Broken\ndefault_params: {duration: 99}\n")
    with pytest.raises(ProjectBroken) as info:
        ws.load("broken")
    assert info.value.error == ("invalid value(s): default_params: duration must be between 4 and 15 seconds, "
                                "or -1 (auto)")
    assert info.value.slug == "broken" and info.value.path == path
    assert [p.name for p in ws.list_projects()] == ["Good"]  # the good ones still open
    assert [(b.slug, b.path) for b in ws.broken_projects()] == [("broken", path)]

    path.write_text("name: Broken\nshots: [{title: x\n")
    with pytest.raises(ProjectBroken, match="YAML syntax error"):
        ws.load("broken")
    assert len(ws.broken_projects()) == 1


def test_missing_and_invalid_slugs(ws):
    ws.create_project("Film")
    with pytest.raises(ProjectNotFound):
        ws.load("missing")
    for slug in ("../elsewhere", ".trash", ""):
        with pytest.raises(ValueError):
            ws.project_dir(slug)
    assert content_version(b"a") != content_version(b"b") and len(content_version(b"a")) == 12


def test_unknown_keys_are_kept_and_written_back(ws):
    """A typo in a hand-edited file must not make the app delete the user's data on the next save."""
    ws.create_project("D")
    path = ws.project_dir("d") / "project.yaml"
    path.write_text(path.read_text().replace(
        "shots: []", "shots: [{id: abcd1234, title: Moon, shotz_note: keep me}]\nshotz: 1\n"))
    project = ws.load("d")
    assert unknown_keys(project) == ["shotz"] and unknown_keys(project.shots[0]) == ["shotz_note"]
    assert unknown_keys(ws.create_project("Plain")) == []
    project.shots[0].title = "Luna"
    ws.save(project)
    text = path.read_text()
    assert "shotz: 1" in text and "shotz_note: keep me" in text and "title: Luna" in text


def test_projects_are_sorted_by_last_change(ws):
    ws.create_project("A")
    ws.create_project("B")
    assert [p.name for p in ws.list_projects()] == ["B", "A"]
    first = ws.load("a")
    first.description = "changed"
    ws.save(first)
    assert [p.name for p in ws.list_projects()] == ["A", "B"]
    assert ws.load("a").updated_at > ws.load("b").updated_at


def test_edit_saves_on_exit_only_when_nothing_went_wrong(ws, project):
    with ws.edit(project.slug) as loaded:
        loaded.name = "Renamed"
    assert ws.load(project.slug).name == "Renamed"
    with pytest.raises(RuntimeError), ws.edit(project.slug) as loaded:
        loaded.name = "Never saved"
        raise RuntimeError("boom")
    assert ws.load(project.slug).name == "Renamed"


def test_run_cache_reuses_a_parse_until_the_file_changes(ws, project):
    run = Run(shot_id="abc", status=RunStatus.RUNNING)
    ws.save_run(project.slug, run)
    first = ws.list_runs(project.slug, "abc")[0]
    assert ws.list_runs(project.slug, "abc")[0] is first
    assert ws.load_run(project.slug, "abc", run.id) is first
    run.status = RunStatus.SUCCEEDED
    ws.save_run(project.slug, run)
    second = ws.list_runs(project.slug, "abc")[0]
    assert second is not first and second.status == RunStatus.SUCCEEDED
    path = ws.run_dir(project.slug, "abc", run.id) / "task.json"  # edited outside the app
    data = json.loads(path.read_text())
    data["error"] = "hand-edited"
    path.write_text(json.dumps(data))
    assert ws.load_run(project.slug, "abc", run.id).error == "hand-edited"


def test_damaged_run_file_does_not_hide_the_others(ws, project):
    good = Run(shot_id="a", status=RunStatus.SUCCEEDED)
    bad = Run(shot_id="b", status=RunStatus.RUNNING)
    ws.save_run(project.slug, good)
    ws.save_run(project.slug, bad)
    (ws.run_dir(project.slug, "b", bad.id) / "task.json").write_text("{not json")
    assert [r.id for _, r in ws.iter_all_runs()] == [good.id]


def test_trash_and_restore_project(ws):
    project = ws.create_project("Film")
    entry = ws.trash("project", "film", ws.project_dir("film"), project.name)
    assert ws.list_projects() == [] and ws.list_trash() == [entry] and entry.kind == "project"
    with pytest.raises(ProjectNotFound):
        ws.load("film")
    ws.create_project("Film")  # the slug is taken again meanwhile
    restored = ws.restore(None, entry.id)
    assert restored.original.endswith("film-2") and ws.load("film-2").name == "Film"
    assert ws.list_trash() == [] and ws.load("film").created_at != ws.load("film-2").created_at
    entry = ws.trash("project", "film-2", ws.project_dir("film-2"), "Film")
    assert ws.empty_trash() == 1 and ws.list_trash() == []
    with pytest.raises(FileNotFoundError):
        ws.trash_entry(None, entry.id)
    with pytest.raises(ValueError):
        ws.trash_entry(None, "../x")


def test_trash_shot_with_its_code_and_takes_then_restore(ws, project):
    shot, other = Shot(title="Moon", prompt="x"), Shot(title="Sun")
    project.shots = [other, shot]
    ws.save(project)
    ws.write_scene(project.slug, Shot(id=shot.id, engine=Engine.BLENDER), "import bpy\n")
    run = Run(shot_id=shot.id, status=RunStatus.SUCCEEDED, video_file="video.mp4")
    ws.save_run(project.slug, run)
    (ws.run_dir(project.slug, shot.id, run.id) / "video.mp4").write_bytes(b"v")
    project.shot(shot.id).selected_run = run.id
    ws.save(project)

    entry = ws.trash_shot(project.slug, shot.id)
    assert entry.kind == "shot" and entry.title == "Moon" and ws.list_trash(project.slug) == [entry]
    assert not (ws.renders_dir(project.slug) / shot.id).exists()
    assert not (ws.scenes_dir(project.slug) / f"{shot.id}.py").exists()
    assert [s.id for s in ws.load(project.slug).shots] == [other.id]

    _, back = ws.restore_shot(project.slug, entry.id)
    assert back.title == "Moon"
    assert [s.id for s in ws.load(project.slug).shots] == [other.id, shot.id]  # back at its old position
    assert (ws.run_dir(project.slug, shot.id, run.id) / "video.mp4").read_bytes() == b"v"
    assert (ws.scenes_dir(project.slug) / f"{shot.id}.py").read_text() == "import bpy\n"
    assert ws.list_trash(project.slug) == []


def test_trash_run_and_restore_its_selection(ws, project):
    (shot,) = project.shots = [Shot(title="Moon")]
    run = Run(shot_id=shot.id, status=RunStatus.SUCCEEDED, video_file="video.mp4")
    ws.save_run(project.slug, run)
    shot.selected_run = run.id
    ws.save(project)
    entry = ws.trash_run(project.slug, shot.id, run.id, selected=True)
    assert ws.list_runs(project.slug, shot.id) == [] and entry.meta["selected"] is True
    ws.restore_run(project.slug, entry.id)
    assert ws.list_runs(project.slug, shot.id)[0].id == run.id
    assert ws.load(project.slug).shot(shot.id).selected_run == run.id
    entry = ws.trash_run(project.slug, shot.id, run.id, selected=False)
    ws.purge(project.slug, entry.id)
    assert ws.list_trash(project.slug) == []
    with pytest.raises(FileNotFoundError):
        ws.restore_run(project.slug, "nope")
    with pytest.raises(KeyError):
        ws.trash_shot(project.slug, "gone")
