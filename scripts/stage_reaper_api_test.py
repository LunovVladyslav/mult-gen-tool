"""The API path the REAPER ReaScript uses — exercised without REAPER.

The script hands the API an absolute file somewhere on disk (a recorded item, or a take it
just rendered from MIDI) and expects: the file is ingested into the job, the manifest keeps
relative paths, and export returns absolute paths plus a project it can read back.

    conda run -p ./env python scripts/stage_reaper_api_test.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.adapters.base import STUBBED_OPS  # noqa: E402
from app.main import app, cfg, manager  # noqa: E402

client = TestClient(app)
_tmp = Path(tempfile.mkdtemp(prefix="so_reaper_"))
cfg["paths"]["daw_exchange"] = str(_tmp / "exchange")


def make_wav(path: Path, seconds: float = 3.0) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg not on PATH")
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"sine=frequency=196:duration={seconds}", "-ar", "44100", "-ac", "2", str(path)],
        check=True, capture_output=True,
    )
    return path


def main() -> int:
    # Uses a stub op on purpose: this exercises the API *path* the ReaScript depends on
    # (absolute input in, absolute paths out), not the generator. Keeping it off stemgen means
    # it stays fast and needs no checkpoints.
    assert "bed" in STUBBED_OPS, "stage_reaper_api_test needs a stub op; 'bed' is now real"

    # The riff lives outside the workspace — exactly what REAPER hands us.
    riff = make_wav(_tmp / "my riff take 1.wav")   # spaces in the name on purpose

    body = {
        "inputs": {"reference": str(riff)},        # absolute path, as the ReaScript sends
        "steps": [{"op": "bed", "params": {"bpm": 128.0, "duration": 3.0}}],
    }
    created = client.post("/jobs", json=body).json()
    job_id = created["job_id"]

    # ingested: copied into the job, and recorded RELATIVELY (SPEC §6.2)
    assert created["inputs"]["reference"] == "input/my riff take 1.wav", created["inputs"]
    assert (manager.ws.job_dir(job_id) / "input" / "my riff take 1.wav").exists()
    print("  absolute input ingested into the job; manifest path stays relative")

    deadline = time.time() + 120
    while time.time() < deadline:
        m = client.get(f"/jobs/{job_id}").json()
        if m["status"] in ("done", "failed"):
            break
        time.sleep(0.05)
    assert m["status"] == "done", m
    print("  job ran to done")

    # export gives the ReaScript absolute paths it can hand to InsertMedia
    exp = client.post(f"/jobs/{job_id}/export").json()
    assert exp["project_error"] is None, exp["project_error"]
    wavs = [p for p in exp["copied"] if p.lower().endswith(".wav")]
    assert wavs, exp
    for p in wavs:
        assert Path(p).is_absolute() and Path(p).exists(), p
    print(f"  export returned {len(wavs)} absolute wav path(s)")

    assert exp["project"] and Path(exp["project"]).exists()
    rpp = Path(exp["project"]).read_text("utf-8")
    assert "<REAPER_PROJECT" in rpp and "00_bed" in rpp
    print("  a .RPP landed in the exchange folder alongside them")

    # the ReaScript's own regex must find those paths in the raw JSON
    import json as _json
    raw = _json.dumps(exp)
    import re
    found = re.findall(r'"([^"]-*?\.[Ww][Aa][Vv])"'.replace("-*?", "*?"), raw)
    assert any(Path(f.replace("\\\\", "\\")).exists() for f in found), found
    print("  paths are recoverable from the raw JSON the Lua side parses")

    # a bogus absolute path must not be silently swallowed
    bad = client.post("/jobs", json={
        "inputs": {"reference": str(_tmp / "does_not_exist.wav")},
        "steps": [{"op": "bed", "params": {}}],
    }).json()
    assert bad["inputs"]["reference"].endswith("does_not_exist.wav")
    assert not (manager.ws.job_dir(bad["job_id"]) / "input" / "does_not_exist.wav").exists()
    print("  a non-existent input is left as-is, not faked into the job")

    print("\nREAPER API PATH: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
