import asyncio

import pytest
import respx

from kwarai_video.jobs import JobManager, ValidationFailed
from kwarai_video.models import RunStatus, Shot, ShotMode
from kwarai_video.seedance import SeedanceClient

from .fake_ark import BASE, FakeArk


@pytest.fixture
def client():
    return SeedanceClient("key", BASE)


def manager(ws, client):
    return JobManager(ws, client, poll_interval=0.01, wait_interval=0.01)


async def wait_terminal(ws, slug, shot_id, timeout=5):
    for _ in range(int(timeout / 0.02)):
        runs = ws.list_runs(slug, shot_id)
        if runs and all(r.status.terminal for r in runs):
            return runs
        await asyncio.sleep(0.02)
    raise AssertionError(f"runs did not finish: {ws.list_runs(slug, shot_id)}")


def add_shots(ws, project, *shots):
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
    assert done.request["model"] == "dreamina-seedance-2-0-260128"


@respx.mock
async def test_failed_run_records_error(ws, project, client):
    FakeArk(respx.mock, script=("queued", "failed"))
    (shot,) = add_shots(ws, project, Shot(prompt="a fox"))
    manager(ws, client).submit(project.slug, shot.id)
    (done,) = await wait_terminal(ws, project.slug, shot.id)
    assert done.status == RunStatus.FAILED and "face detected" in done.error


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
    assert done.status == RunStatus.FAILED and "no successful take" in done.error
