"""Workflows (core/workflows.py): saved step lists, their runs, notifications."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from core import workflows as wf

router = APIRouter()


class Workflow(BaseModel):
    name: str
    enabled: bool = True
    schedule: Optional[dict] = None          # {"time": "01:00", "days": [0..6]}; None = by hand only
    steps: list[dict] = []


class RunReq(BaseModel):
    dry_run: bool = False
    retry_seen: bool = False                 # look at album folders a run already handled too


@router.get("")
def list_workflows():
    import datetime
    now = datetime.datetime.now().astimezone()
    # Schedules run on the server's clock: say what it is.
    return {"workflows": wf.list_all(), "running": wf.running(), "defaults": wf.DEFAULT_STEPS,
            "actions": wf.catalog(),
            "server_time": now.strftime("%H:%M"), "server_tz": now.tzname()}


@router.post("")
def create_workflow(req: Workflow):
    try:
        return wf.save(None, req.name, req.enabled, req.schedule, req.steps)
    except wf.WorkflowError as exc:
        raise HTTPException(400, str(exc))


@router.put("/{wid}")
def update_workflow(wid: int, req: Workflow):
    try:
        return wf.save(wid, req.name, req.enabled, req.schedule, req.steps)
    except wf.WorkflowError as exc:
        raise HTTPException(400, str(exc))


class Enabled(BaseModel):
    enabled: bool


@router.put("/{wid}/enabled")
def set_enabled(wid: int, req: Enabled):
    """Scheduled runs on or off, nothing else changed (the list's toggle)."""
    try:
        return wf.set_enabled(wid, req.enabled)
    except wf.WorkflowError as exc:
        raise HTTPException(404, str(exc))


@router.delete("/{wid}")
def delete_workflow(wid: int):
    if not wf.delete(wid):
        raise HTTPException(404, "No such workflow")
    return {"deleted": wid}


@router.post("/{wid}/forget")
def forget_seen(wid: int):
    """The next run looks at every album folder again, handled before or not."""
    return {"forgotten": wf.forget_seen(wid)}


@router.post("/{wid}/run")
async def run_workflow(wid: int, req: RunReq):
    w = wf.get(wid)
    if not w:
        raise HTTPException(404, "No such workflow")
    try:
        return {"run_id": wf.start(w, "manual", req.dry_run, req.retry_seen)}
    except wf.WorkflowError as exc:
        raise HTTPException(409, str(exc))


@router.get("/runs")
def list_runs(workflow_id: Optional[int] = None, limit: int = Query(20, le=100)):
    return wf.runs(workflow_id, limit)


@router.get("/runs/{run_id}")
def get_run(run_id: str):
    r = wf.get_run(run_id)
    if not r:
        raise HTTPException(404, "No such run")
    return r


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    if not wf.cancel(run_id):
        raise HTTPException(409, "That run isn't running")
    return {"cancelling": True}


class NotifyTest(BaseModel):
    urls: Optional[str] = None               # typed but not saved yet; else the saved ones


@router.post("/notify/test")
def test_notify(req: NotifyTest = NotifyTest()):
    """Send a test message to the default targets (or the URLs given)."""
    from api.config import _load
    return _test(req.urls if req.urls else _load().notify_urls)


@router.post("/{wid}/notify/test")
def test_workflow_notify(wid: int, req: NotifyTest = NotifyTest()):
    """Send a test message where this workflow's reports go (or to the URLs given)."""
    w = wf.get(wid)
    if not w:
        raise HTTPException(404, "No such workflow")
    return _test(req.urls if req.urls else wf.targets(w))


def _test(urls: str):
    n, err = wf.send(urls, "tggr: test notification", "Workflow reports will arrive like this.")
    if err:
        raise HTTPException(400, err)
    return {"sent": n}
