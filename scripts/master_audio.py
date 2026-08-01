"""Master a track: optional reference matching, then a real loudness target.

Serves the `master` op (SPEC §5: "audio + reference (opt.) -> master.wav", LUFS is a parameter).

Two tools, because neither covers the contract alone:

* **matchering** is *reference-based* — it matches a target to a reference's spectral and dynamic
  character. Its API requires a reference, so it cannot serve the no-reference case at all, and
  it leaves loudness wherever the reference sat.
* **ffmpeg `loudnorm`** hits an explicit integrated-LUFS target (EBU R128), which is what §8.4
  actually demands: -14 LUFS for normal tracks because YouTube attenuates louder masters without
  any gain in perceived loudness, -18..-20 for ambient.

So: reference matching first (when given), loudness target last — the order matters, since
matchering would otherwise undo the normalisation.

`loudnorm` runs in **two passes**. One pass is a linear estimate and routinely misses the target
by a dB or more; measuring first and feeding those values back is what makes the number real.

Runs in the matchering env (SPEC §3.1 — the orchestrator imports no audio libraries).

    python scripts/master_audio.py --target in.wav --out master.wav [--reference ref.wav]
                                   [--lufs -14] [--tp -1.0] [--lra 11]
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        sys.exit("ffmpeg not on PATH — required for the loudness target (SPEC 8.4)")
    return exe


def measure_loudness(src: Path, lufs: float, tp: float, lra: float) -> dict:
    """Pass 1: ask loudnorm what the input actually measures."""
    out = subprocess.run(
        [ffmpeg(), "-hide_banner", "-nostats", "-i", str(src),
         "-af", f"loudnorm=I={lufs}:TP={tp}:LRA={lra}:print_format=json",
         "-f", "null", "-"],
        capture_output=True, text=True,
    )
    blob = out.stderr[out.stderr.rfind("{"):out.stderr.rfind("}") + 1]
    try:
        return json.loads(blob)
    except ValueError:
        sys.exit(f"could not read loudnorm measurements:\n{out.stderr[-800:]}")


def normalise(src: Path, dst: Path, lufs: float, tp: float, lra: float) -> dict:
    m = measure_loudness(src, lufs, tp, lra)
    af = (
        f"loudnorm=I={lufs}:TP={tp}:LRA={lra}"
        f":measured_I={m['input_i']}:measured_TP={m['input_tp']}"
        f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
        f":offset={m['target_offset']}:linear=true:print_format=summary"
    )
    subprocess.run(
        [ffmpeg(), "-hide_banner", "-nostats", "-y", "-i", str(src),
         "-af", af, "-ar", "48000", "-c:a", "pcm_s24le", str(dst)],
        check=True, capture_output=True, text=True,
    )
    return m


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--reference")
    ap.add_argument("--lufs", type=float, default=-14.0)  # SPEC §8.4 default
    ap.add_argument("--tp", type=float, default=-1.0)     # true peak ceiling
    ap.add_argument("--lra", type=float, default=11.0)
    args = ap.parse_args()

    target, out = Path(args.target), Path(args.out)
    if not target.is_file():
        sys.exit(f"target not found: {target}")
    out.parent.mkdir(parents=True, exist_ok=True)

    stage = target
    tmpdir = Path(tempfile.mkdtemp(prefix="so_master_"))

    if args.reference:
        ref = Path(args.reference)
        if not ref.is_file():
            sys.exit(f"reference not found: {ref}")
        import matchering as mg

        mg.log(warning_handler=lambda m: print(f"[matchering] {m}"))
        matched = tmpdir / "matched.wav"
        mg.process(
            target=str(target),
            reference=str(ref),
            results=[mg.pcm24(str(matched))],
        )
        print(f"matchering: matched to {ref.name}")
        stage = matched
    else:
        print("no reference given — loudness normalisation only (SPEC 5 allows this)")

    m = normalise(stage, out, args.lufs, args.tp, args.lra)
    print(f"loudnorm: {float(m['input_i']):+.1f} LUFS -> target {args.lufs:g} LUFS "
          f"(TP ceiling {args.tp:g} dBTP)")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
