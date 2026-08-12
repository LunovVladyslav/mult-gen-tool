"""Measure how well rendered AUDIO sits on a tempo grid.

Answers the only question that matters for DAW work: can a generated stem be dropped onto a
128 bpm timeline and line up? That is not the same as "is its average tempo 128" — a take can
have the right tempo and still be late, or start right and slide.

Separates the two failure modes, because their remedies differ completely:

  * **constant offset** — everything is late/early by a fixed amount. Nudge the item once in the
    DAW and it is fixed.
  * **drift** — the error grows with time (SPEC §11: "diffusion output drifts off the click").
    Nothing in the DAW fixes this short of time-stretching; the take is unusable for grid work.

Measured from onsets in the audio itself, not from transcribed MIDI, so basic-pitch's own
detection error is not folded into the answer.

    conda run -p ./tools/basicpitch/env python scripts/grid_alignment.py <audio> <bpm> [--div 4]
"""
from __future__ import annotations

import argparse
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("bpm", type=float)
    ap.add_argument("--div", type=int, default=4, help="grid subdivisions per beat (4 = 1/16)")
    args = ap.parse_args()

    import librosa
    import numpy as np

    y, sr = librosa.load(args.audio, sr=None, mono=True)
    onsets = librosa.onset.onset_detect(y=y, sr=sr, units="time", backtrack=True)
    if len(onsets) < 4:
        print(f"only {len(onsets)} onsets detected — too few to judge alignment")
        return 0

    step = 60.0 / args.bpm / args.div          # seconds per grid position
    idx = np.round(onsets / step)              # nearest grid slot for each onset
    dev = onsets - idx * step                  # signed: + = late, - = early

    # Unwrap, or steady drift disappears. Deviation is relative to the *nearest* slot, so once a
    # take slips past half a slot it wraps to the other side; fitting the wrapped values averages
    # real drift to zero and misreports it as jitter. A track running 2.3% slow was reported here
    # as having "no meaningful drift" until this was added.
    half = step / 2
    unwrapped, offset = [], 0.0
    for i, d in enumerate(dev):
        if i:
            jump = d - dev[i - 1]
            if jump < -half:
                offset += step
            elif jump > half:
                offset -= step
        unwrapped.append(d + offset)
    dev = np.array(unwrapped)

    # Split the error into a fixed part and a growing part.
    slope, intercept = np.polyfit(onsets, dev, 1)
    residual = dev - (slope * onsets + intercept)

    total_drift_ms = slope * (onsets[-1] - onsets[0]) * 1000
    implied_bpm = args.bpm / (1.0 + slope)     # a positive slope means the take runs slow

    print(f"file            : {args.audio.split(chr(92))[-1]}")
    print(f"onsets          : {len(onsets)} over {onsets[-1] - onsets[0]:.2f}s")
    print(f"grid            : {args.bpm:g} bpm, 1/{args.div * 4} ({step * 1000:.1f} ms per slot)")
    print(f"constant offset : {intercept * 1000:+.1f} ms   (nudge the item to remove)")
    print(f"drift           : {slope * 1000:+.2f} ms per second"
          f"  -> {total_drift_ms:+.0f} ms across the take")
    print(f"implied tempo   : {implied_bpm:.2f} bpm")
    print(f"jitter (RMS)    : {np.sqrt(np.mean(residual ** 2)) * 1000:.1f} ms"
          f"  ({np.sqrt(np.mean(residual ** 2)) / step * 100:.0f}% of a slot)")

    verdict = []
    if abs(total_drift_ms) > 50:
        verdict.append(f"DRIFTS {total_drift_ms:+.0f} ms — not usable on a fixed grid")
    else:
        verdict.append("no meaningful drift")
    if abs(intercept * 1000) > 15:
        verdict.append(f"offset {intercept * 1000:+.0f} ms — fixable by nudging")
    print("verdict         : " + "; ".join(verdict))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
