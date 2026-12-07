"""Flash messages: toasts shown once.

A full-page redirect carries them in a short-lived cookie that the next rendered page consumes; partial (htmx)
responses announce them with an `HX-Trigger` header instead. Either way the browser shows a toast, so messages
no longer sit in the URL, where they survived a reload and ended up in bookmarks.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import quote, unquote

from fastapi import Request, Response
from fastapi.responses import RedirectResponse

COOKIE = "kw_flash"
MAX_AGE = 60  # seconds: just enough for the redirect to be followed


@dataclass
class Toast:
    text: str
    level: str = "ok"  # ok | bad | warn
    action: dict | None = None  # e.g. {"label": "Undo", "url": "/trash/<id>/restore"}

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


def read(request: Request) -> list[Toast]:
    raw = request.cookies.get(COOKIE)
    if not raw:
        return []
    try:
        return [Toast(**item) for item in json.loads(unquote(raw))]
    except (ValueError, TypeError):
        return []


def attach[T: Response](response: T, toasts: list[Toast]) -> T:
    """Remember `toasts` for the next page the browser loads."""
    if toasts:
        response.set_cookie(COOKIE, quote(json.dumps([t.as_dict() for t in toasts])), max_age=MAX_AGE, path="/",
                            httponly=True, samesite="lax")
    else:
        response.delete_cookie(COOKIE, path="/")
    return response


def header(*toasts: Toast, **events: Any) -> dict[str, str]:
    """The header that makes htmx fire events on the element that made the request: `kw-toast` for the toasts,
    plus any other `name=<json-able payload>` event. Payloads are wrapped in an object, as htmx delivers only
    object details unchanged."""
    trigger: dict[str, Any] = dict(events)
    if toasts:
        trigger["kw-toast"] = {"toasts": [t.as_dict() for t in toasts]}
    return {"HX-Trigger": json.dumps(trigger)} if trigger else {}


def back(url: str, msg: str | None = None, err: str | None = None, warn: str | None = None,
         action: dict | None = None) -> RedirectResponse:
    """Redirect back to a page after a POST, with flash toasts (the first one may carry an action such as Undo)."""
    url, hash_, fragment = url.partition("#")  # the query string must come before the #fragment
    toasts = [Toast(text, level) for level, text in (("ok", msg), ("bad", err), ("warn", warn)) if text]
    if action is not None and toasts:
        toasts[0].action = action
    return attach(RedirectResponse(url + hash_ + fragment, status_code=303), toasts)
