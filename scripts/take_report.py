"""Plain-language verdict on a generated take: is it usable, and if not, what to change?

Exists because "the result sounds strange" is hard to act on. The measurements that answer it
already exist — tempo, grid alignment, loudness, silence — they were just buried in a console.
This turns them into statements a person can act on.

The one number that needs context: **jitter**. A perfect, mechanically rendered MIDI file
measured 16 ms RMS here, so that is the onset detector's own noise floor, not the audio's error.
Anything near it is as tight as a machine; roughly double it is audibly loose. Judging jitter
without that baseline would condemn flawless takes.

    conda run -p ./tools/basicpitch/env python scripts/take_report.py <audio> <bpm>
"""
from __future__ import annotations

import argparse
import sys

# Measured on a mechanically perfect render: the detector's own error, not the audio's.
NOISE_FLOOR_MS = 16.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("bpm", type=float)
    ap.add_argument("--div", type=int, default=4)
    args = ap.parse_args()

    import librosa
    import numpy as np

    y, sr = librosa.load(args.audio, sr=None, mono=True)
    dur = len(y) / sr if sr else 0.0
    verdicts: list[str] = []
    facts: list[str] = []

    facts.append(f"length      : {dur:.2f}s")
    if dur < 10.0:
        verdicts.append(
            f"TOO SHORT — {dur:.1f}s. ACE-Step supports 10-600s and returns truncated, "
            "off-target audio below that. This is the single most common cause of a bad take.")

    # Silence: a take that stops a third of the way through is the classic sub-minimum symptom.
    rms = librosa.feature.rms(y=y, frame_length=2048, hop_length=512)[0]
    loud = rms > (rms.max() * 0.02) if rms.max() > 0 else rms > 0
    if loud.any():
        last = np.nonzero(loud)[0][-1] * 512 / sr
        covered = last / dur if dur else 0
        facts.append(f"content ends: {last:.2f}s ({covered * 100:.0f}% of the file)")
        if covered < 0.9:
            verdicts.append(
                f"TRUNCATED — audio stops at {last:.1f}s of {dur:.1f}s. Usually means the "
                "request was shorter than the model supports, or generation gave up early.")
    else:
        verdicts.append("SILENT — no audible content at all.")

    onsets = librosa.onset.onset_detect(y=y, sr=sr, units="time", backtrack=True)
    if len(onsets) >= 4:
        step = 60.0 / args.bpm / args.div
        dev = onsets - np.round(onsets / step) * step

        # Unwrap before fitting. Deviation is measured against the *nearest* grid slot, so once
        # a take slips past half a slot the value jumps to the other side and a linear fit over
        # the wrapped values averages to nothing. That is exactly how a track running 2.3% slow
        # — losing a sixteenth every two seconds — was reported here as "no meaningful drift".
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

        slope, intercept = np.polyfit(onsets, dev, 1)
        resid = dev - (slope * onsets + intercept)
        jitter_ms = float(np.sqrt(np.mean(resid ** 2)) * 1000)
        drift_ms = float(slope * (onsets[-1] - onsets[0]) * 1000)
        implied = args.bpm / (1.0 + slope)

        facts.append(f"tempo       : {implied:.2f} bpm (asked {args.bpm:g})")
        facts.append(f"offset      : {intercept * 1000:+.0f} ms")
        facts.append(f"drift       : {drift_ms:+.0f} ms over the take")
        facts.append(f"jitter      : {jitter_ms:.0f} ms  (noise floor is ~{NOISE_FLOOR_MS:.0f} ms)")

        if abs(implied - args.bpm) / args.bpm > 0.03:
            verdicts.append(
                f"WRONG TEMPO — plays at {implied:.1f} rather than {args.bpm:g}. Check that the "
                "tempo reached the model, or that the estimator is not reading a half/double.")
        # Judged in musical units, not milliseconds: "loses a sixteenth every two seconds" says
        # whether a take is usable on a grid; "+5600 ms" does not.
        slip_per_sec_ms = abs(slope) * 1000
        if slip_per_sec_ms > 1.0:
            slot_ms = step * 1000
            secs_per_slot = slot_ms / slip_per_sec_ms
            verdicts.append(
                f"WRONG TEMPO, ACCUMULATING — slips {slip_per_sec_ms:.0f} ms every second, i.e. "
                f"a whole 1/{args.div * 4} note every {secs_per_slot:.0f}s "
                f"({abs(drift_ms) / 1000:.1f}s across this take). It plays at ~{implied:.1f} bpm, "
                f"not {args.bpm:g}. Nothing in the DAW fixes this short of time-stretching — "
                "regenerate, or stretch the take to the project tempo.")
        if abs(intercept * 1000) > 25:
            verdicts.append(
                f"LATE/EARLY by {intercept * 1000:+.0f} ms, but consistently — nudge the item "
                "once and it lines up.")
        if jitter_ms > NOISE_FLOOR_MS * 1.8:
            verdicts.append(
                f"LOOSE TIMING — {jitter_ms:.0f} ms of jitter against a ~{NOISE_FLOOR_MS:.0f} ms "
                "floor. Individual hits do not land on the grid. More instructions will NOT fix "
                "this: SPEC §8.2 says diffusion smears transients. Generate several variants and "
                "keep the tightest, or transcribe it and replay through a sampler.")
        elif jitter_ms <= NOISE_FLOOR_MS * 1.2:
            verdicts.append(
                f"TIGHT — {jitter_ms:.0f} ms jitter is at the measurement floor, i.e. as precise "
                "as a mechanical render. Keep this one.")
    else:
        facts.append(f"onsets      : only {len(onsets)} — too few to judge timing")

    print("\n".join(facts))
    print()
    if verdicts:
        for v in verdicts:
            print(f"* {v}")
    else:
        print("* Nothing measurably wrong. If it still sounds off, that is timbre or musical "
              "content, which no measurement here can judge.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
