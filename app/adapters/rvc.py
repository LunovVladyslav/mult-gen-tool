"""Voice conversion adapter — serves op `voice` (SPEC §5).

**Backed by seed-vc, not RVC.** SPEC §11 pre-authorises this: "If [fairseq] resists for more
than an hour, substitute Seed-VC or Applio — newer dependency trees, comparable singing
quality." It resists structurally here: `rvc-python` pins `fairseq==0.12.2` *and*
`numpy<=1.23.5`, neither of which fits this stack. seed-vc needs only `torch>=2.1`, so the
verified cu128 build stands, and it is **zero-shot** — a few seconds of the target voice replace
training a model entirely. The tool slot keeps the name `rvc` because that is what SPEC §4 and
`config.toml` call it; only the implementation changed.

**§8.3 still governs, and applies to seed-vc unchanged.** With `--f0-condition` the pitch contour
is taken from the source and passed through; only timbre is replaced. An out-of-tune input
yields an out-of-tune output. Pitch correction is an external step that happens **before**
`voice`, never after — in REAPER, where a correction plugin is baked in by rendering the track
("Apply track/take FX to items as new take"), exactly as the ReaScript already renders MIDI.

Do not confuse the two pitch controls:
  * `transpose` (`--semi-tone-shift`) shifts *everything* by N semitones, to fit a singer's range
    to the target voice. It is not correction.
  * fixing individual notes' intonation is not something this tool does at all.
"""
from __future__ import annotations

from pathlib import Path

from ..runners.base import CommandSpec
from .context import StepContext

DEFAULT_DIFFUSION_STEPS = 30
DEFAULT_CFG_RATE = 0.7


class RvcAdapter:
    op = "voice"
    tool = "rvc"

    def build(self, ctx: StepContext) -> CommandSpec:
        p = ctx.params
        source = ctx.inputs.get("source") or ctx.inputs.get("reference")
        if source is None:
            raise ValueError("voice needs audio: params.source_step, or inputs.reference")

        # Zero-shot still needs something to convert *to*: a short clip of the target voice.
        target = p.get("voice_reference") or ctx.inputs.get("voice_reference")
        if target is None:
            raise ValueError(
                "voice needs params.voice_reference — a few seconds of the target voice. "
                "seed-vc is zero-shot, so no model training is required, but there must be a "
                "voice to convert towards."
            )
        target_path = Path(target)
        if not target_path.is_absolute():
            target_path = ctx.job_dir / target
        if not target_path.is_file():
            raise ValueError(f"voice_reference not found: {target_path}")

        # Singing: keep the melody. Off, the F0 contour is not conditioned on and a sung line
        # loses its tune entirely (SPEC §8.3 assumes it is preserved).
        f0_condition = bool(p.get("f0_condition", True))
        semitones = int(p.get("transpose", p.get("semi_tone_shift", 0)))

        argv = [
            "--source", str(source),
            "--target", str(target_path),
            "--output", str(ctx.take_dir),
            "--diffusion-steps", str(int(p.get("diffusion_steps", DEFAULT_DIFFUSION_STEPS))),
            "--inference-cfg-rate", str(float(p.get("cfg_rate", DEFAULT_CFG_RATE))),
            "--length-adjust", str(float(p.get("length_adjust", 1.0))),
            "--f0-condition", "true" if f0_condition else "false",
            "--auto-f0-adjust", "true" if p.get("auto_f0_adjust", False) else "false",
            "--semi-tone-shift", str(semitones),
        ]
        if p.get("checkpoint"):
            argv += ["--checkpoint", str(p["checkpoint"])]

        notes = [
            "[adapter] seed-vc (zero-shot) backs the `voice` op; SPEC 11 permits substituting "
            "Seed-VC for RVC/fairseq",
            "[adapter] SPEC 8.3: timbre only. The pitch contour comes from the source, so an "
            "out-of-tune input stays out of tune — correct pitch BEFORE this step, never after.",
        ]
        if not f0_condition:
            notes.append(
                "[adapter] WARNING: f0_condition is off — the melody will not be preserved. "
                "That is almost never what you want for a sung take."
            )
        if semitones:
            notes.append(
                f"[adapter] transpose {semitones:+d} semitones (range fitting, NOT correction)")

        return CommandSpec(
            argv=argv,
            output_dir=ctx.take_dir,
            tool=self.tool,
            timeout_sec=ctx.timeout_sec,
            preamble=notes,
            expect_outputs="*.wav",
        )

    def finalize(self, ctx: StepContext, outputs: list[Path]) -> None:
        """Rename seed-vc's generated filename to the §5 contract name."""
        wavs = [p for p in outputs if p.suffix.lower() == ".wav"]
        if len(wavs) != 1:
            return
        target = wavs[0].with_name("voice_converted.wav")
        if target != wavs[0] and not target.exists():
            wavs[0].rename(target)
