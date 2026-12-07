import json

import anthropic
import httpx2
import pytest

from kwarai_video.codegen import (
    AnthropicCompatibleLLM,
    CodegenError,
    brief,
    extract_code,
    system_prompt,
)
from kwarai_video.models import Engine, Project, RenderSettings, Shot

from .fakes import GOOD_JS, GOOD_PY, fenced, make_codegen


def test_extract_prefers_engine_language_and_largest_block():
    reply = ("Plan first.\n```bash\nnpm i three\n```\n```javascript\nconst a = 1;\n```\n"
             f"```js\n{GOOD_JS}\n```")
    result = extract_code(reply, Engine.THREEJS)
    assert result.code == GOOD_JS.strip()
    assert result.explanation == "Plan first."


def test_extract_strips_inline_reasoning_and_validates():
    reply = "<think>```python\nnope\n```</think>" + fenced(GOOD_PY, "python")
    assert extract_code(reply, Engine.BLENDER).code == GOOD_PY.strip()
    with pytest.raises(CodegenError, match="export default"):
        extract_code(fenced("const x = 1;"), Engine.THREEJS)
    with pytest.raises(CodegenError, match="bpy"):
        extract_code(fenced("print('hi')", "python"), Engine.BLENDER)


def test_system_prompts_describe_contracts():
    assert "KW" in system_prompt(Engine.BLENDER) and "EMPTY" in system_prompt(Engine.BLENDER)
    js = system_prompt(Engine.THREEJS, threejs_version="0.170.0")
    assert "r170" in js and "update(t, dt, frame)" in js
    with pytest.raises(ValueError):
        system_prompt(Engine.SEEDANCE)


def test_brief_includes_style_script_and_output():
    project = Project(name="Orbit", style="pastel low-poly")
    shot = Shot(title="Moon", engine=Engine.BLENDER, prompt="A moon orbits a planet", script_text="Night falls.")
    text = brief(project, shot, RenderSettings(duration=2, fps=25, resolution="480p"))
    assert "pastel low-poly" in text and "Night falls." in text and "A moon orbits" in text
    assert "854x480 px, 25 fps, 2 s (50 frames)" in text and "eevee" in text


async def test_generator_generate_and_repair_messages():
    gen, llm = make_codegen(fenced(GOOD_JS), fenced(GOOD_JS.replace("rotation.y", "rotation.x")))
    project, shot = Project(name="P"), Shot(engine=Engine.THREEJS, prompt="spinning cube")
    first = await gen.generate(project, shot, RenderSettings())
    fixed = await gen.repair(project, shot, RenderSettings(), first.code, "TypeError: boom")
    assert "rotation.x" in fixed.code
    system, messages = llm.calls[1]
    assert "Three.js" in system
    assert "TypeError: boom" in messages[0]["content"] and "rotation.y" in messages[0]["content"]
    assert first.usage == {"input_tokens": 100, "output_tokens": 50}  # for cost tracking per take


async def test_transient_errors_are_retried_and_the_reply_streams():
    calls = {"n": 0}

    def handler(request: httpx2.Request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error",
                                                                 "message": "Overloaded"}},
                                headers={"retry-after": "0"})
        return httpx2.Response(200, content=_sse("hello"), headers={"content-type": "text/event-stream"})

    llm = _llm_with(handler, api_key="k", base_url="https://api.minimax.io/anthropic", model="MiniMax-M4",
                    retry_delay=0.01)
    chunks, restarts = [], []
    reply = await llm.complete("sys", [{"role": "user", "content": "hi"}], on_text=chunks.append,
                               on_restart=lambda: restarts.append(1))
    assert reply == "hello" and calls["n"] == 2
    assert chunks == ["hello"] and restarts == [1]
    assert llm.last_usage == {"input_tokens": 5, "output_tokens": 9}
    await llm.aclose()


async def test_connection_errors_are_retried_too():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx2.ConnectError("boom", request=request)
        return httpx2.Response(200, content=_sse("ok"), headers={"content-type": "text/event-stream"})

    llm = _llm_with(handler, api_key="k", base_url="", model="claude-opus-5-5", retry_delay=0.01)
    assert await llm.complete("sys", [{"role": "user", "content": "hi"}]) == "ok"
    assert calls["n"] == 2


async def test_gives_up_after_max_retries():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx2.Response(503, json={"type": "error", "error": {"type": "api_error", "message": "down"}})

    llm = _llm_with(handler, api_key="k", base_url="", model="claude-opus-5-5", max_retries=2, retry_delay=0.01)
    with pytest.raises(CodegenError, match="503"):
        await llm.complete("sys", [{"role": "user", "content": "hi"}])
    assert calls["n"] == 3


