"""kwarai-video: a local studio for Seedance 2.0 video and LLM-written Blender / Three.js animations."""

from __future__ import annotations

import argparse


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(prog="kwarai-video", description="Run the kwarai-video web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="auto-reload on code changes (development)")
    args = parser.parse_args()
    print(f"kwarai-video running at http://{args.host}:{args.port}")
    uvicorn.run("kwarai_video.web.app:create_app", factory=True, host=args.host, port=args.port, reload=args.reload)
