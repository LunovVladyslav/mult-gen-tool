"""Post-generation measurement (SPEC §6.2): duration_sec, bpm_measured, bpm_drift, key.

Uses ffmpeg to synthesize audio at a *known* tempo, so the measurement is checked against
ground truth rather than against itself.

    conda run -p ./env python scripts/stage3_analysis_test.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.analysis import analyze, bpm_drift_pct, octave_factor, primary_audio  # noqa: E402
from app.config import conda_exe, load_config  # noqa: E402


def click_track(path: Path, bpm: float, beats: int = 32) -> Path:
    """A metronome at a known tempo — unambiguous ground truth for tempo estimation."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg not on PATH")
    period = 60.0 / bpm
    total = period * beats
    # short 1 kHz blips on the beat: sine gated by a sawtooth threshold
    expr = f"sin(2*PI*1000*t)*lt(mod(t\\,{period})\\,0.03)"
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"aevalsrc={expr}:s=44100:d={total}",
         "-ac", "1", str(path)],
        check=True, capture_output=True,
    )
    return path


def main() -> int:
    cfg = load_config()
    tmp = Path(tempfile.mkdtemp(prefix="so_an_"))

    # --- drift maths, independent of any audio ---------------------------------
    # SPEC §6.2's own example: measured 128.4 against a requested 128 gives 0.31 (0.4/128)
    assert round(bpm_drift_pct(128.4, 128), 2) == 0.31, bpm_drift_pct(128.4, 128)
    assert bpm_drift_pct(128.0, 128) == 0.0
    assert bpm_drift_pct(None, 128) is None
    assert bpm_drift_pct(128.4, None) is None, "no requested tempo means nothing to drift from"
    print("  bpm_drift is percent deviation, and None when there is no target")

    # Octave errors are the estimator's, not the audio's. A real strings take generated at a
    # perfect 128 measured 63.92 (half time, no onsets to lock to); raw that reads as 50% drift
    # and §6.2 would condemn a flawless take.
    assert bpm_drift_pct(63.92, 128) == bpm_drift_pct(127.84, 128), "half time must fold"
    assert bpm_drift_pct(63.92, 128) < 0.2, bpm_drift_pct(63.92, 128)
    assert octave_factor(63.92, 128) == 2.0
    assert octave_factor(127.84, 128) == 1.0
    assert bpm_drift_pct(256.0, 128) == 0.0 and octave_factor(256.0, 128) == 0.5, "double time"
    # ...but genuine drift must still register, at any octave
    assert bpm_drift_pct(140.0, 128) > 9.0, "a truly wrong tempo must not be folded away"
    assert bpm_drift_pct(70.0, 128) > 8.0, "half of a wrong tempo is still wrong"
    print("  octave errors fold (x2, x0.5, x3); genuine drift still registers")

    # --- primary_audio picks one file, or refuses ------------------------------
    a, b = tmp / "one.wav", tmp / "two.wav"
    cfgt = tmp / "x.toml"
    for p in (a, b, cfgt):
        p.write_bytes(b"x")
    assert primary_audio([a, cfgt]) == a, "non-audio artefacts must be ignored"
    assert primary_audio([a, b]) is None, "ambiguous multi-audio output must not be guessed"
    assert primary_audio([cfgt]) is None
    print("  primary_audio ignores non-audio and refuses to guess between stems")

    # --- real measurement against a known tempo --------------------------------
    for bpm in (128.0, 90.0):
        wav = click_track(tmp / f"click_{int(bpm)}.wav", bpm)
        got = analyze(wav, cfg, conda_exe(cfg))
        assert not got.get("errors"), got
        assert got["duration_sec"] is not None
        measured = got["bpm_measured"]
        assert measured is not None, got
        drift = bpm_drift_pct(measured, bpm)
        assert drift is not None and drift < 2.0, (
            f"measured {measured} for a {bpm} bpm click — drift {drift}%")
        print(f"  {bpm:g} bpm click -> measured {measured} ({drift}% drift), "
              f"{got['duration_sec']:.2f}s, key={got['key']}")

    # --- float32 wav must still be analysed ------------------------------------
    # ACE-Step writes pcm_f32le. Gating analysis on stdlib `wave` (integer PCM only) silently
    # skipped every real take, so every generation came back with bpm_measured: null.
    from app.analysis import looks_like_wav, wav_duration_sec
    # A click, not a steady tone: a plain sine has no onsets, so a tempo of None there would be
    # correct and would prove nothing about whether the analysis ran.
    f32 = tmp / "float32.wav"
    period = 60.0 / 120.0
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"aevalsrc=sin(2*PI*1000*t)*lt(mod(t\\,{period})\\,0.03):s=44100:d=8",
         "-c:a", "pcm_f32le", "-ar", "48000", str(f32)],
        check=True, capture_output=True)
    assert looks_like_wav(f32), "float32 wav must be recognised as audio"
    assert wav_duration_sec(f32) is None, "stdlib wave cannot read float32 — that is expected"
    got = analyze(f32, cfg, conda_exe(cfg))
    assert not got.get("errors"), got
    assert got["duration_sec"] is not None, got
    assert got["bpm_measured"] is not None, f"float32 must reach the analyser: {got}"
    fake = tmp / "not_audio.wav"
    fake.write_bytes(b"STUB not audio")
    assert not looks_like_wav(fake)
    assert analyze(fake, cfg, conda_exe(cfg)).get("errors"), "a placeholder must be skipped"
    print("  float32 wav is analysed; a .wav-named placeholder is skipped without a subprocess")

    # --- a missing env must degrade, never raise -------------------------------
    broken = dict(cfg)
    broken["analysis"] = {"enabled": True, "env": "tools/does_not_exist/env"}
    out = analyze(tmp / "click_128.wav", broken, conda_exe(cfg))
    assert out.get("errors"), "a missing analysis env must report, not crash"
    off = analyze(tmp / "click_128.wav", {"analysis": {"enabled": False}}, conda_exe(cfg))
    assert off == {}, "disabled analysis returns nothing at all"
    print("  missing env reports an error; disabled analysis is a no-op")

    print("\nSTAGE 3 (analysis): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