async def test_client_errors_are_not_retried():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error",
                                                                      "message": "bad key"}})

    llm = _llm_with(handler, api_key="bad", base_url="https://api.minimax.io/anthropic", model="MiniMax-M4",
                    retry_delay=0.01)
    with pytest.raises(CodegenError, match="401"):
        await llm.complete("sys", [{"role": "user", "content": "hi"}])
    assert calls["n"] == 1


def _sse(text: str) -> bytes:
    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "m", "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 5, "output_tokens": 0}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 9}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()


def _llm_with(handler, **kwargs) -> AnthropicCompatibleLLM:
    http = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicCompatibleLLM(http_client=http, **kwargs)


async def test_minimax_request_shape():
    seen = {}

    def handler(request: httpx2.Request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        seen["headers"] = dict(request.headers)
        return httpx2.Response(200, content=_sse("hello"), headers={"content-type": "text/event-stream"})

    llm = _llm_with(handler, api_key="mm-key", base_url="https://api.minimax.io/anthropic", model="MiniMax-M4")
    assert await llm.complete("sys", [{"role": "user", "content": "hi"}]) == "hello"
    assert seen["url"].startswith("https://api.minimax.io/anthropic/v1/messages")
    auth = seen["headers"].get("x-api-key") or seen["headers"].get("authorization", "").removeprefix("Bearer ")
    assert auth == "mm-key"
    body = seen["body"]
    assert body["model"] == "MiniMax-M4" and body["system"] == "sys" and body["stream"] is True
    assert "thinking" not in body and "fallbacks" not in body
    assert body["output_config"] == {"effort": "low"}  # MiniMax default effort
    await llm.aclose()


async def test_claude_request_adds_thinking_and_fallback():
    seen = {}

    def handler(request: httpx2.Request):
        seen["body"] = json.loads(request.content)
        seen["beta"] = request.headers.get("anthropic-beta", "")
        return httpx2.Response(200, content=_sse("ok"), headers={"content-type": "text/event-stream"})

    llm = _llm_with(handler, api_key="k", base_url="", model="claude-opus-5-5", effort="xhigh")
    assert await llm.complete("sys", [{"role": "user", "content": "hi"}]) == "ok"
    assert seen["body"]["thinking"] == {"type": "adaptive"}
    assert seen["body"]["output_config"] == {"effort": "xhigh"}
    assert seen["body"]["fallbacks"] == "default" and "server-side-fallback" in seen["beta"]


async def test_http_errors_become_codegen_errors():
    def handler(request):
        return httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error",
                                                                     "message": "bad key"}})

    llm = _llm_with(handler, api_key="bad", base_url="https://api.minimax.io/anthropic", model="MiniMax-M4")
    llm.max_retries = 0
    with pytest.raises(CodegenError, match="401"):
        await llm.complete("sys", [{"role": "user", "content": "hi"}])


def test_ready_requires_key_for_custom_endpoint():
    assert not AnthropicCompatibleLLM("", "https://api.minimax.io/anthropic", "MiniMax-M4").ready
    assert AnthropicCompatibleLLM("k", "https://api.minimax.io/anthropic", "MiniMax-M4").ready


def _asset_shot(engine=Engine.THREEJS):
    from kwarai_video.models import AssetRole, SceneAsset

    return Shot(engine=engine, prompt="the robot waves", assets=[
        SceneAsset(role=AssetRole.MODEL, file="robot.glb", name="robot", note="hero, faces +Z",
                   info="glTF, 1 mesh(es); size (1, 2, 1), center (0, 1, 0), Y-up"),
        SceneAsset(role=AssetRole.REFERENCE, file="sketch.png", name="sketch", note="the framing I want"),
        SceneAsset(role=AssetRole.SOUNDTRACK, file="beat.wav", name="beat", info="audio, 4.0 s"),
    ])


def test_brief_and_system_prompt_list_assets():
    from kwarai_video.codegen import BLENDER_ASSETS, CodeGenerator

    from .fakes import FakeLLM

    shot = _asset_shot()
    text = brief(Project(name="P"), shot, RenderSettings())
    assert "- model: `robot` (robot.glb; glTF, 1 mesh(es); size (1, 2, 1)" in text and "hero, faces +Z" in text
    assert "you cannot see them" in text and "`sketch`" in text and "Soundtrack" in text and "`beat`" in text
    assert "attached as images" in brief(Project(name="P"), shot, RenderSettings(), vision=True)

    gen = CodeGenerator(FakeLLM())
    assert "GLTFLoader" in gen.system(Engine.THREEJS, shot) and "mixer.setTime(t)" in gen.system(Engine.THREEJS, shot)
    assert BLENDER_ASSETS in gen.system(Engine.BLENDER, _asset_shot(Engine.BLENDER))
    assert "GLTFLoader" not in gen.system(Engine.THREEJS, Shot(engine=Engine.THREEJS))


