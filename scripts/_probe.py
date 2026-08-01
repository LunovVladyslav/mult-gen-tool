#!/usr/bin/env python
"""Environment probe. Runs *inside* a tool's env and prints one JSON line to stdout.

Kept strictly stdlib-only so it runs in any env — even a half-broken one — and
*reports* what is missing instead of crashing. Invoked by scripts/doctor.py, either
in the orchestrator interpreter or, for env-based tools, via:

    conda run -p <env> python scripts/_probe.py --imports pkg1,pkg2 [--need-cuda]
"""
from __future__ import annotations

import argparse
import importlib
import json
import platform
import sys


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--imports", default="", help="comma-separated modules to import-check")
    ap.add_argument("--need-cuda", action="store_true", help="also probe torch/CUDA/device")
    args = ap.parse_args()

    report: dict = {
        "python_version": platform.python_version(),
        "executable": sys.executable,
        "imports": {},
        "cuda": None,
        "errors": [],
    }

    for name in (n.strip() for n in args.imports.split(",") if n.strip()):
        try:
            importlib.import_module(name)
            report["imports"][name] = {"ok": True}
        except Exception as exc:  # noqa: BLE001 — report, never raise
            report["imports"][name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    if args.need_cuda:
        try:
            import torch  # type: ignore

            cuda: dict = {
                "torch_version": torch.__version__,
                "torch_cuda_build": torch.version.cuda,  # e.g. "12.8", or None for CPU builds
                "cuda_available": bool(torch.cuda.is_available()),
                "device_name": None,
                "capability": None,
                "vram_total_mb": None,
            }
            if torch.cuda.is_available():
                cuda["device_name"] = torch.cuda.get_device_name(0)
                major, minor = torch.cuda.get_device_capability(0)
                cuda["capability"] = [major, minor]
                cuda["vram_total_mb"] = round(
                    torch.cuda.get_device_properties(0).total_memory / (1024 * 1024)
                )
            report["cuda"] = cuda
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"cuda-probe: {type(exc).__name__}: {exc}")

    sys.stdout.write(json.dumps(report) + "\n")


if __name__ == "__main__":
    main()
