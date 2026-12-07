"""The status bar: what is configured, and which runs are in progress."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ..deps import WS
from ..templating import render

router = APIRouter()


@router.get("/status", response_class=HTMLResponse)
def status(request: Request, ws: WS):
    """Polled by every page, so tools installed while the app runs show up without a restart."""
    jobs = []
    for slug, run in request.app.state.jobs.active_runs():
        title = run.shot_id
        try:
            title = ws.load(slug).shot(run.shot_id).title
        except (FileNotFoundError, KeyError):
            pass  # the shot (or project) was deleted while its run was in flight
        jobs.append({"slug": slug, "shot_id": run.shot_id, "title": title, "status": run.status.value})
    return render(request, "_status.html", job_list=jobs)