def test_background_video_prompt_for_blender_only():
    from kwarai_video.codegen import BLENDER_BACKGROUND, CodeGenerator
    from kwarai_video.models import AssetRole, SceneAsset

    from .fakes import FakeLLM

    plate = SceneAsset(role=AssetRole.BACKGROUND, file="street.mp4", name="street",
                       info="video 1920x1080 px, 24 fps, 6.0 s", note="static camera at eye level, sun from the left")
    shot = Shot(engine=Engine.BLENDER, prompt="a robot walks past", assets=[plate])
    text = brief(Project(name="P"), shot, RenderSettings())
    assert "Background video" in text and "`street` (street.mp4; video 1920x1080 px" in text
    assert "sun from the left" in text
    gen = CodeGenerator(FakeLLM())
    assert BLENDER_BACKGROUND in gen.system(Engine.BLENDER, shot) and "is_shadow_catcher" in BLENDER_BACKGROUND
    assert BLENDER_BACKGROUND not in gen.system(Engine.BLENDER, Shot(engine=Engine.BLENDER))
    threejs = Shot(engine=Engine.THREEJS, prompt="x", assets=[plate])
    assert "Background video" not in brief(Project(name="P"), threejs, RenderSettings())


async def test_reference_images_sent_only_with_vision(tmp_path):
    from PIL import Image

    from kwarai_video.codegen import CodeGenerator

    from .fakes import FakeLLM

    Image.new("RGB", (3000, 1500), (255, 0, 0)).save(tmp_path / "sketch.png")
    shot = _asset_shot()
    llm = FakeLLM(fenced(GOOD_JS), fenced(GOOD_JS))
    await CodeGenerator(llm, vision=True).generate(Project(name="P"), shot, RenderSettings(), tmp_path)
    content = llm.calls[0][1][0]["content"]
    assert content[0] == {"type": "text", "text": "Reference image `sketch`:"}
    assert content[1]["type"] == "image" and content[1]["source"]["media_type"] == "image/jpeg"
    assert content[-1]["type"] == "text" and "the robot waves" in content[-1]["text"]

    await CodeGenerator(llm, vision=False).generate(Project(name="P"), shot, RenderSettings(), tmp_path)
    assert isinstance(llm.calls[1][1][0]["content"], str)


def test_vision_setting():
    from kwarai_video.config import Settings

    assert Settings(_env_file=None).vision  # MiniMax-M4 default accepts images
    assert Settings(_env_file=None, llm_model="claude-opus-5-5").vision
    assert not Settings(_env_file=None, llm_model="MiniMax-M3").vision
    assert Settings(_env_file=None, llm_model="other-model", llm_vision="true").vision
    assert not Settings(_env_file=None, llm_vision="false").vision


async def test_reply_with_only_thinking_raises_reasoning_exhausted():
    from kwarai_video.codegen import ReasoningExhausted

    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": "m", "type": "message", "role": "assistant", "model": "m", "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 5, "output_tokens": 0}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "thinking", "thinking": "", "signature": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "thinking_delta", "thinking": "hmm, the bloom threshold..."}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "max_tokens", "stop_sequence": None},
                           "usage": {"output_tokens": 32000}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()
    llm = _llm_with(lambda r: httpx2.Response(200, content=body, headers={"content-type": "text/event-stream"}),
                    api_key="k", base_url="https://api.minimax.io/anthropic", model="MiniMax-M4")
    with pytest.raises(ReasoningExhausted, match="32000 tokens"):
        await llm.complete("sys", [{"role": "user", "content": "hi"}])


async def test_generator_retries_once_at_low_effort_after_reasoning_runs_out():
    from kwarai_video.codegen import ReasoningExhausted

    gen, llm = make_codegen(ReasoningExhausted("ran out"), fenced(GOOD_JS))
    result = await gen.generate(Project(name="P"), Shot(engine=Engine.THREEJS, prompt="cube"), RenderSettings())
    assert result.code == GOOD_JS.strip()
    assert llm.efforts == [None, "low"]
    assert "spent its entire output budget on planning" in llm.calls[1][1][0]["content"]
    assert "short plan of at most 6 bullet points" in llm.calls[0][0]

    gen, _ = make_codegen(ReasoningExhausted("ran out"), ReasoningExhausted("ran out again"))
    with pytest.raises(ReasoningExhausted):
        await gen.generate(Project(name="P"), Shot(engine=Engine.THREEJS, prompt="cube"), RenderSettings())
