"""Types shared by every adapter.

Kept out of `base.py` on purpose: `base.py` both defines shared types *and* imports the
concrete adapters to register them, so an adapter importing its types from there closes an
import cycle. Adapters import from this module instead.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class StepContext:
    op: str
    params: dict
    job_dir: Path
    take_dir: Path                 # output/<slug>/take_NN (absolute)
    inputs: dict[str, Path]        # resolved input file paths (reference, upstream take)
    log_file: Path
    timeout_sec: int | None = None
