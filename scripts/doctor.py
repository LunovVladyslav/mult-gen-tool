#!/usr/bin/env python
"""scripts/doctor.py — Stage 1 environment check.

Reports, per tool: env present, dependencies import, torch sees CUDA, CUDA/torch
version, VRAM, and compute capability (checked explicitly against the expected
sm_120 Blackwell target, per SPEC §2). Exits non-zero if any tool is not green,
so setup on a clean machine can be gated on it.

This file itself imports nothing heavy: it must run in the base/orchestrator
interpreter before any tool env exists. It shells into each tool env with
`conda run` and reads the JSON emitted by scripts/_probe.py.

    python scripts/doctor.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    try:
        import tomli as tomllib  # type: ignore
    except ModuleNotFoundError:
        tomllib = None  # handled in load_config()

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config.toml"
PROBE = ROOT / "scripts" / "_probe.py"

OK, FAIL, WARN = "OK", "FAIL", "WARN"


def load_config() -> dict:
    if tomllib is None:
        sys.exit("doctor: need Python 3.11+ (tomllib) or `pip install tomli` in the base env.")
    with CONFIG.open("rb") as fh:
        return tomllib.load(fh)


def _parse_probe(stdout: str) -> dict:
    # conda / activation hooks may print noise; take the last JSON object line.
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {"_error": f"unparseable probe output: {stdout.strip()[:400]}"}


def run_probe(cmd: list[str], timeout: int, cwd: str | None = None) -> dict:
    env = None
    if cwd:
        # `python /abs/path/_probe.py` puts the SCRIPT's directory on sys.path[0], not the cwd,
        # so cwd alone cannot make a checkout importable. The real wrapper runs `python cli.py`
        # from the repo root, where sys.path[0] IS the repo; PYTHONPATH reproduces that.
        env = {**os.environ, "PYTHONPATH": cwd}
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env)
    except FileNotFoundError as exc:
        return {"_error": f"{exc.filename or cmd[0]} not found on PATH"}
    except subprocess.TimeoutExpired:
        return {"_error": "probe timed out"}
    if out.returncode != 0:
        return {"_error": f"probe exit {out.returncode}: {(out.stderr or out.stdout).strip()[:400]}"}
    return _parse_probe(out.stdout)


def sm_label(cap: list[int]) -> str:
    return f"sm_{cap[0]}{cap[1]}"


def conda_exe(cfg: dict) -> str:
    return (cfg.get("bin") or {}).get("conda") or "conda"


def check_binary(tool: dict, cfg: dict) -> tuple[str, str]:
    override = (cfg.get("bin") or {}).get(tool["binary"])
    name = override or tool["binary"]
    resolved = shutil.which(name)
    if not resolved:
        return FAIL, f"'{name}' not found (add to PATH or set [bin].{tool['binary']} in config.toml)"
    try:
        out = subprocess.run([resolved, "-version"], capture_output=True, text=True, timeout=30)
        first = (out.stdout or out.stderr).splitlines()[0] if (out.stdout or out.stderr) else ""
        return OK, first
    except Exception as exc:  # noqa: BLE001
        return FAIL, f"{type(exc).__name__}: {exc}"


def evaluate_tool(tool: dict, cfg: dict) -> tuple[str, str]:
    kind = tool["kind"]
    if kind == "binary":
        return check_binary(tool, cfg)

    imports = tool.get("imports", [])
    need_cuda = kind == "torch-gpu"

    if kind == "cpu-main":
        report = run_probe([sys.executable, str(PROBE), "--imports", ",".join(imports)], 60)
    else:
        env_path = ROOT / tool["env"]
        if not env_path.exists():
            return FAIL, f"env missing: {tool['env']} — create it (see SETUP.md)"
        cmd = [conda_exe(cfg), "run", "-p", str(env_path), "python", str(PROBE),
               "--imports", ",".join(imports)]
        if need_cuda:
            cmd.append("--need-cuda")
        # Tools whose source is a checkout rather than an installed package (acestep) are only
        # importable from the repo root — which is exactly how run.ps1 invokes them. Probe under
        # the same condition, or the check reports a failure the real run would never hit.
        repo = tool.get("repo")
        if repo and not Path(repo).is_dir():
            return FAIL, f"repo not found: {repo} (config.toml [[tools]] {tool['name']}.repo)"
        report = run_probe(cmd, 300, cwd=repo)

    if "_error" in report:
        return FAIL, report["_error"]

    status = OK
    msgs: list[str] = []

    bad = [n for n, r in report.get("imports", {}).items() if not r.get("ok")]
    if bad:
        status = FAIL
        msgs.append("imports failed: " + "; ".join(
            f"{n} ({report['imports'][n]['error']})" for n in bad))
        if "fairseq" in bad:
            msgs.append("fairseq is the likely blocker — consider Seed-VC/Applio (SPEC §11)")

    if need_cuda:
        cuda = report.get("cuda") or {}
        if not cuda:
            status = FAIL
            msgs.append("no CUDA info (torch missing?)")
        elif not cuda.get("cuda_available"):
            status = FAIL
            build = cuda.get("torch_cuda_build")
            msgs.append(
                f"torch {cuda.get('torch_version')} (cuda build {build}) cannot see the GPU — "
                "reinstall torch for cu128 FIRST (see SETUP.md)")
        else:
            cap = cuda.get("capability")
            expected = cfg["gpu"]["expected_capability"]
            msgs.append(
                f"{cuda.get('device_name')} {sm_label(cap)} · torch {cuda.get('torch_version')}"
                f" cu{cuda.get('torch_cuda_build')} · {cuda.get('vram_total_mb')} MB")
            if cap != expected:
                if status == OK:
                    status = WARN
                msgs.append(f"capability {cap} != expected {expected} ({sm_label(expected)})")

    return status, " | ".join(m for m in msgs if m) or "ok"


def main() -> int:
    cfg = load_config()
    exp = cfg["gpu"]["expected_capability"]
    print(f"studio-orchestrator doctor — {ROOT}")
    print(f"expected GPU: {sm_label(exp)} (cap {exp}) · "
          f"VRAM budget {cfg['gpu']['vram_budget_mb']} / {cfg['gpu']['physical_vram_mb']} MB\n")

    conda = conda_exe(cfg)
    if not shutil.which(conda):
        print(f"[{WARN}] conda not found ({conda}) — set [bin].conda in config.toml or add it to PATH.\n")

    results: list[tuple[str, str, str]] = []
    for tool in cfg.get("tools", []):
        status, msg = evaluate_tool(tool, cfg)
        results.append((tool["name"], status, msg))
        print(f"[{status:^4}] {tool['name']:<11} {msg}")

    reds = [name for name, s, _ in results if s == FAIL]
    warns = [name for name, s, _ in results if s == WARN]
    print()
    if reds:
        print(f"{len(reds)} tool(s) not ready: {', '.join(reds)}")
        return 1
    print(f"all tools green{f' ({len(warns)} warning(s): ' + ', '.join(warns) + ')' if warns else ''}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
