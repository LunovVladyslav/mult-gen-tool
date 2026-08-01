"""FastAPI surface (SPEC §2, Stage 2). Thin — all logic lives in JobManager.

Endpoints: POST /jobs, GET /jobs/{id}, POST /jobs/{id}/steps/{n}/rerun,
PUT /jobs/{id}/steps/{n}/selected_take, GET /jobs/{id}/artifacts, POST /jobs/{id}/export,
GET /health, GET /events (SSE). Progress is pushed over SSE, not polled.
"""
from __future__ import annotations

import asyncio
import functools
import json
import queue as _queue

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .config import conda_exe, daw_exchange, load_config, tool_env, workspace_root
from .jobs import JobManager
from .pipelines import PresetError, expand_named, list_presets, load_preset
from .runners.local import LocalRunner
from .schemas import JobRequest, Manifest, StepRequest
from .workspace import Workspace

cfg = load_config()
manager = JobManager(
    workspace=Workspace(workspace_root(cfg)),
    runner=LocalRunner(conda_exe(cfg), tool_env(cfg)),
    cfg=cfg,
)

app = FastAPI(title="Studio Orchestrator", version="0.2.0")


class SelectTakeBody(BaseModel):
    selected_take: int


def _load_or_404(job_id: str) -> Manifest:
    try:
        return manager.ws.load(job_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "vram_budget_mb": cfg["gpu"]["vram_budget_mb"]}


@app.get("/pipelines")
def get_pipelines() -> dict:
    """List the available presets. Not in the SPEC §2 endpoint list — added for Stage 4 so the
    SPA (and the ReaScript) can offer presets without hardcoding their names."""
    out = []
    for name in list_presets():
        try:
            preset = load_preset(name)
        except PresetError as exc:
            out.append({"name": name, "error": str(exc)})
            continue
        out.append({
            "name": name,
            "description": preset.get("description", ""),
            "inputs": preset.get("inputs", {}),
            "vars": preset.get("vars", {}),
        })
    return {"pipelines": out}


@app.post("/jobs", response_model=Manifest)
def create_job(req: JobRequest) -> Manifest:
    # §6.1: `steps` may be omitted when `pipeline` names a preset. Expansion happens here, once,
    # so the manifest records concrete steps — editing the preset later cannot change what a
    # finished job did.
    if req.pipeline and not req.steps:
        try:
            expanded = expand_named(req.pipeline, req.vars)
        except PresetError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        req = req.model_copy(update={"steps": [StepRequest(**s) for s in expanded]})
    if not req.steps:
        raise HTTPException(
            status_code=400,
            detail="a job needs `steps`, or a `pipeline` naming a preset (GET /pipelines)")
    return manager.submit(req)


@app.get("/jobs/{job_id}", response_model=Manifest)
def get_job(job_id: str) -> Manifest:
    return _load_or_404(job_id)


@app.post("/jobs/{job_id}/steps/{n}/rerun")
def rerun_step(job_id: str, n: int) -> dict:
    _load_or_404(job_id)
    try:
        manager.rerun(job_id, n)
    except IndexError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"queued": True, "job_id": job_id, "step": n}


@app.put("/jobs/{job_id}/steps/{n}/selected_take", response_model=Manifest)
def select_take(job_id: str, n: int, body: SelectTakeBody) -> Manifest:
    _load_or_404(job_id)
    try:
        return manager.set_selected_take(job_id, n, body.selected_take)
    except (IndexError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/jobs/{job_id}/artifacts")
def get_artifacts(job_id: str) -> dict:
    _load_or_404(job_id)
    return {"job_id": job_id, "artifacts": manager.artifacts(job_id)}


@app.post("/jobs/{job_id}/export")
def export_job(job_id: str, all_takes: bool = False) -> dict:
    """Copy selected takes to the DAW exchange folder.

    `all_takes=true` copies every take instead, so a client can audition variants — the REAPER
    script loads them as takes on one item. The generated `.RPP` always shows only the selected
    ones either way.
    """
    _load_or_404(job_id)
    dest = daw_exchange(cfg)
    return {"job_id": job_id, "dest": str(dest),
            **manager.export(job_id, dest, all_takes=all_takes)}


@app.get("/events")
async def events(request: Request) -> StreamingResponse:
    q = manager.subscribe()
    loop = asyncio.get_event_loop()

    async def gen():
        try:
            yield "event: hello\ndata: {}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await loop.run_in_executor(None, functools.partial(q.get, True, 15))
                except _queue.Empty:
                    yield ": ping\n\n"
                    continue
                yield f"data: {json.dumps(ev)}\n\n"
        finally:
            manager.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream")
