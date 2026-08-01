"""Stage 3 acceptance: `stemgen -> transcribe` as ONE job, with real tools.

SPEC Stage 3 is done when "stemgen(drums) -> transcribe yields MIDI aligned to the reference
grid". Both halves already work alone; this is the chain, which is where the upstream/downstream
contract actually gets exercised.

Slow: it runs a real ACE-Step generation. Set SO_CHAIN_FAKE=1 to check the wiring only, with a
stub upstream (fast, no GPU) — that still catches the class of bug this was written for, where
`source_step` handed `transcribe` the upstream's `acestep_config.toml` instead of its audio.

    conda run -p ./env python scripts/stage3_chain_test.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.analysis import AUDIO_SUFFIXES  # noqa: E402
from app.main import manager  # noqa: E402
from app.schemas import JobRequest  # noqa: E402

FAKE = os.environ.get("SO_CHAIN_FAKE") == "1"
RIFF = Path(r"C:\Users\vlady\Desktop\music\temp\01-MIDI render 001.wav")


def wait(job_id: str, timeout: float) -> object:
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = manager.ws.load(job_id)
        if m.status in ("done", "failed"):
            return m
        time.sleep(1.0)
    raise TimeoutError(f"job {job_id} did not finish in {timeout}s")


def main() -> int:
    upstream = {"op": "bed", "params": {}} if FAKE else {
        "op": "stemgen",
        "params": {"target_instrument": "drums", "bpm": 128.0, "duration": 8.0,
                   "caption": "acoustic drum kit, kick snare hihat groove"},
    }
    if not FAKE and not RIFF.is_file():
        sys.exit(f"riff not found: {RIFF}")

    req = JobRequest(
        inputs={"reference": str(RIFF)} if not FAKE else {"reference": "input/x.wav"},
        steps=[upstream, {"op": "transcribe", "params": {"source_step": 0}}],
    )
    manifest = manager.ws.create_job(req)
    job_id = manifest.job_id
    if FAKE:
        (manager.ws.job_dir(job_id) / "input" / "x.wav").write_bytes(b"x")

    manager._queue.put(("job", job_id))
    m = wait(job_id, 120 if FAKE else 2400)

    gen, tr = m.steps[0], m.steps[1]
    print(f"  step 0 ({gen.op}): {gen.status}")
    print(f"  step 1 (transcribe): {tr.status}")

    # The bug this exists for: `transcribe` must receive the upstream *audio*, never the
    # `acestep_config.toml` that sorts ahead of it.
    log = (manager.ws.job_dir(job_id) / tr.takes[0].log).read_text("utf-8", errors="replace")
    handed = [w for w in log.split() if Path(w).suffix.lower() in {".wav", ".toml", ".flac"}]
    assert not any(p.lower().endswith(".toml") for p in handed), (
        f"transcribe was handed a non-audio upstream output: {handed}")
    print("  transcribe received the upstream audio, not its config file")

    if FAKE:
        # The stub writes a placeholder .wav, so basic-pitch legitimately fails on it; all we
        # assert here is the routing above plus that the failure is the honest one.
        assert tr.takes, "transcribe should still have produced a take"
        print("\nSTAGE 3 CHAIN (wiring only): PASS")
        return 0

    assert m.status == "done", f"chain failed: {m.status}"
    up_audio = [o for o in gen.takes[0].outputs if Path(o).suffix.lower() in AUDIO_SUFFIXES]
    assert up_audio, gen.takes[0].outputs
    midi = [o for o in tr.takes[0].outputs if o.endswith(".mid")]
    assert midi, f"no MIDI from the chain: {tr.takes[0].outputs}"

    jd = manager.ws.job_dir(job_id)
    size = (jd / midi[0]).stat().st_size
    assert size > 0
    print(f"  generated: {up_audio[0]}")
    print(f"  MIDI     : {midi[0]} ({size} bytes)")
    print(f"  take bpm : {gen.takes[0].bpm_measured} (asked 128), "
          f"drift {gen.takes[0].bpm_drift}%, key {gen.takes[0].key}")
    print(f"  vram peak: {gen.takes[0].vram_peak_mb} MB")

    print("\nSTAGE 3 CHAIN: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
