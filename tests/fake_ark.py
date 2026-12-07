"""A tiny in-memory stand-in for the ModelArk task API, used through respx."""

import itertools

import httpx
import respx

BASE = "https://ark.test/api/v3"
VIDEO_URL = "https://files.test/out.mp4"
FRAME_URL = "https://files.test/last.jpg"


class FakeArk:
    def __init__(self, router: respx.MockRouter, script=("queued", "running", "succeeded"), error=None,
                 video_bytes=b"MP4DATA"):
        self.created: list[dict] = []
        self.script = script
        self.error = error
        self._ids = itertools.count(1)
        self._polls: dict[str, int] = {}
        router.post(f"{BASE}/contents/generations/tasks").mock(side_effect=self._create)
        router.get(url__regex=rf"{BASE}/contents/generations/tasks/.+").mock(side_effect=self._get)
        router.delete(url__regex=rf"{BASE}/contents/generations/tasks/.+").mock(
            return_value=httpx.Response(200, json={}))
        router.get(VIDEO_URL).mock(return_value=httpx.Response(200, content=video_bytes))
        router.get(FRAME_URL).mock(return_value=httpx.Response(200, content=b"JPEG"))

    def _create(self, request: httpx.Request):
        import json

        self.created.append(json.loads(request.content))
        task_id = f"cgt-{next(self._ids)}"
        self._polls[task_id] = 0
        return httpx.Response(200, json={"id": task_id})

    def _get(self, request: httpx.Request):
        task_id = request.url.path.rsplit("/", 1)[-1]
        n = self._polls.get(task_id, 0)
        self._polls[task_id] = n + 1
        status = self.script[min(n, len(self.script) - 1)]
        body = {"id": task_id, "status": status, "seed": 1234}
        if status == "succeeded":
            body["content"] = {"video_url": VIDEO_URL, "last_frame_url": FRAME_URL}
            body["usage"] = {"completion_tokens": 120}
        if status == "failed":
            body["error"] = self.error or {"code": "InputImageSensitiveContentDetected", "message": "face detected"}
        return httpx.Response(200, json=body)
