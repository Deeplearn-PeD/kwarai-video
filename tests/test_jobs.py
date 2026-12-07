import asyncio
import json
from typing import Any

import httpx
import pytest
import respx

from kwarai_video.jobs import AlreadyActive, JobManager, ValidationFailed
from kwarai_video.models import Engine, Project, RenderSettings, Run, RunStatus, Shot, ShotMode
from kwarai_video.seedance import SeedanceClient
from kwarai_video.store import Workspace

from .fake_ark import BASE, FRAME_URL, VIDEO_URL, FakeArk


@pytest.fixture
def client():
    return SeedanceClient("key", BASE)


def manager(ws: Workspace, client: SeedanceClient, **kw: Any) -> JobManager:
    return JobManager(ws, client, poll_interval=0.01, wait_interval=0.01, **kw)


async def wait_terminal(ws: Workspace, slug: str, shot_id: str, timeout: float = 5) -> list[Run]:
    for _ in range(int(timeout / 0.02)):
        runs = ws.list_runs(slug, shot_id)
        if runs and all(r.status.terminal for r in runs):
            return runs
        await asyncio.sleep(0.02)
    raise AssertionError(f"runs did not finish: {ws.list_runs(slug, shot_id)}")


def add_shots(ws: Workspace, project: Project, *shots: Shot) -> tuple[Shot, ...]:
    project.shots.extend(shots)
    ws.save(project)
    return shots


@respx.mock
async def test_successful_run_downloads_and_selects(ws, project, client):
    ark = FakeArk(respx.mock)
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    jm = manager(ws, client)
    run = jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.id == run.id and done.status == RunStatus.SUCCEEDED and done.seed == 1234
    run_dir = ws.run_dir(project.slug, shot.id, run.id)
    assert (run_dir / "video.mp4").read_bytes() == b"MP4DATA"
    assert (run_dir / "last_frame.jpg").exists()
    assert ws.load(project.slug).shot(shot.id).selected_run == run.id
    assert ark.created[0]["content"] == [{"type": "text", "text": "a fox"}]
    assert done.request is not None and done.request["model"] == "dreamina-seedance-2-0-260128"
    assert done.usage == {"completion_tokens": 120} and done.video_url == VIDEO_URL


@respx.mock
async def test_second_submit_while_a_run_is_active_is_refused(ws, project, client):
    """A double click or a second tab must not pay for the same shot twice."""
    ark = FakeArk(respx.mock, script=("running", "succeeded"))
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    jm = manager(ws, client)
    run = jm.submit(project.slug, shot.id)
    with pytest.raises(AlreadyActive):
        jm.submit(project.slug, shot.id)
    for _ in range(200):  # one ModelArk task for the one run
        if ark.created:
            break
        await asyncio.sleep(0.02)
    assert len(ws.list_runs(project.slug, shot.id)) == 1 and len(ark.created) == 1
    await jm.cancel(project.slug, shot.id, run.id)
    assert ws.load_run(project.slug, shot.id, run.id).status == RunStatus.CANCELLED
    jm.submit(project.slug, shot.id)  # cancelled: free to go again
    await wait_terminal(ws, project.slug, shot.id)


@respx.mock
async def test_download_is_retried(ws, project, client):
    ark = FakeArk(respx.mock)
    calls = {"n": 0}

    def video(request):
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] == 1 else httpx.Response(200, content=b"MP4DATA")

    respx.mock.get(VIDEO_URL).mock(side_effect=video)
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    jm = manager(ws, client, download_retries=1, retry_delay=0.01)
    run = jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED, done.error
    assert calls["n"] == 2 and len(ark.created) == 1
    assert done.video_url == VIDEO_URL and done.last_frame_url == FRAME_URL
    assert (ws.run_dir(project.slug, shot.id, run.id) / "video.mp4").read_bytes() == b"MP4DATA"


