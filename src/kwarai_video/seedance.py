"""Async client for Seedance 2.0 video generation on BytePlus ModelArk."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx

TASKS_PATH = "/contents/generations/tasks"
RETRY_STATUS = {429, 500, 502, 503, 504}


class SeedanceError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class SeedanceClient:
    def __init__(self, api_key: str, base_url: str, timeout: float = 60.0, max_retries: int = 4,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.api_key = api_key
        self.max_retries = max_retries
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=timeout,
            transport=transport,
        )
        self._download = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=30.0), follow_redirects=True,
                                           transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()
        await self._download.aclose()

    async def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        if not self.api_key:
            raise SeedanceError("ARK_API_KEY is not set")
        delay = 2.0
        for attempt in range(self.max_retries + 1):
            try:
                resp = await self._client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if attempt == self.max_retries:
                    raise SeedanceError(f"network error: {exc}") from exc
            else:
                if resp.status_code < 400:
                    return resp.json()
                if resp.status_code not in RETRY_STATUS or attempt == self.max_retries:
                    raise _error_from(resp)
                retry_after = resp.headers.get("retry-after")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, float(retry_after))
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
        raise SeedanceError("unreachable")  # pragma: no cover

    async def create_task(self, body: dict[str, Any]) -> str:
        data = await self._request("POST", TASKS_PATH, json=body)
        task_id = data.get("id")
        if not task_id:
            raise SeedanceError(f"unexpected create response: {data}")
        return task_id

    async def get_task(self, task_id: str) -> dict[str, Any]:
        return await self._request("GET", f"{TASKS_PATH}/{task_id}")

    async def cancel_task(self, task_id: str) -> None:
        await self._request("DELETE", f"{TASKS_PATH}/{task_id}")

    async def download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        async with self._download.stream("GET", url) as resp:
            if resp.status_code >= 400:
                raise SeedanceError(f"download failed with HTTP {resp.status_code}", resp.status_code)
            with open(tmp, "wb") as fh:
                async for chunk in resp.aiter_bytes(1 << 16):
                    fh.write(chunk)
        tmp.replace(dest)


def _error_from(resp: httpx.Response) -> SeedanceError:
    code = message = None
    try:
        err = resp.json().get("error") or {}
        code, message = err.get("code"), err.get("message")
    except ValueError:
        pass
    text = message or resp.text[:500] or resp.reason_phrase
    return SeedanceError(f"HTTP {resp.status_code}{f' [{code}]' if code else ''}: {text}", resp.status_code, code)
