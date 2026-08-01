"""Demucs adapter — serves op `separate`.

*** THIRD-PARTY REFERENCE MATERIAL ONLY (SPEC §3.2). ***
Never run this on the user's own generated audio: generating a mix and splitting it
compounds artifacts twice (diffusion smears transients, separation adds bleed and phase
issues). `separate` exists for reference analysis, and must not appear in any preset that
processes the user's own recordings — `analyze_reference` is its only home (Stage 4).

CLI verified against demucs 4.1.0 (Stage 3):

    python -m demucs -n htdemucs_ft -o <out> --filename "{stem}.{ext}" -d cuda <track>

Notes:
- `-o` still creates a `<model_name>/` subfolder inside it; the runner scans recursively.
- `--segment` bounds VRAM by chunking. At 8 GB this is the knob that prevents OOM, so it
  is exposed as a parameter rather than left to the model default.
"""
from __future__ import annotations

from ..runners.base import CommandSpec
from .context import StepContext

DEFAULT_MODEL = "htdemucs_ft"  # SPEC Stage 3


class DemucsAdapter:
    op = "separate"
    tool = "demucs"

    def build(self, ctx: StepContext) -> CommandSpec:
        audio = ctx.inputs.get("source") or ctx.inputs.get("reference")
        if audio is None:
            raise ValueError("separate needs an input: params.source_step, or inputs.reference")

        p = ctx.params
        argv = [
            "-n", str(p.get("model", DEFAULT_MODEL)),
            "-o", str(ctx.take_dir),
            "--filename", "{stem}.{ext}",
            "-d", str(p.get("device", "cuda")),
        ]
        if p.get("segment"):  # VRAM guard at 8 GB
            argv += ["--segment", str(p["segment"])]
        if p.get("shifts"):
            argv += ["--shifts", str(p["shifts"])]
        if p.get("two_stems"):
            argv += ["--two-stems", str(p["two_stems"])]
        argv.append(str(audio))

        return CommandSpec(
            argv=argv,
            output_dir=ctx.take_dir,
            tool=self.tool,
            timeout_sec=ctx.timeout_sec,
            preamble=[
                "[adapter] separate/Demucs is for THIRD-PARTY reference material only "
                "(SPEC 3.2) — never for the user's own generated audio."
            ],
            expect_outputs="*.wav",
        )
