"""Adapter interface + Stage 2 stubs.

An adapter builds a `CommandSpec` and maps file paths — no audio logic, no branch on
execution location (SPEC §3.1, §7). Operations map to adapters many-to-one (SPEC §5).

Stage 2 uses a single generic `StubAdapter` per op: it emits a *real* (trivial)
subprocess that writes placeholder files into the take dir, so the whole execution +
takes + manifest path is exercised through `LocalRunner` with no ML dependency. Stage 3
replaces these with real per-tool adapters (acestep.py, rvc.py, ...), still returning a
`CommandSpec`.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Protocol

from ..runners.base import CommandSpec
from .context import StepContext  # re-exported: callers may keep importing it from here


# op -> expected output filenames (SPEC §5 output column)
_OUTPUTS: dict[str, Callable[[dict], list[str]]] = {
    "stemgen": lambda p: [f"{p.get('target_instrument', 'stem')}.wav"],
    "arrange": lambda p: ["arrangement.wav"],
    "voice": lambda p: ["voice_converted.wav"],
    "transcribe": lambda p: [f"{p.get('name', 'transcription')}.mid"],
    "separate": lambda p: ["vocals.wav", "drums.wav", "bass.wav", "other.wav"],
    "extract": lambda p: [f"{p.get('target_instrument', 'stem')}.wav"],
    "bed": lambda p: ["bed.wav"],
    "longform": lambda p: ["longform.wav"],
    "master": lambda p: ["master.wav"],
    "visualize": lambda p: ["video.mp4"],
    "visualize_long": lambda p: ["video.mp4"],
    "train_lora": lambda p: ["lora.safetensors"],
}


def expected_outputs(op: str, params: dict) -> list[str]:
    return _OUTPUTS.get(op, lambda p: ["output.bin"])(params)


class Adapter(Protocol):
    op: str

    def build(self, ctx: StepContext) -> CommandSpec: ...

    # Optional. Called after a successful run, before the take is recorded, so an adapter can
    # reconcile whatever the tool wrote with the names SPEC §5 promises (ACE-Step, for one,
    # names its output with a UUID). Keeps tool-specific naming out of jobs.py.
    def finalize(self, ctx: StepContext, outputs: list[Path]) -> None: ...


# writer run by the stub subprocess: argv = [python, -c, CODE, take_dir, name1, name2, ...]
_STUB_WRITER = (
    "import sys, pathlib\n"
    "d = pathlib.Path(sys.argv[1])\n"
    "for name in sys.argv[2:]:\n"
    "    p = d / name\n"
    "    p.parent.mkdir(parents=True, exist_ok=True)\n"
    "    p.write_bytes(b'STUB ' + name.encode())\n"
    "    print('wrote', p)\n"
)


class StubAdapter:
    def __init__(self, op: str):
        self.op = op

    def build(self, ctx: StepContext) -> CommandSpec:
        names = expected_outputs(ctx.op, ctx.params)
        argv = [sys.executable, "-c", _STUB_WRITER, str(ctx.take_dir), *names]
        return CommandSpec(argv=argv, output_dir=ctx.take_dir, timeout_sec=ctx.timeout_sec)


_REGISTRY: dict[str, Adapter] = {op: StubAdapter(op) for op in _OUTPUTS}


def _register_real_adapters() -> None:
    """Stage 3 replaces stubs one at a time, as each tool's env and CLI are verified.
    Ops with no real adapter yet keep their stub, so the pipeline stays runnable."""
    from .basicpitch import BasicPitchAdapter
    from .demucs import DemucsAdapter
    from .matchering import MatcheringAdapter
    from .rvc import RvcAdapter
    from .video import VideoAdapter

    for adapter in (BasicPitchAdapter(), DemucsAdapter(), MatcheringAdapter(), RvcAdapter(),
                    VideoAdapter("visualize"), VideoAdapter("visualize_long")):
        _REGISTRY[adapter.op] = adapter

    # acestep is doctor-green (Python 3.11, torch 2.7.1+cu128 verified on sm_120), so stemgen
    # and arrange now go to the real ACE-Step 1.5 CLI. Checkpoints are fetched separately by
    # scripts/acestep_fetch_models.py — a several-GB download does not belong inside a step
    # that has a timeout.
    from .acestep import AceStepAdapter

    # One adapter, several ops (SPEC §5): they differ only by task type and checkpoint.
    for op in ("stemgen", "arrange", "extract"):
        _REGISTRY[op] = AceStepAdapter(op)


_register_real_adapters()

# ops still served by stubs (Stage 3 remaining): stemgen, arrange (acestep env not built),
# voice (rvc env not built), bed, longform, master, visualize, visualize_long, train_lora.
STUBBED_OPS = {op for op, a in _REGISTRY.items() if isinstance(a, StubAdapter)}


def get_adapter(op: str) -> Adapter:
    if op not in _REGISTRY:
        raise KeyError(f"no adapter registered for op {op!r}")
    return _REGISTRY[op]
