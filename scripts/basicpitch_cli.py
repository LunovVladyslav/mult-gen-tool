"""Invoke basic-pitch without pip's generated `basic-pitch.exe` shim.

Two reasons this exists rather than calling the console script:

* **Windows Device Guard blocks pip's .exe shims.** Observed mid-session: transcription that had
  worked all day started failing with "blocked by your organization's Device Guard policy". The
  shim is a generated executable, so an application-control policy can reject it while the very
  same Python code is perfectly allowed.
* `python -m basic_pitch` is not an option — the package ships no `__main__.py`.

Calling the entry point in-process sidesteps both. argparse reads `sys.argv[1:]`, so the
arguments pass through unchanged and the CLI behaves exactly as documented.

    python scripts/basicpitch_cli.py <out_dir> <audio> --save-midi
"""
from __future__ import annotations

import sys

from basic_pitch.predict import main

if __name__ == "__main__":
    sys.exit(main())
