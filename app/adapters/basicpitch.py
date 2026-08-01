"""basic-pitch adapter — serves op `transcribe` (audio stem -> MIDI).

CLI verified against basic-pitch 0.4.0 (Stage 3):

    basic-pitch <output_dir> <audio> --save-midi

Observed behaviour that shapes this adapter:
- the `basic-pitch` console script is the entrypoint; `python -m basic_pitch` does not exist
- <output_dir> must already exist — basic-pitch refuses to create it (the take dir does)
- the MIDI is named "<input_stem>_basic_pitch.mid"
- backend is onnxruntime; the TensorFlow/CoreML/TFLite warnings on startup are harmless

SPEC §8.1: transcription requires a *stem*, not a mix — a mix produces unusable MIDI. We
cannot inspect the audio from here (no audio libs in the orchestrator, SPEC §3.1), so we
warn on the strongest available signal: the file name.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ..runners.base import CommandSpec
from .context import StepContext

ROOT = Path(__file__).resolve().parents[2]
RETEMPO = ROOT / "scripts" / "retempo_midi.py"

# names that suggest a full mix rather than an isolated stem (SPEC §8.1)
_MIX_HINTS = re.compile(r"(^|[_\-\s])(mix|master|full|song|track|reference|riff)([_\-\s]|\.|$)", re.I)


def looks_like_a_mix(path: Path) -> bool:
    return bool(_MIX_HINTS.search(path.name))


class BasicPitchAdapter:
    op = "transcribe"
    tool = "basicpitch"

    def build(self, ctx: StepContext) -> CommandSpec:
        audio = ctx.inputs.get("source") or ctx.inputs.get("reference")
        if audio is None:
            raise ValueError("transcribe needs an input: params.source_step, or inputs.reference")

        warnings: list[str] = []
        if looks_like_a_mix(audio):
            # SPEC §8.1 — warn, do not block: the user may know better.
            warnings.append(
                f"[adapter] WARNING: {audio.name!r} looks like a mix, not a stem. "
                "basic-pitch on a full mix produces unusable MIDI (SPEC 8.1)."
            )

        ctx.take_dir.mkdir(parents=True, exist_ok=True)  # basic-pitch will not create it
        argv = [str(ctx.take_dir), str(audio), "--save-midi"]
        return CommandSpec(
            argv=argv,
            output_dir=ctx.take_dir,
            tool=self.tool,
            timeout_sec=ctx.timeout_sec,
            preamble=warnings,
            # basic-pitch 0.4.0 catches its own exceptions and exits 0 having written
            # nothing (observed Stage 3) — so success is judged by the MIDI, not the code.
            expect_outputs="*.mid",
        )

    def finalize(self, ctx: StepContext, outputs: list[Path]) -> None:
        """Stamp the real tempo onto the MIDI.

        basic-pitch hardcodes 120 bpm into every file it writes. Against a 128 bpm project that
        is a 6.25% error that accumulates — about half a second across an 8 s take — and the
        notes visibly drift off the bar grid, which is exactly what SPEC §9 forbids. Note times
        in seconds are already right; only the tempo claim is wrong.

        Without a known tempo we leave the file alone rather than guess.
        """
        bpm = ctx.params.get("bpm")
        if not bpm:
            return
        for midi in [p for p in outputs if p.suffix.lower() == ".mid"]:
            subprocess.run(
                [self._python(), str(RETEMPO), str(midi), str(float(bpm))],
                check=True, capture_output=True, timeout=120,
            )

    @staticmethod
    def _python() -> str:
        """pretty_midi lives in this tool's env, not the orchestrator's (SPEC §3.1)."""
        env = ROOT / "tools" / "basicpitch" / "env"
        exe = env / "python.exe"
        return str(exe if exe.exists() else env / "bin" / "python")
