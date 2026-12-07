"""LLM code generation as a background job."""

import asyncio
import json

from kwarai_video.codejobs import CodeJob, CodeJobRunner
from kwarai_video.models import Engine, Project, RenderSettings, Shot
from kwarai_video.store import Workspace

from .fakes import GOOD_JS, Stream, fenced, make_codegen


def shot_in(ws: Workspace, project: Project, code: str = "") -> Shot:
    shot = Shot(engine=Engine.THREEJS, prompt="a spinning cube")
    project.shots.append(shot)
    ws.save(project)
    if code:
        ws.write_scene(project.slug, shot, code)
    return shot


async def collect(runner: CodeJobRunner, job: CodeJob) -> list[bytes]:
    return [event async for event in runner.events(job)]


async def test_job_streams_the_reply_and_writes_the_scene(ws, project):
    text = fenced(GOOD_JS, note="A cube spins.")
    gen, llm = make_codegen(Stream(text[:40], text[40:]))
    runner = CodeJobRunner(ws, gen)
    shot = shot_in(ws, project)
    job = await runner.start(project, shot, RenderSettings())
    assert runner.active(project.slug, shot.id) is job and job.state == "running"
    events = await collect(runner, job)
    assert events[0].startswith(b"event: state") and b'"state": "running"' in events[0]
    deltas = [json.loads(event.split(b"\n", 1)[1].removeprefix(b"data: ")) for event in events
              if event.startswith(b"event: delta")]
    assert "".join(d["text"] for d in deltas) == text and deltas  # streamed in one or more pieces
    assert events[-1].startswith(b"event: done") and b'"explanation": "A cube spins."' in events[-1]
    assert job.state == "succeeded" and job.explanation == "A cube spins."
    assert ws.read_scene(project.slug, shot).strip() == GOOD_JS.strip()
    assert job.version == ws.scene_version(project.slug, shot)
    assert job.usage == {"input_tokens": 100, "output_tokens": 50}
    assert runner.active(project.slug, shot.id) is None and runner.latest(project.slug, shot.id) is job
    assert "Additional instructions" not in llm.calls[0][1][0]["content"]


async def test_job_revises_existing_code_or_takes_instructions(ws, project):
    gen, llm = make_codegen(fenced(GOOD_JS.replace("rotation.y", "rotation.z")), fenced(GOOD_JS))
    runner = CodeJobRunner(ws, gen)
    shot = shot_in(ws, project, GOOD_JS)
    job = await runner.start(project, shot, RenderSettings(), "spin around z")
    await collect(runner, job)
    assert job.state == "succeeded" and "rotation.z" in ws.read_scene(project.slug, shot)
    assert "Revise the code as follows" in llm.calls[0][1][0]["content"]
    other = shot_in(ws, project)
    job = await runner.start(project, shot=other, settings=RenderSettings(), feedback="make it pink")  # no code yet
    await collect(runner, job)
    assert "Additional instructions for this version:\nmake it pink" in llm.calls[1][1][0]["content"]


async def test_job_failure_is_reported(ws, project):
    gen, _ = make_codegen(fenced("const x = 1;"))  # no `export default`
    runner = CodeJobRunner(ws, gen)
    shot = shot_in(ws, project)
    job = await runner.start(project, shot, RenderSettings())
    events = await collect(runner, job)
    assert job.state == "failed" and job.error is not None and "export default" in job.error
    assert events[-1].startswith(b"event: error") and b"export default" in events[-1]
    assert ws.read_scene(project.slug, shot) == ""


async def test_job_can_be_cancelled(ws, project):
    gen, _ = make_codegen(Stream(*(["x"] * 200), pause=0.02))  # a reply that takes a while
    runner = CodeJobRunner(ws, gen)
    shot = shot_in(ws, project)
    job = await runner.start(project, shot, RenderSettings())
    await asyncio.sleep(0.1)
    assert await runner.cancel(job.id) is True
    assert job.task is not None
    await asyncio.gather(job.task, return_exceptions=True)
    assert job.state == "cancelled" and ws.read_scene(project.slug, shot) == ""
    assert await runner.cancel(job.id) is False
