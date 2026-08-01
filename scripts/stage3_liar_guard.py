"""Regression test for the "tool lies about its exit code" guard.

basic-pitch 0.4.0 catches its own exceptions, writes no MIDI, and still exits 0 (observed
Stage 3). Before the guard, such a step was recorded as `done` with zero outputs, and the
job reported success. This asserts the step now FAILS.

    conda run -p ./env python scripts/stage3_liar_guard.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.jobs import EMPTY_OUTPUT_EXIT  # noqa: E402
from app.main import manager  # noqa: E402
from app.schemas import JobRequest  # noqa: E402


def main() -> int:
    req = JobRequest(
        inputs={"reference": "input/not_really_audio.wav"},
        steps=[{"op": "transcribe", "params": {}}],
    )
    manifest = manager.ws.create_job(req)
    job_id = manifest.job_id

    # a file that is NOT decodable audio — basic-pitch will fail internally but exit 0
    bad = manager.ws.job_dir(job_id) / "input" / "not_really_audio.wav"
    bad.write_bytes(b"STUB not audio")

    manager._queue.put(("job", job_id))
    deadline = time.time() + 600
    while time.time() < deadline:
        m = manager.ws.load(job_id)
        if m.status in ("done", "failed"):
            break
        time.sleep(0.2)

    step = m.steps[0]
    take = step.takes[0]
    print(f"job status   : {m.status}")
    print(f"step status  : {step.status}")
    print(f"take exit    : {take.exit_code}")
    print(f"take outputs : {take.outputs}")

    assert m.status == "failed", f"undecodable audio must FAIL the job, got {m.status}"
    assert step.status == "failed", f"step must be failed, got {step.status}"
    assert take.exit_code == EMPTY_OUTPUT_EXIT, (
        f"expected the empty-output guard ({EMPTY_OUTPUT_EXIT}), got {take.exit_code}"
    )
    assert not [o for o in take.outputs if o.endswith(".mid")], "no MIDI should exist"

    log = (manager.ws.job_dir(job_id) / take.log).read_text("utf-8", errors="replace")
    assert "produced no *.mid" in log, "the log must say why the step failed"

    print("\nLIAR-GUARD: PASS (exit-0-with-no-output is caught and fails the step)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
