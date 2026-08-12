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
import subprocess
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .analysis import primary_audio
from .config import conda_exe, daw_exchange, load_config, tool_env, workspace_root

ROOT = Path(__file__).resolve().parents[1]
from .jobs import JobManager
from .pipelines import PresetError, expand_named, list_presets, load_preset
from .runners.local import LocalRunner
from .schemas import JobRequest, Manifest, StepRequest
from .workspace import Workspace, step_slug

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
    """Live system state: what the GPU is doing right now, and whether a job is running.

    VRAM is read from nvidia-smi rather than remembered from the last take, because the useful
    question during a run is "how close to the edge are we *now*" — this card peaks at 96% of
    8151 MB on a full-track generation.
    """
    from .runners.vram import nvidia_smi, _sample

    used = _sample(nvidia_smi()) if nvidia_smi() else None
    physical = cfg["gpu"]["physical_vram_mb"]
    cur = manager._current
    running = None
    if cur:
        running = {**cur, "elapsed_sec": round(time.time() - cur["started_at"])}
    return {
        "status": "ok",
        "vram_budget_mb": cfg["gpu"]["vram_budget_mb"],
        "vram_physical_mb": physical,
        "vram_used_mb": used,
        "vram_used_pct": round(used / physical * 100) if used else None,
        "queue_depth": manager._queue.qsize(),
        "worker_alive": manager._worker.is_alive(),
        "running": running,
    }


@app.get("/tools")
def tools() -> dict:
    """What the machine is equipped with: envs, wrappers, checkpoints, and which ops are real.

    Filesystem inspection only — no imports, no subprocesses, so it is cheap enough to poll.
    That also keeps it honest about its own limits: presence is not health. `doctor.py` is
    still the thing that catches an env that imports but cannot execute (a shallow
    `import demucs` passed while `python -m demucs` was broken), so this reports what exists
    and does not claim it works.
    """
    from .adapters.base import STUBBED_OPS, _REGISTRY

    out = []
    for t in cfg.get("tools", []):
        env = ROOT / t["env"] if t.get("env") else None
        entry = {
            "name": t["name"],
            "kind": t.get("kind"),
            "env": t.get("env"),
            "env_present": bool(env and (env / "python.exe").is_file()),
            "wrapper_present": (ROOT / "tools" / t["name"] / "run.ps1").is_file(),
        }
        if t.get("repo"):
            repo = Path(t["repo"])
            entry["repo"] = t["repo"]
            entry["repo_present"] = repo.is_dir()
            ck = repo / "checkpoints"
            entry["checkpoints"] = (
                sorted(p.name for p in ck.iterdir() if p.is_dir()) if ck.is_dir() else []
            )
        out.append(entry)
    return {
        "tools": out,
        "ops": {op: ("stub" if op in STUBBED_OPS else "real") for op in sorted(_REGISTRY)},
    }


@app.get("/jobs")
def list_jobs(limit: int = 25) -> dict:
    """Recent jobs, newest first. Job ids are timestamp-prefixed, so name order is time order."""
    root = workspace_root(cfg)
    if not root.is_dir():
        return {"jobs": []}
    out = []
    for d in sorted((p for p in root.iterdir() if p.is_dir() and (p / "manifest.json").is_file()),
                    key=lambda p: p.name, reverse=True)[:limit]:
        try:
            m = manager.ws.load(d.name)
        except Exception:  # noqa: BLE001 — a broken manifest must not hide the rest
            out.append({"job_id": d.name, "status": "unreadable"})
            continue
        takes = [t for s in m.steps for t in s.takes]
        running = next((i for i, s in enumerate(m.steps) if s.status == "running"), None)
        out.append({
            "job_id": m.job_id,
            "status": m.status,
            "pipeline": m.pipeline,
            "ops": [s.op for s in m.steps],
            "running_step": running,
            "takes": len(takes),
            "failed_takes": sum(1 for t in takes if t.exit_code not in (0, None)),
            "vram_peak_mb": max((t.vram_peak_mb or 0 for t in takes), default=None) or None,
            "created_at": m.created_at,
        })
    return {"jobs": out}


@app.get("/jobs/{job_id}/log")
def job_log(job_id: str, step: int | None = None, take: int | None = None,
            tail: int = 200) -> dict:
    """A step's log, or the worker's own `logs/job.log` when no step is named.

    `job.log` is where a crash lands before any step starts — that path was invisible until a
    Windows sharing violation killed jobs with `step: pending` and zero takes and left nothing
    to read (see `_fail`).
    """
    m = _load_or_404(job_id)
    job_dir = manager.ws.job_dir(job_id)
    if step is None:
        path = job_dir / "logs" / "job.log"
    else:
        try:
            s = m.steps[step]
        except IndexError:
            raise HTTPException(status_code=404, detail=f"no step {step}")
        # Prefer the manifest's own record; fall back to disk for a take that is still
        # running. A Take is appended only after the subprocess exits, so during a generation
        # the manifest knows nothing about the run whose log is being written right now — and
        # watching that log is the main reason to read one at all.
        t = next((x for x in s.takes if (take is None or x.n == take) and x.log), None)
        if t is not None:
            path = job_dir / t.log
        else:
            logs = sorted((job_dir / "logs").glob(
                f"{step_slug(step, s)}_t{take if take is not None else '*'}.log"),
                key=lambda p: p.stat().st_mtime)
            if not logs:
                raise HTTPException(
                    status_code=404,
                    detail=f"no log for step {step}"
                           + (f" take {take}" if take is not None else " yet"))
            path = logs[-1]
    if not path.is_file():
        return {"job_id": job_id, "path": str(path), "text": "", "missing": True}
    lines = path.read_text("utf-8", errors="replace").splitlines()
    return {"job_id": job_id, "path": str(path), "lines": len(lines),
            "text": "\n".join(lines[-tail:])}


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


@app.get("/jobs/{job_id}/takes/{n}/report")
def take_report(job_id: str, n: int, step: int = 0, bpm: float = 120.0) -> dict:
    """A plain-language verdict on one take: usable, and if not, what to change.

    Added because "it sounds strange" is hard to act on, while "33 ms of jitter against a 16 ms
    floor, and more instructions will not fix it" is. Runs in a tool env like every other
    measurement (SPEC §3.1).
    """
    manifest = _load_or_404(job_id)
    try:
        take = next(t for t in manifest.steps[step].takes if t.n == n)
    except (IndexError, StopIteration):
        raise HTTPException(status_code=404, detail=f"no take {n} on step {step}")
    audio = primary_audio([manager.ws.job_dir(job_id) / o for o in take.outputs])
    if audio is None:
        raise HTTPException(status_code=400, detail="this take has no single audio output")

    env = ROOT / (cfg.get("analysis", {}).get("env") or "tools/basicpitch/env")
    out = subprocess.run(
        [conda_exe(cfg) or "conda", "run", "-p", str(env), "python",
         str(ROOT / "scripts" / "take_report.py"), str(audio), str(bpm)],
        capture_output=True, text=True, timeout=600,
    )
    if out.returncode != 0:
        raise HTTPException(status_code=500, detail=(out.stderr or "report failed")[:400])
    return {"job_id": job_id, "take": n, "report": out.stdout}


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
