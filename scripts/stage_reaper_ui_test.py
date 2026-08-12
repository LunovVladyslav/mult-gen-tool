"""Run every ReaScript's draw loop headlessly, against fixtures built from the real schemas.

The ReaScripts are the control surface (SPEC §3.4), and they are the one part of this system
with no test coverage — they only run inside REAPER, where a mistake surfaces as a modal error
in the middle of a session. `luac -p` proves a file parses, and parsing was never the problem:
the failures that actually reach REAPER are a constant that does not exist (`ChildFlags_Border`
is spelled `Borders`), a format string handed a nil, an unbalanced Begin/End on one branch.

`reaper/test_imgui_headless.lua` mocks ReaImGui strictly — its symbol table is read from
ReaImGui's own API dump, so an unknown call is the same error the real shim raises — and runs
several frames. This script drives it over every script, against several states the panels must
survive: a normal job, one mid-generation, an orchestrator that is not answering, a dead worker
with a failed take and no measurements at all, and a caption containing an unbalanced bracket
(which broke the monitor's take table until its JSON reader gained a fallback).

Fixtures are generated from the pydantic models rather than captured, so when a SPEC §6.2 field
changes, what the Lua is tested against changes with it.

    conda run -p ./env python scripts/stage_reaper_ui_test.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.schemas import Manifest, ManifestStep, Take  # noqa: E402

HARNESS = ROOT / "reaper" / "test_imgui_headless.lua"
LUA_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Lua" / "bin" / "lua.exe",
    Path("lua.exe"),
    Path("lua"),
]


def find_lua() -> str | None:
    for c in LUA_CANDIDATES:
        if c.is_file():
            return str(c)
    return shutil.which("lua") or shutil.which("lua54") or shutil.which("lua5.4")


def _manifest(**kw) -> dict:
    """A manifest as GET /jobs/{id} returns it — via the real model, so it cannot drift."""
    take = Take(**{
        "n": 1, "outputs": ["output/00_arrange/take_01/arrange.wav"], "seed": 1234,
        "log": "logs/00_arrange_t1.log", "exit_code": 0, "vram_peak_mb": 7801,
        "duration_sec": 239.0, "bpm_measured": 125.0, "bpm_drift": 2.344, "key": "A minor",
        **kw.pop("take", {}),
    })
    step = ManifestStep(
        op="arrange", status="done", selected_take=1, takes=[take],
        params=kw.pop("params", {"caption": "warm strings", "bpm": 128}),
    )
    m = Manifest(
        job_id="20260805-120000-abcd", steps=[step],
        created_at="2026-08-05T12:00:00Z", updated_at="2026-08-05T12:04:00Z",
        **{"status": "done", **kw},
    )
    return json.loads(m.model_dump_json())


def _jobs_list(**over) -> dict:
    row = {
        "job_id": "20260805-120000-abcd", "status": "done", "pipeline": None,
        "ops": ["arrange"], "running_step": None, "takes": 1, "failed_takes": 0,
        "vram_peak_mb": 7801, "created_at": "2026-08-05T12:00:00Z",
    }
    row.update(over)
    return {"jobs": [row, {**row, "job_id": "20260805-110000-ffff", "status": "failed",
                           "failed_takes": 1, "ops": ["stemgen", "transcribe"]}]}


HEALTH_IDLE = {
    "status": "ok", "vram_budget_mb": 7168, "vram_physical_mb": 8192, "vram_used_mb": 1500,
    "vram_used_pct": 18, "queue_depth": 0, "worker_alive": True, "running": None,
}
HEALTH_RUNNING = {
    **HEALTH_IDLE, "vram_used_mb": 7850, "vram_used_pct": 96, "queue_depth": 2,
    "running": {"job_id": "20260805-120000-abcd", "step": 0, "op": "stemgen", "take": 3,
                "variant": 2, "started_at": 1.0, "log": "logs/00_stemgen_t3.log",
                "elapsed_sec": 412},
}
# No nvidia-smi and a stopped worker: every number the panels display is None at once.
HEALTH_DEAD = {
    **HEALTH_IDLE, "vram_used_mb": None, "vram_used_pct": None, "worker_alive": False,
}
TOOLS = {
    "tools": [
        {"name": "acestep", "kind": "torch-gpu", "env": "tools/acestep/env", "env_present": True,
         "wrapper_present": True, "repo": "C:/x/ACE-Step-1.5", "repo_present": True,
         "checkpoints": ["acestep-v15-base", "vae"]},
        {"name": "demucs", "kind": "torch-gpu", "env": "tools/demucs/env", "env_present": False,
         "wrapper_present": True},
        {"name": "video", "kind": "binary", "env": None, "env_present": False,
         "wrapper_present": False},
    ],
    "ops": {"arrange": "real", "bed": "stub", "stemgen": "real", "longform": "stub"},
}
LOG = {"job_id": "x", "path": "p", "lines": 4, "text":
       'Traceback (most recent call last):\n  File "x.py", line 1\n'
       "RuntimeError: CUDA out of memory\n[analysis] BPM DRIFT 4.1% exceeds the threshold"}
# What POST /jobs returns, and what the panel needs to reach its own placement path: without
# these the panel never gets a job id, never polls, never places takes, and the whole
# submit -> poll -> place -> audition flow — most of what the panel does — goes untested.
EXPORT = {"job_id": "20260805-120000-abcd", "dest": "C:/exchange",
          "files": [f"C:/exchange/arrange__take_{n:02d}.wav" for n in (1, 2, 3)]}
REPORT = {"job_id": "20260805-120000-abcd", "take": 1,
          "report": "length : 30.00s\ntempo : 127.90 bpm\n* TIGHT - 16 ms jitter"}


def fixtures() -> dict[str, dict[str, object]]:
    """One directory per state the panels must survive."""
    failed_take = {"exit_code": 125, "vram_peak_mb": None, "duration_sec": None,
                   "bpm_measured": None, "bpm_drift": None, "key": None, "outputs": []}
    common = {"tools": TOOLS, "log": LOG, "export": EXPORT, "report": REPORT,
              "submit": _manifest(status="queued")}
    return {
        "normal": {**common, "health": HEALTH_IDLE, "jobs": _jobs_list(),
                   "detail": _manifest()},
        "running": {**common, "health": HEALTH_RUNNING,
                    "jobs": _jobs_list(status="running", running_step=0),
                    "detail": _manifest(status="running")},
        # Every response empty: curl could not reach the orchestrator.
        "down": dict.fromkeys(
            ("health", "tools", "jobs", "detail", "log", "export", "report", "submit"), ""),
        "dead": {**common, "health": HEALTH_DEAD,
                 "jobs": _jobs_list(status="failed", failed_takes=1, vram_peak_mb=None),
                 "detail": _manifest(status="failed", take=failed_take)},
        # A lone "[" in a caption defeats %b[] balancing in the Lua JSON reader.
        "unbalanced": {**common, "health": HEALTH_IDLE, "jobs": _jobs_list(),
                       "detail": _manifest(params={"caption": "strings [ no closing bracket"})},
    }


def main() -> int:
    lua = find_lua()
    if not lua:
        print("SKIP: no lua interpreter found (install Lua 5.4 to run the ReaScript harness)")
        return 0
    if not HARNESS.is_file():
        print(f"FAIL: harness missing at {HARNESS}")
        return 1

    scripts = sorted(p for p in (ROOT / "reaper").glob("*.lua") if p != HARNESS)
    if not scripts:
        print("FAIL: no ReaScripts found in reaper/")
        return 1

    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        dirs = {}
        for state, files in fixtures().items():
            d = Path(tmp) / state
            d.mkdir()
            for name, body in files.items():
                (d / f"{name}.json").write_text(
                    body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
            dirs[state] = d

        for script in scripts:
            for state, d in dirs.items():
                out = subprocess.run([lua, str(HARNESS), str(script), str(d)],
                                     capture_output=True, text=True, timeout=120)
                tag = f"{script.name} [{state}]"
                line = (out.stdout or out.stderr).strip().splitlines()
                line = line[0] if line else "(no output)"
                if out.returncode != 0:
                    failures.append(f"{tag}: {line}")
                    print(f"  FAIL  {tag}: {line}")
                else:
                    print(f"  ok    {tag}: {line}")

    print()
    if failures:
        print(f"FAILED: {len(failures)} case(s)")
        return 1
    print(f"PASS: {len(scripts)} script(s) x {len(dirs)} state(s), all frames drew cleanly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
