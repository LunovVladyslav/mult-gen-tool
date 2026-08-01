"""LocalRunner — runs a CommandSpec as a subprocess (SPEC §7).

- stdout+stderr stream to the log file, never buffered in memory (ACE-Step is verbose).
- per-step timeout from the spec; a timeout is a non-zero exit.
- sets CONDA_EXE so the tool wrappers can resolve conda without it being on PATH.

Sequencing (exactly one worker) is enforced by the queue in jobs.py, not here.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from .base import CommandSpec, RunResult
from .vram import VramSampler

TIMEOUT_EXIT = 124
NOT_FOUND_EXIT = 127

ROOT = Path(__file__).resolve().parents[2]


class LocalRunner:
    def __init__(self, conda_exe: Optional[str] = None, extra_env: Optional[dict] = None):
        self.conda_exe = conda_exe
        self.extra_env = dict(extra_env or {})  # e.g. ACESTEP_REPO, read by the wrappers

    def _resolve_argv(self, spec: CommandSpec) -> list[str]:
        """Turn a location-agnostic spec into a concrete argv by picking this platform's
        tool wrapper (SPEC §3.1). Adapters never do this themselves."""
        if not spec.tool:
            return spec.argv
        tool_dir = ROOT / "tools" / spec.tool
        if sys.platform == "win32":
            wrapper = tool_dir / "run.ps1"
            return [
                "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(wrapper), *spec.argv,
            ]
        return ["bash", str(tool_dir / "run.sh"), *spec.argv]

    def execute(
        self, spec: CommandSpec, input_files: list[Path], log_file: Path
    ) -> RunResult:
        argv = self._resolve_argv(spec)
        env = dict(os.environ)
        if self.conda_exe:
            env["CONDA_EXE"] = self.conda_exe  # tool wrappers read this (conda not on PATH)
        env.update(self.extra_env)
        env.update(spec.env)

        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("w", encoding="utf-8", errors="replace") as log:
            for note in spec.preamble:  # adapter warnings first (SPEC §8.1)
                log.write(note + "\n")
            log.write("$ " + " ".join(argv) + "\n\n")
            log.flush()
            with VramSampler() as vram:  # SPEC §6.2 — peak VRAM is the 8 GB diagnostic
                try:
                    result = subprocess.run(
                        argv,
                        cwd=str(spec.cwd) if spec.cwd else None,
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        timeout=spec.timeout_sec,
                    )
                    code = result.returncode
                except subprocess.TimeoutExpired:
                    log.write(f"\n[runner] timed out after {spec.timeout_sec}s\n")
                    code = TIMEOUT_EXIT
                except FileNotFoundError as exc:
                    log.write(f"\n[runner] command not found: {exc}\n")
                    code = NOT_FOUND_EXIT
            if vram.peak_mb is not None:
                log.write(f"\n[runner] peak device VRAM during this step: {vram.peak_mb} MB\n")

        outputs: list[Path] = []
        if spec.output_dir.exists():
            outputs = sorted(p for p in spec.output_dir.rglob("*") if p.is_file())
        return RunResult(
            exit_code=code,
            output_files=outputs,
            vram_peak_mb=vram.peak_mb,
            host="local",
            cost_usd=0.0,
        )
