"""Stage 2 acceptance smoke test (SPEC Stage 2).

Drives the real FastAPI app in-process:
  1. a two-step stub pipeline reaches `done`
  2. `rerun` appends `take_02` and re-selects it
  3. `export` copies the selected takes to the (here: temp) DAW exchange folder

Run in the orchestrator env:
    conda run -p ./env python scripts/stage2_smoke.py
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # make `app` importable

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app, cfg, manager  # noqa: E402

# redirect export away from the real ~/Music DAW folder for the test
_tmp = Path(tempfile.mkdtemp(prefix="so_smoke_"))
cfg["paths"]["daw_exchange"] = str(_tmp / "exchange")

client = TestClient(app)


def wait(job_id: str, done_states=("done", "failed"), timeout=30.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = client.get(f"/jobs/{job_id}").json()
        if m["status"] in done_states:
            return m
        time.sleep(0.05)
    raise TimeoutError(f"job {job_id} stuck in {m['status']}")


def main() -> int:
    assert client.get("/health").json()["status"] == "ok"

    # Deliberately uses ops that are still STUBBED, so this test keeps checking orchestrator
    # mechanics (takes / rerun / export) as Stage 3 swaps in real tools. Real adapters get
    # their own tests (scripts/stage3_*.py) with real audio.
    from app.adapters.base import STUBBED_OPS

    assert {"bed", "longform"} <= STUBBED_OPS, (
        "stage2_smoke needs stub ops; move it to other ops now that these are real: "
        f"{ {'bed', 'longform'} - STUBBED_OPS }"
    )
    body = {
        "pipeline": "smoke",
        "inputs": {"reference": "input/riff.wav"},
        "steps": [
            {"op": "bed", "params": {}},
            {"op": "longform", "params": {"source_step": 0}},
        ],
    }
    job_id = client.post("/jobs", json=body).json()["job_id"]
    print("submitted", job_id)

    m = wait(job_id)
    assert m["status"] == "done", m
    assert [s["status"] for s in m["steps"]] == ["done", "done"], m
    assert m["steps"][0]["selected_take"] == 1
    assert m["steps"][1]["params"]["source_step"] == 0
    jd = manager.ws.job_dir(job_id)
    assert (jd / "output" / "00_bed" / "take_01" / "bed.wav").exists()
    assert (jd / "output" / "01_longform" / "take_01" / "longform.wav").exists()
    print("  two-step pipeline -> done, outputs written")

    # rerun step 0 -> append take_02, re-select it
    assert client.post(f"/jobs/{job_id}/steps/0/rerun").json()["queued"] is True
    deadline = time.time() + 30
    while time.time() < deadline:
        m = client.get(f"/jobs/{job_id}").json()
        if len(m["steps"][0]["takes"]) == 2 and m["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert len(m["steps"][0]["takes"]) == 2, m
    assert m["steps"][0]["selected_take"] == 2, m
    assert (jd / "output" / "00_bed" / "take_02" / "bed.wav").exists()
    assert m["status"] == "done", m
    print("  rerun -> take_02 appended and selected")

    # switch selection back to take_01 and confirm it sticks
    m = client.put(f"/jobs/{job_id}/steps/0/selected_take", json={"selected_take": 1}).json()
    assert m["steps"][0]["selected_take"] == 1
    client.put(f"/jobs/{job_id}/steps/0/selected_take", json={"selected_take": 2})  # back to newest

    # export selected takes
    exp = client.post(f"/jobs/{job_id}/export").json()
    copied = exp["copied"]
    assert len(copied) == 2, exp
    for p in copied:
        assert Path(p).exists()
    print(f"  export -> {len(copied)} files to {exp['dest']}")

    print("\nSTAGE 2 SMOKE: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
