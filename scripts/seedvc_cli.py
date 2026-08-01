"""Invoke seed-vc's v1 inference without pip's generated `.exe` shim.

Same reasoning as `basicpitch_cli.py`: Windows Device Guard blocks pip's generated console
executables (it blocked `basic-pitch.exe` mid-session), and calling the entry point through
python sidesteps the whole class of problem.

**v1, deliberately, not v2.** v1 is the singing path — it exposes `--f0-condition`,
`--auto-f0-adjust` and `--semi-tone-shift`. v2 drops those in favour of speech-oriented options
(`--anonymization-only`, intelligibility weighting), which is the wrong tool for converting a
sung take.

    python scripts/seedvc_cli.py --source in.wav --target voice_ref.wav --output out_dir ...
"""
from __future__ import annotations

import sys

from seed_vc._entry import infer_v1

if __name__ == "__main__":
    sys.exit(infer_v1())
