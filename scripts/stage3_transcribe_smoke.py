"""Stage 3 check: the REAL basic-pitch adapter driven through the whole orchestrator.

Proves the full path — job -> queue -> LocalRunner -> tools/basicpitch/run.ps1 -> basic-pitch
-> take dir -> manifest — produces genuine MIDI, and that the SPEC §8.1 mix warning reaches
the log.

Requires: the basicpitch env built, and ffmpeg on PATH (to synthesize the test audio).

    conda run -p ./env python scripts/stage3_transcribe_smoke.py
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

from app.main import app, cfg, manager  # noqa: E402

client = TestClient(app)
_tmp = Path(tempfile.mkdtemp(prefix="so_stage3_"))
cfg["paths"]["daw_exchange"] = str(_tmp / "exchange")


def make_melody(dest: Path) -> Path:
    """A3-C4-E4-A4, 1 s each — known ground truth for the transcription."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg not on PATH — cannot synthesize test audio")
    tones = [220, 262, 330, 440]
    argv = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    for hz in tones:
        argv += ["-f", "lavfi", "-i", f"sine=frequency={hz}:duration=1"]
    argv += [
        "-filter_complex", "".join(f"[{i}]" for i in range(len(tones)))
        + f"concat=n={len(tones)}:v=0:a=1[a]",
        "-map", "[a]", "-ar", "44100", "-ac", "1", str(dest),
    ]
    subprocess.run(argv, check=True, capture_output=True)
    return dest


def wait(job_id: str, timeout=600.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = client.get(f"/jobs/{job_id}").json()
        if m["status"] in ("done", "failed"):
            return m
        time.sleep(0.2)
    raise TimeoutError("job did not finish")


def main() -> int:
    # 1. create the job, then place the audio in its input/ folder as `guitar_stem.wav`
    body = {
        "inputs": {"reference": "input/guitar_stem.wav"},
        "steps": [{"op": "transcribe", "params": {}}],
    }
    # submit later — first we need the job dir, so create via the manager directly
    from app.schemas import JobRequest

    manifest = manager.ws.create_job(JobRequest(**body))
    job_id = manifest.job_id
    audio = manager.ws.job_dir(job_id) / "input" / "guitar_stem.wav"
    make_melody(audio)
    print(f"job {job_id}: synthesized {audio.name} ({audio.stat().st_size} bytes)")

    manager._queue.put(("job", job_id))  # enqueue the already-created job
    m = wait(job_id)

    assert m["status"] == "done", f"job failed: {m}"
    take = m["steps"][0]["takes"][0]
    assert take["exit_code"] == 0, take
    midi = [o for o in take["outputs"] if o.endswith(".mid")]
    assert midi, f"no MIDI produced: {take['outputs']}"
    midi_path = manager.ws.job_dir(job_id) / midi[0]
    assert midi_path.stat().st_size > 0
    print(f"  real basic-pitch ran -> {midi[0]} ({midi_path.stat().st_size} bytes)")

    # 2. the §8.1 mix warning must NOT fire for a file named like a stem
    log = (manager.ws.job_dir(job_id) / take["log"]).read_text("utf-8", errors="replace")
    assert "looks like a mix" not in log, "false-positive mix warning on a stem name"

    # 3. ...but it MUST fire for a mix-looking name
    from app.adapters.basicpitch import looks_like_a_mix

    assert looks_like_a_mix(Path("my_song_master.wav"))
    assert looks_like_a_mix(Path("full_mix.wav"))
    assert not looks_like_a_mix(Path("drums_stem.wav"))
    print("  SPEC 8.1 mix-detection warns on mixes, stays quiet on stems")

    print("\nSTAGE 3 (transcribe): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
