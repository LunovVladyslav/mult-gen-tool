"""`master` (matchering + ffmpeg loudnorm) on real audio.

Checks the thing that actually matters for SPEC §8.4: does the output land on the requested
integrated LUFS? Verified with an independent ffmpeg measurement, not by trusting the tool.

    conda run -p ./env python scripts/stage3_master_test.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import cfg, manager  # noqa: E402
from app.schemas import JobRequest  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


def make_wav(path: Path, seconds: float, hz: int, gain_db: float) -> Path:
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={hz}:duration={seconds}",
         "-af", f"volume={gain_db}dB", "-ar", "48000", "-ac", "2", str(path)],
        check=True, capture_output=True,
    )
    return path


def measured_lufs(path: Path) -> float:
    out = subprocess.run(
        [FFMPEG, "-hide_banner", "-nostats", "-i", str(path),
         "-af", "loudnorm=print_format=json", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    blob = out.stderr[out.stderr.rfind("{"):out.stderr.rfind("}") + 1]
    return float(json.loads(blob)["input_i"])


def run_job(steps: list, inputs: dict, timeout: float = 900) -> object:
    manifest = manager.ws.create_job(JobRequest(inputs=inputs, steps=steps))
    manager._queue.put(("job", manifest.job_id))
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = manager.ws.load(manifest.job_id)
        if m.status in ("done", "failed"):
            return m
        time.sleep(1.0)
    raise TimeoutError("master job did not finish")


def main() -> int:
    if not FFMPEG:
        sys.exit("ffmpeg not on PATH")
    tmp = Path(tempfile.mkdtemp(prefix="so_master_"))
    cfg["paths"]["daw_exchange"] = str(tmp / "exchange")

    # A deliberately quiet input, so hitting the target requires real gain, not luck.
    quiet = make_wav(tmp / "quiet_take.wav", 6.0, 220, gain_db=-24)
    before = measured_lufs(quiet)
    print(f"  input measures {before:.1f} LUFS")

    for target in (-14.0, -18.0):   # §8.4: normal tracks vs ambient
        m = run_job([{"op": "master", "params": {"lufs": target}}],
                    {"reference": str(quiet)})
        assert m.status == "done", f"master failed for {target} LUFS: {m.status}"
        take = m.steps[0].takes[0]
        out = [o for o in take.outputs if o.endswith("master.wav")]
        assert out, take.outputs
        path = manager.ws.job_dir(m.job_id) / out[0]
        got = measured_lufs(path)
        # loudnorm's linear mode lands within a few tenths; allow 1.5 dB for the true-peak
        # limiter pulling a hot input down.
        assert abs(got - target) <= 1.5, f"asked {target} LUFS, got {got:.1f}"
        print(f"  target {target:g} LUFS -> measured {got:.1f} LUFS  ({out[0]})")

    # §5 names the output `master.wav`, and a bad LUFS sign must be caught before the tool runs
    from app.adapters.matchering import MatcheringAdapter
    from app.adapters.context import StepContext
    try:
        MatcheringAdapter().build(StepContext(
            op="master", params={"lufs": 14}, job_dir=tmp, take_dir=tmp,
            inputs={"reference": quiet}, log_file=tmp / "l.log"))
    except ValueError as exc:
        assert "negative" in str(exc)
    else:
        raise AssertionError("a positive LUFS value must be rejected")
    print("  positive LUFS rejected before the tool runs")

    print("\nSTAGE 3 (master): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
