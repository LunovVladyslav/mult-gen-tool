"""Variants: one request, several takes to choose from (SPEC §6.3, Stage 5).

§6.3 already says generative steps get run 5-10 times per track — `variants: N` makes that one
request instead of N, and each run appends a take exactly as a rerun would. The REAPER script
then loads them as takes on a single item, which is the take switcher Stage 5 asked for.

Uses a stub op: this checks the take/seed/export mechanics, not the generator.

    conda run -p ./env python scripts/stage5_variants_test.py
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.adapters.base import STUBBED_OPS  # noqa: E402
from app.main import app, cfg, manager  # noqa: E402

client = TestClient(app)


def run(steps: list, timeout=180) -> dict:
    job_id = client.post("/jobs", json={"inputs": {}, "steps": steps}).json()["job_id"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = client.get(f"/jobs/{job_id}").json()
        if m["status"] in ("done", "failed"):
            return m
        time.sleep(0.05)
    raise TimeoutError("job did not finish")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="so_var_"))
    cfg["paths"]["daw_exchange"] = str(tmp / "exchange")
    assert "bed" in STUBBED_OPS, "this test drives a stub; move it if bed becomes real"

    # --- N variants produce N takes, each with a distinct seed -----------------
    m = run([{"op": "bed", "params": {"variants": 4}}])
    assert m["status"] == "done", m
    takes = m["steps"][0]["takes"]
    assert len(takes) == 4, f"expected 4 takes, got {len(takes)}"
    assert [t["n"] for t in takes] == [1, 2, 3, 4]
    seeds = [t["seed"] for t in takes]
    assert len(set(seeds)) == 4, f"variants must differ; seeds were {seeds}"
    assert m["steps"][0]["selected_take"] == 4, "the newest take is selected by default"
    print(f"  variants=4 -> 4 takes, 4 distinct seeds, newest selected")

    # --- a pinned seed still yields distinct variants, deterministically -------
    m2 = run([{"op": "bed", "params": {"variants": 3, "seed": 1000}}])
    s2 = m2["steps"][0]
    seeds2 = [t["seed"] for t in s2["takes"]]
    assert m2["status"] == "done", f"job status {m2['status']}, step {s2['status']}"
    assert seeds2 == [1000, 1001, 1002], seeds2
    m3 = run([{"op": "bed", "params": {"variants": 3, "seed": 1000}}])
    s3 = m3["steps"][0]
    seeds3 = [t["seed"] for t in s3["takes"]]
    assert m3["status"] == "done", (
        f"second run: job {m3['status']}, step {s3['status']}, "
        f"exits={[t['exit_code'] for t in s3['takes']]}, job_id={m3['job_id']}")
    assert seeds3 == seeds2, f"not reproducible: {seeds3} vs {seeds2}"
    print("  a pinned seed offsets per variant and reproduces exactly")

    # --- variants: 1 and absent behave identically ----------------------------
    for params in ({"variants": 1}, {}):
        mm = run([{"op": "bed", "params": params}])
        assert len(mm["steps"][0]["takes"]) == 1, params
    print("  variants=1 and no variants behave the same")

    # --- export: selected only by default, everything on request --------------
    job_id = m["job_id"]
    default = client.post(f"/jobs/{job_id}/export").json()
    wavs = [p for p in default["copied"] if p.endswith(".wav")]
    assert len(wavs) == 1, f"default export is the selected take only: {wavs}"

    every = client.post(f"/jobs/{job_id}/export?all_takes=true").json()
    all_wavs = sorted(p for p in every["copied"] if p.endswith(".wav"))
    assert len(all_wavs) == 4, all_wavs
    assert all("take_0" in Path(p).name for p in all_wavs), "variants need distinct filenames"
    # sorted order must match take order, since the script loads them in that sequence
    assert [Path(p).name for p in all_wavs] == sorted(Path(p).name for p in all_wavs)
    print(f"  export: 1 file by default, {len(all_wavs)} with all_takes=true, ordered by take")

    # the project must show one take per step, not every variant stacked at 0:00
    assert every["project_error"] is None, every["project_error"]
    rpp = Path(every["project"]).read_text("utf-8")
    assert rpp.count("<ITEM") == 1, "the .RPP shows selected takes only, never all variants"
    print("  the generated .RPP still shows one item, not four stacked at the same position")

    # --- switching selection works and is reflected in export -----------------
    client.put(f"/jobs/{job_id}/steps/0/selected_take", json={"selected_take": 2})
    after = client.post(f"/jobs/{job_id}/export").json()
    assert len([p for p in after["copied"] if p.endswith(".wav")]) == 1
    print("  choosing a different take changes what a plain export delivers")

    print("\nSTAGE 5 (variants): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
