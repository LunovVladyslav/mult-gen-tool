"""Measure a rendered take: duration, tempo, key. Prints one JSON line.

Runs **inside a tool env** (librosa lives in the basicpitch env), never in the orchestrator —
SPEC §3.1 forbids the orchestrator importing audio/ML libraries, so this is a subprocess like
every other tool.

Fills the SPEC §6.2 fields that can only be known after generation:
  duration_sec, bpm_measured, key

    conda run -p ./tools/basicpitch/env python scripts/analyze_audio.py <audio>
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
import wave

# Krumhansl-Schmuckler profiles — the standard correlation approach to key estimation.
_MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MINOR = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
_NOTES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def duration_from_header(path: str) -> float | None:
    """Exact for PCM wav and needs nothing installed — worth trying before decoding."""
    with contextlib.suppress(Exception):
        with wave.open(path, "rb") as wf:
            rate = wf.getframerate()
            if rate:
                return wf.getnframes() / float(rate)
    return None


def _correlate(vec: list[float], profile: list[float]) -> float:
    n = len(vec)
    mv, mp = sum(vec) / n, sum(profile) / n
    num = sum((vec[i] - mv) * (profile[i] - mp) for i in range(n))
    den = (sum((vec[i] - mv) ** 2 for i in range(n)) ** 0.5
           * sum((profile[i] - mp) ** 2 for i in range(n)) ** 0.5)
    return num / den if den else 0.0


def estimate_key(chroma_mean: list[float]) -> str:
    """Best-correlating key. An *estimate*: reliable on tonal material, shakier on percussion
    or dense mixes. SPEC §8.5 uses it to avoid crossfading takes in clashing keys, so a wrong
    value is worse than a missing one — callers should treat it as advisory."""
    best, best_score = "unknown", -2.0
    for i in range(12):
        rotated = chroma_mean[i:] + chroma_mean[:i]
        for name, profile in (("major", _MAJOR), ("minor", _MINOR)):
            score = _correlate(rotated, profile)
            if score > best_score:
                best_score, best = score, f"{_NOTES[i]} {name}"
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    args = ap.parse_args()

    report: dict = {
        "duration_sec": duration_from_header(args.audio),
        "bpm_measured": None,
        "key": None,
        "errors": [],
    }

    try:
        import librosa  # noqa: E402
        import numpy as np  # noqa: E402

        y, sr = librosa.load(args.audio, sr=None, mono=True)
        if report["duration_sec"] is None:
            report["duration_sec"] = float(len(y) / sr) if sr else None

        # Tempo. librosa returns a 0-d/1-element array depending on version.
        tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
        tempo = float(np.atleast_1d(tempo)[0])
        report["bpm_measured"] = round(tempo, 2) if tempo > 0 else None

        chroma = librosa.feature.chroma_cqt(y=y, sr=sr)
        report["key"] = estimate_key([float(v) for v in chroma.mean(axis=1)])
    except Exception as exc:  # noqa: BLE001 — analysis must never be fatal
        report["errors"].append(f"{type(exc).__name__}: {exc}")

    sys.stdout.write(json.dumps(report) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
