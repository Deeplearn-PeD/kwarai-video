"""Render LLM-written Three.js modules frame by frame in headless Chromium (via Playwright).

Rendering is offline and deterministic: the harness calls the module's `update(t)` for each frame time and reads
the canvas back, so a heavy scene renders slowly instead of dropping frames.
"""

from __future__ import annotations

import base64
import json
import shutil
from collections.abc import AsyncGenerator
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from ..models import Engine, RenderSettings
from . import LOG_FILE, RenderError

HARNESS = Path(__file__).with_name("threejs_harness.html")
ORIGIN = "http://kwarai.render"
CHROMIUM_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]


def import_map(version: str, cdn: str) -> dict:
    base = f"{cdn.rstrip('/')}/three@{version}"
    return {"imports": {"three": f"{base}/build/three.module.js", "three/addons/": f"{base}/examples/jsm/"}}


def harness_html(settings: RenderSettings, scene_url: str, mode: str, version: str, cdn: str,
                 assets: dict[str, str] | None = None) -> str:
    """The harness page. `assets` maps asset names to the URLs the scene code loads them from."""
    width, height = settings.size
    cfg = {"mode": mode, "width": width, "height": height, "fps": settings.fps, "duration": settings.duration,
           "frames": settings.frame_count, "seed": settings.seed, "sceneUrl": scene_url, "assets": assets or {}}
    # json.dumps output is safe inside <script> once '</' is escaped
    dump = lambda v: json.dumps(v).replace("</", "<\\/")  # noqa: E731
    html = HARNESS.read_text(encoding="utf-8")
    return html.replace("__IMPORT_MAP__", dump(import_map(version, cdn))).replace("__CONFIG__", dump(cfg))


def playwright_status() -> tuple[bool, str]:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return False, "playwright is not installed (uv sync --extra threejs)"
    cache = Path.home() / ".cache" / "ms-playwright"
    if not any(cache.glob("chromium*")):
        return False, "Chromium for Playwright is missing (uv run playwright install chromium)"
    return True, "Playwright Chromium"


def _asset_file(url: str, assets: dict[str, Path]) -> Path | None:
    """Map ORIGIN/assets/<name>/<file> to the asset, or to a sibling file next to it (for .gltf dependencies)."""
    parts = urlsplit(url).path.split("/")
    if len(parts) < 4 or parts[1] != "assets" or parts[2] not in assets:
        return None
    base = assets[parts[2]]
    target = (base.parent / unquote("/".join(parts[3:]))).resolve()
    if base.parent.resolve() not in target.parents or not target.is_file():
        return None
    return target


class ThreeJSRenderer:
    engine = Engine.THREEJS

    def __init__(self, version: str = "0.170.0", cdn: str = "https://cdn.jsdelivr.net/npm",
                 timeout: float = 3600.0, load_timeout: float = 60.0):
        self.version, self.cdn = version, cdn
        self.timeout, self.load_timeout = timeout, load_timeout

    def status(self) -> tuple[bool, str]:
        return playwright_status()

    def import_map(self) -> dict:
        return import_map(self.version, self.cdn)

    def html(self, settings: RenderSettings, scene_url: str, mode: str = "render",
             assets: dict[str, str] | None = None) -> str:
        return harness_html(settings, scene_url, mode, self.version, self.cdn, assets)

    async def render_frames(self, code: str, settings: RenderSettings, run_dir: Path,
                            assets: dict[str, Path] | None = None) -> AsyncGenerator[bytes, None]:
        """Yield each frame as PNG bytes, rendered offline by headless Chromium (via Playwright)."""
        try:
            from playwright.async_api import Error as PlaywrightError
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RenderError("playwright is not installed (uv sync --extra threejs)") from exc
        frames = run_dir / "frames"
        shutil.rmtree(frames, ignore_errors=True)
        (run_dir / "scene.js").write_text(code, encoding="utf-8")
        assets = assets or {}
        # Each asset is served under its own folder, so a .gltf's relative buffer/texture URIs resolve to
        # sibling files of the asset (looked up in the same directory).
        asset_urls = {name: f"{ORIGIN}/assets/{name}/{quote(path.name)}" for name, path in assets.items()}
        page_html = self.html(settings, f"{ORIGIN}/scene.js", assets=asset_urls)
        log_lines: list[str] = []
        log_path = run_dir / LOG_FILE

        def write_log():
            if not log_lines:
                return
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write("\n".join(log_lines) + "\n")
            log_lines.clear()

        async def serve(route):
            url = route.request.url
            if url == f"{ORIGIN}/index.html":
                await route.fulfill(body=page_html, content_type="text/html")
            elif url == f"{ORIGIN}/scene.js":
                await route.fulfill(body=code, content_type="text/javascript")
            elif (path := _asset_file(url, assets)) is not None:
                await route.fulfill(path=str(path))
            else:
                await route.fulfill(status=404, body="not found")

        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(args=CHROMIUM_ARGS)
                try:
                    width, height = settings.size
                    page = await browser.new_page(viewport={"width": width, "height": height})
                    page.on("console", lambda m: log_lines.append(f"[console.{m.type}] {m.text}"))
                    page.on("pageerror", lambda e: log_lines.append(f"[pageerror] {e}"))
                    page.on("requestfailed", lambda r: log_lines.append(f"[requestfailed] {r.url} {r.failure}"))
                    await page.route(f"{ORIGIN}/**", serve)
                    await page.goto(f"{ORIGIN}/index.html")
                    try:
                        await page.wait_for_function("window.kwReady === true || !!window.kwError",
                                                     timeout=self.load_timeout * 1000)
                    except PlaywrightError as exc:
                        raise RenderError("the scene did not finish loading",
                                          "\n".join(log_lines + [str(exc)])) from exc
                    error = await page.evaluate("window.kwError || null")
                    if error:
                        raise RenderError("the scene module failed to load", "\n".join(log_lines + [error]))
                    total = settings.frame_count
                    log_lines.append(f"rendering {total} frames at {settings.size[0]}x{settings.size[1]}")
                    for i in range(total):
                        try:
                            data_url = await page.evaluate("(i) => window.kwFrame(i)", i)
                        except PlaywrightError as exc:
                            log_lines.append(str(exc))
                            raise RenderError(f"frame {i} failed", "\n".join(log_lines)) from exc
                        log_lines.append(f"KWARAI: frame {i + 1}/{total}")
                        write_log()  # the UI reads the progress while the render runs
                        yield base64.b64decode(data_url.split(",", 1)[1])
                    log_lines.append("done")
                finally:
                    await browser.close()
        except PlaywrightError as exc:
            raise RenderError(f"headless Chromium failed: {exc}", "\n".join(log_lines + [str(exc)])) from exc
        finally:
            write_log()
