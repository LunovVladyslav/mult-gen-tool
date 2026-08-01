"""Mastering adapter — serves op `master` (SPEC §5).

Two tools behind one op, because neither satisfies the contract alone:
* matchering matches a **reference**, and its API *requires* one — so it cannot serve the
  reference-less case §5 explicitly allows.
* ffmpeg `loudnorm` hits an explicit **LUFS target**, which is what §8.4 demands and what
  matchering does not do.

`scripts/master_audio.py` runs both in the right order inside the matchering env. This adapter
only decides the arguments.

SPEC §8.4 — loudness is a parameter, not a constant:
  * **-14 LUFS** for normal tracks. Louder masters are simply attenuated by YouTube, so the
    extra level buys nothing and costs dynamics.
  * **-18 to -20 LUFS** for ambient and sleep material.
Both defaults live in `config.toml` (`[master] default_lufs`, `ambient_lufs`).
"""
from __future__ import annotations

from pathlib import Path

from ..runners.base import CommandSpec
from .context import StepContext

DEFAULT_LUFS = -14.0        # SPEC §8.4
DEFAULT_TRUE_PEAK = -1.0    # dBTP ceiling, standard for streaming delivery
DEFAULT_LRA = 11.0


class MatcheringAdapter:
    op = "master"
    tool = "matchering"

    def build(self, ctx: StepContext) -> CommandSpec:
        p = ctx.params
        audio = ctx.inputs.get("source") or ctx.inputs.get("reference")
        if audio is None:
            raise ValueError("master needs audio: params.source_step, or inputs.reference")

        lufs = float(p.get("lufs", DEFAULT_LUFS))
        if lufs > 0:
            raise ValueError(f"lufs is a negative integrated value (e.g. -14), got {lufs}")

        out = ctx.take_dir / "master.wav"   # the §5 output name
        argv = [
            "--target", str(audio),
            "--out", str(out),
            "--lufs", str(lufs),
            "--tp", str(float(p.get("true_peak", DEFAULT_TRUE_PEAK))),
            "--lra", str(float(p.get("lra", DEFAULT_LRA))),
        ]

        notes = []
        # A mastering *reference* is a different input from the audio being mastered, so it is
        # named separately rather than reusing `inputs.reference`, which is the job's own source.
        ref = p.get("reference_audio") or ctx.inputs.get("master_reference")
        if ref:
            ref_path = Path(ref)
            if not ref_path.is_absolute():
                ref_path = ctx.job_dir / ref
            argv += ["--reference", str(ref_path)]
            notes.append(
                "[adapter] reference matching enabled; loudness is still normalised to the "
                f"{lufs:g} LUFS target afterwards (SPEC 8.4)"
            )
        else:
            notes.append(f"[adapter] no reference — loudness normalisation only, {lufs:g} LUFS")

        return CommandSpec(
            argv=argv,
            output_dir=ctx.take_dir,
            tool=self.tool,
            timeout_sec=ctx.timeout_sec,
            preamble=notes,
            expect_outputs="master.wav",
        )
