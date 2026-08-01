"""Rewrite a MIDI file's tempo without moving its notes in time.

basic-pitch writes every MIDI at a hardcoded **120 bpm**, whatever the audio's real tempo. Drop
that into a 128 bpm project and the notes are read against the wrong grid, so the error grows
with time — 6.25% here, roughly half a second by the end of an 8 s take. That is precisely the
misalignment SPEC §9 rules out ("MIDI aligned to the reference grid").

The fix is not to shift notes: their absolute times in *seconds* are already correct, because
they were detected from the audio. What is wrong is the tempo the file claims. So we re-emit the
same notes, in seconds, into a file whose tempo is the real one — the note positions in seconds
are preserved exactly and the bar grid now lines up.

Runs in a tool env (pretty_midi lives in the basicpitch env), never in the orchestrator (§3.1).

    python scripts/retempo_midi.py <midi> <bpm> [out]
"""
from __future__ import annotations

import argparse
import shutil
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("midi")
    ap.add_argument("bpm", type=float)
    ap.add_argument("out", nargs="?")
    args = ap.parse_args()
    out = args.out or args.midi

    if args.bpm <= 0:
        sys.exit(f"bpm must be positive, got {args.bpm}")

    import pretty_midi  # noqa: E402

    src = pretty_midi.PrettyMIDI(args.midi)
    dst = pretty_midi.PrettyMIDI(initial_tempo=args.bpm)

    moved = 0
    for inst in src.instruments:
        new_inst = pretty_midi.Instrument(
            program=inst.program, is_drum=inst.is_drum, name=inst.name)
        for n in inst.notes:
            # times stay in seconds; pretty_midi converts to ticks using the NEW tempo
            new_inst.notes.append(pretty_midi.Note(
                velocity=n.velocity, pitch=n.pitch, start=n.start, end=n.end))
            moved += 1
        for b in inst.pitch_bends:
            new_inst.pitch_bends.append(pretty_midi.PitchBend(pitch=b.pitch, time=b.time))
        dst.instruments.append(new_inst)

    if not moved:
        # Nothing to re-time; leave the original untouched rather than emit an empty file.
        if out != args.midi:
            shutil.copy2(args.midi, out)
        print(f"no notes; left as-is: {args.midi}")
        return 0

    dst.write(out)
    print(f"retempoed {moved} notes to {args.bpm:g} bpm -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
