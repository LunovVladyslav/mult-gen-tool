"""Peak VRAM sampling for a running step (SPEC §6.2).

`vram_peak_mb` is the primary diagnostic at 8 GB, and the orchestrator cannot read it from
inside the tool: it never imports torch (SPEC §3.1) and the work happens two processes down
(wrapper -> conda run -> python). So we sample the device from outside with `nvidia-smi`
while the step runs and keep the maximum.

Caveat, deliberately not hidden: this is **whole-device** used memory, not our process's
alone. Per-process attribution is unreliable here because the PID we spawn is the wrapper,
not the process that allocates. With exactly one worker (SPEC §7) and no other GPU load,
device usage is the step's usage; if something else is on the GPU, the number reads high.
"""
from __future__ import annotations

import shutil
import subprocess
import threading
from typing import Optional

_QUERY = ["--query-gpu=memory.used", "--format=csv,noheader,nounits"]


def nvidia_smi() -> Optional[str]:
    return shutil.which("nvidia-smi")


def _sample(exe: str) -> Optional[int]:
    try:
        out = subprocess.run([exe, *_QUERY], capture_output=True, text=True, timeout=5)
        if out.returncode != 0:
            return None
        first = out.stdout.strip().splitlines()[0]
        return int(float(first.strip()))
    except Exception:  # noqa: BLE001 — sampling must never break a step
        return None


class VramSampler:
    """Polls device memory in a background thread; `peak_mb` holds the maximum seen.

    Used as a context manager so sampling always stops, even if the step raises.
    """

    def __init__(self, interval_sec: float = 1.0):
        self.interval = interval_sec
        self.peak_mb: Optional[int] = None
        self._exe = nvidia_smi()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _loop(self) -> None:
        assert self._exe
        while not self._stop.is_set():
            value = _sample(self._exe)
            if value is not None and (self.peak_mb is None or value > self.peak_mb):
                self.peak_mb = value
            self._stop.wait(self.interval)

    def __enter__(self) -> "VramSampler":
        if self._exe:  # no GPU / no driver tooling -> peak stays None, which is honest
            self._thread = threading.Thread(target=self._loop, name="vram", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