@respx.mock
async def test_failed_download_stays_recoverable(ws, project, client):
    ark = FakeArk(respx.mock)
    respx.mock.get(VIDEO_URL).mock(return_value=httpx.Response(503))
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    jm = manager(ws, client, download_retries=1, retry_delay=0.01)
    run = jm.submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.FAILED and "Retry download" in (done.error or "")
    assert done.video_url == VIDEO_URL and len(ark.created) == 1  # paid for, and not lost

    respx.mock.get(VIDEO_URL).mock(return_value=httpx.Response(200, content=b"MP4DATA"))
    jm.retry_download(project.slug, shot.id, run.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.SUCCEEDED and done.error is None and len(ark.created) == 1
    with pytest.raises(ValueError, match="no generated video"):
        jm.retry_download(project.slug, shot.id, run.id)


@respx.mock
async def test_failed_run_records_error(ws, project, client):
    FakeArk(respx.mock, script=("queued", "failed"))
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    manager(ws, client).submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.FAILED and "face detected" in (done.error or "")


@respx.mock
async def test_expired_run(ws, project, client):
    FakeArk(respx.mock, script=("expired",))
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    manager(ws, client).submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.EXPIRED


async def test_invalid_shot_is_not_submitted(ws, project, client):
    (shot,) = add_shots(ws, project, Shot(prompt=""))
    with pytest.raises(ValidationFailed):
        manager(ws, client).submit(project.slug, shot.id)
    assert ws.list_runs(project.slug, shot.id) == []


@respx.mock
async def test_resume_after_restart(ws, project, client):
    FakeArk(respx.mock, script=("running", "succeeded"))
    from kwarai_video.models import OutputParams, Run

    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    orphan = Run(shot_id=shot.id, status=RunStatus.RUNNING, task_id="cgt-99", params=OutputParams())
    unsent = Run(shot_id=shot.id, status=RunStatus.SUBMITTING, params=OutputParams())
    ws.save_run(project.slug, orphan)
    ws.save_run(project.slug, unsent)
    jm = manager(ws, client)
    await jm.start()
    runs = {r.id: r for r in await wait_terminal(ws, project.slug, shot.id)}
    assert runs[orphan.id].status == RunStatus.SUCCEEDED
    assert runs[unsent.id].status == RunStatus.FAILED


async def test_restart_message_names_what_was_interrupted(ws, project, client):
    (shot,) = add_shots(ws, project, Shot(engine=Engine.BLENDER, prompt="cube"))
    expected = {}
    for status in (RunStatus.RENDERING, RunStatus.GENERATING):
        run = Run(shot_id=shot.id, engine=Engine.BLENDER, status=status, render=RenderSettings())
        ws.save_run(project.slug, run)
        expected[run.id] = f"interrupted by a restart while {status.value}; render the shot again"
    unsent = Run(shot_id=shot.id, status=RunStatus.SUBMITTING)
    ws.save_run(project.slug, unsent)
    await manager(ws, client).start()
    runs = {r.id: r for r in ws.list_runs(project.slug, shot.id)}
    assert {rid: r.error for rid, r in runs.items()} == {
        **expected, unsent.id: "interrupted before submission; please re-run"}
    assert all(r.status == RunStatus.FAILED for r in runs.values())


@respx.mock
async def test_status_changes_are_published_for_the_ui(ws, project, client):
    FakeArk(respx.mock)
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    jm = manager(ws, client)
    queue = jm.subscribe()
    jm.submit(project.slug, shot.id)
    await wait_terminal(ws, project.slug, shot.id)
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    jm.unsubscribe(queue)
    assert next(e.status for e in events) == "submitting" and events[-1].status == "succeeded"
    assert {e.slug for e in events} == {project.slug} and {e.shot_id for e in events} == {shot.id}
    assert json.loads(events[-1].json()) == {"slug": project.slug, "shot_id": shot.id, "run_id": events[-1].run_id,
                                             "status": "succeeded", "engine": "seedance"}
    assert jm.active_runs() == []


@respx.mock
async def test_chained_shot_waits_for_previous_last_frame(ws, project, client):
    ark = FakeArk(respx.mock)
    first, second = add_shots(ws, project, Shot(prompt="start"),
                              Shot(prompt="continue", mode=ShotMode.FIRST_FRAME, continue_from_previous=True))
    jm = manager(ws, client)
    started, skipped = jm.submit_pending(project.slug)
    assert len(started) == 2 and not skipped
    await wait_terminal(ws, project.slug, first.id)
    (done,) = await wait_terminal(ws, project.slug, second.id)
    assert done.status == RunStatus.SUCCEEDED
    second_body = next(b for b in ark.created if b["content"][0]["text"] == "continue")
    frame = second_body["content"][1]
    assert frame["role"] == "first_frame" and frame["image_url"]["url"].startswith("data:image/jpeg;base64,")


@respx.mock
async def test_chained_shot_fails_without_previous_take(ws, project, client):
    FakeArk(respx.mock)
    _, second = add_shots(ws, project, Shot(prompt="start"),
                          Shot(prompt="continue", mode=ShotMode.FIRST_FRAME, continue_from_previous=True))
    manager(ws, client).submit(project.slug, second.id)
    (done,) = await wait_terminal(ws, project.slug, second.id)
    assert done.status == RunStatus.FAILED and "no successful take" in (done.error or "")
