"""`separate` (Demucs) — SPEC §5 output contract and the §3.2 usage restriction.

**§3.2 governs this test.** Demucs exists for third-party *reference* material only: generating a
mix and splitting it compounds artifacts twice (diffusion smears transients, separation then adds
bleed and phase error), which is the whole reason `stemgen` generates parts natively. So this
test runs on a synthesized multi-element mix — neutral material that is neither the user's own
recording nor anyone's copyrighted track. It verifies the contract and the plumbing.

Judging separation *quality* needs real music, which is the user's to supply and, by §3.2, must
be third-party. That part is deliberately not automated.

First run downloads the htdemucs_ft weights (~300 MB).

    conda run -p ./env python scripts/stage3_separate_test.py
"""
from __future__ import annotations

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
EXPECTED_STEMS = {"vocals", "drums", "bass", "other"}


def make_mix(path: Path, seconds: float = 6.0) -> Path:
    """A crude four-element mix: sub bass, a mid pad, a bright tone, and a click pulse.
    Not music — enough structure for Demucs to run and emit its four stems."""
    expr_click = "sin(2*PI*1600*t)*lt(mod(t\\,0.5)\\,0.02)"
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"sine=frequency=55:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=880:duration={seconds}",
         "-f", "lavfi", "-i", f"aevalsrc={expr_click}:s=44100:d={seconds}",
         "-filter_complex",
         "[0]volume=0.5[a];[1]volume=0.3[b];[2]volume=0.2[c];[3]volume=0.4[d];"
         "[a][b][c][d]amix=inputs=4:normalize=0[m]",
         "-map", "[m]", "-ar", "44100", "-ac", "2", str(path)],
        check=True, capture_output=True,
    )
    return path


def main() -> int:
    if not FFMPEG:
        sys.exit("ffmpeg not on PATH")
    tmp = Path(tempfile.mkdtemp(prefix="so_sep_"))
    cfg["paths"]["daw_exchange"] = str(tmp / "exchange")

    # named as reference material, which is the only thing §3.2 permits here
    mix = make_mix(tmp / "third_party_reference.wav")
    print(f"  synthesized reference mix: {mix.stat().st_size} bytes")

    manifest = manager.ws.create_job(JobRequest(
        inputs={"reference": str(mix)},
        # segment bounds VRAM by chunking; at 8 GB this is the knob that prevents OOM
        steps=[{"op": "separate", "params": {"segment": 7}}],
    ))
    manager._queue.put(("job", manifest.job_id))

    deadline = time.time() + 2400   # first run downloads ~300 MB of weights
    while time.time() < deadline:
        m = manager.ws.load(manifest.job_id)
        if m.status in ("done", "failed"):
            break
        time.sleep(2.0)
    else:
        raise TimeoutError("separate did not finish")

    take = m.steps[0].takes[0]
    log_path = manager.ws.job_dir(m.job_id) / take.log
    if m.status != "done":
        print(log_path.read_text("utf-8", "replace")[-2000:])
        sys.exit(f"separate failed with exit {take.exit_code}")

    stems = {Path(o).stem for o in take.outputs if o.endswith(".wav")}
    assert EXPECTED_STEMS <= stems, f"SPEC 5 requires {EXPECTED_STEMS}, got {stems}"
    for o in (o for o in take.outputs if o.endswith(".wav")):
        assert (manager.ws.job_dir(m.job_id) / o).stat().st_size > 1000, o
    print(f"  produced {len(stems)} stems: {sorted(stems)}")
    print(f"  vram peak: {take.vram_peak_mb} MB")

    # §3.2 must be stated in the log of every run, so it survives being read months later
    log = log_path.read_text("utf-8", "replace")
    assert "THIRD-PARTY" in log.upper(), "the §3.2 restriction must be recorded in the log"
    assert "htdemucs_ft" in log, "SPEC Stage 3 pins htdemucs_ft"
    print("  log records the 3.2 third-party-only restriction and the htdemucs_ft model")

    print("\nSTAGE 3 (separate): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
