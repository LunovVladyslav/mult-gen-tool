"""ACE-Step 1.5 adapter — serves `stemgen`, `arrange`, and any future ACE-Step mode.

One repository, one environment, one CLI; operations differ only by **task type and
checkpoint** (SPEC §5). There is no separate StemGen tool.

Interface read from the vendored repo at `[tools.acestep] repo` (ACE-Step-1.5/cli.py),
not from memory. What that inspection established:

* **The CLI takes no generation flags.** `cli.py` accepts only `-c/--config <TOML>`,
  `--configure`, `--backend`, `--log-level`. Every generation parameter is a key in the
  TOML file, so this adapter *writes* a config and passes `-c`.
* **`-c` is mandatory for us.** Without it `cli.py` drops into an interactive wizard, which
  in a subprocess with no stdin would hang until the step timeout.
* **`thinking` must stay false**, and `-c` alone does not save you: with thinking on (the
  default on a tier3 card) cli.py calls `input()` *mid-generation* for a human to edit the
  formatted prompt. Two separate interactive traps, not one — assume more exist and treat any
  `input()` in a vendor CLI as a hazard.
* **Op -> task_type**: `stemgen` -> `lego` ("Generate the {track} track based on the audio
  context"), `arrange` -> `text2music` / `repaint` / `cover` via `params["mode"]`.
* **The riff goes in `src_audio`**, not `reference_audio`, for every audio-conditioned task
  (cover/repaint/lego/extract/complete).
* **`lego` requires a *base* DiT checkpoint** — cli.py filters the model list to names
  containing "base" for lego/extract/complete, so turbo is not selectable there.
* **`config_path` names the DiT model** (e.g. "acestep-v15-base"), which is confusing but is
  what the key means upstream.
* 8 GB: the vendor's own `gpu_config.py` puts DiT base weights at 4.7 GB and DiT **XL (4B)
  at 9.0 GB**, so XL cannot fit this card at all (SPEC §11 confirmed). A 7.96 GB card lands
  in their "tier3", whose defaults are CPU offload for both DiT and the LM plus INT8
  quantization — mirrored in the defaults below.

Registered and live: the env is doctor-green and checkpoints are fetched separately by
`scripts/acestep_fetch_models.py`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..runners.base import CommandSpec
from .context import StepContext

# cli.py TRACK_CHOICES / constants.TRACK_NAMES
TRACK_NAMES = [
    "vocals", "backing_vocals", "drums", "bass", "guitar", "keyboard",
    "percussion", "strings", "synth", "fx", "brass", "woodwinds",
]

# `arrange` modes (SPEC §5) -> ACE-Step task types (constants.TASK_INSTRUCTIONS)
#
# The distinction that matters in practice, straight from their docs:
#   lego  — "Generate a specific instrument track IN CONTEXT OF existing audio" (a new,
#           complementary part; the model writes its own notes)
#   cover — "TRANSFORM existing audio while MAINTAINING STRUCTURE, changing style/timbre"
#           (your notes, different sound)
# Asking `lego` to re-voice a melody yields a different melody, and it is doing exactly what it
# was asked. Re-timbring a part you already played is `cover`.
ARRANGE_MODES = {
    "text2music": "text2music",
    "cover": "cover",           # keep the source's structure, change its style/timbre
    "singing2accom": "cover",   # SPEC §5's name for the same task type
    "repaint": "repaint",
}

AUDIO_CONDITIONED = {"cover", "repaint", "lego", "extract", "complete"}

# Tasks where cli.py skips the 5Hz LM entirely (inference.py `skip_lm_tasks`). Matters because
# the LM is what rewrites the caption — see COT_CAPTION_DEFAULT.
LM_SKIPPED = {"cover", "cover-nofsq", "repaint", "extract"}

# `use_cot_caption` defaults to True upstream and, unlike the metadata fields, it replaces the
# caption **unconditionally** — `dit_input_caption = lm_generated_metadata.get("caption", ...)`
# with no check for whether the user wrote one. So a carefully worded caption can be silently
# swapped for the LM's paraphrase, which is the opposite of a control surface. Off by default;
# set `use_cot_caption: true` to opt back in.
# (Metadata is safe by contrast: bpm/keyscale/timesignature/duration are only filled in when the
# user left them empty, so values imported from the DAW are never overridden.)
COT_CAPTION_DEFAULT = False

# 0 = pure noise, i.e. the source is ignored; 1 = closest to the source. Upstream defaults to
# **0.0**, which makes `cover` behave like text2music — the same class of trap as shipping
# turbo's inference_steps for a base model. `cover` exists to keep the source's structure, so a
# default that discards it is useless here.
COVER_NOISE_STRENGTH_DEFAULT = 0.7

# constants.py: DURATION_MIN = 10, DURATION_MAX = 600. Their docs repeat it — "Target audio
# length in seconds (10-600)" and "Short clips: 10-20 seconds minimum".
#
# This is not a soft preference. Every early take here was 7.5-8 s, taken straight from the
# REAPER item, and every one came back wrong in the same ways: audio that stops a third of the
# way through and silence after it, an instrument that ignores the request, a smeared tone. The
# model was being asked for something shorter than it supports, and nothing else — caption
# wording, lego-vs-cover, the negative prompt — could compensate for that.
DURATION_MIN = 10.0
DURATION_MAX = 600.0

# Tasks upstream restricts to a *base* checkpoint (cli.py filters the model list to names
# containing "base" for these).
BASE_MODEL_TASKS = {"lego", "extract", "complete"}

# GenerationParams defaults `inference_steps = 8`, which is the **turbo** setting. Their docs
# (docs/en/INFERENCE.md) say "8 for turbo, 32-100 for base model" — and lego/extract/complete
# can only run on base. Left at 8, the base model is undersampled 4-12x and produces a smeared
# texture that follows neither the instrument nor the caption. Observed exactly that: a `drums`
# request came back as muted plucks, `strings` as a marimba.
BASE_MODEL_INFERENCE_STEPS = 60  # mid of the documented 32-100 range

# Same trap, second parameter. `GenerationParams.shift` is 1.0 — correct for base/SFT — but
# cli.py's own defaults override it to 3.0, the turbo value, and their docs are explicit:
# "shift=1.0 ... target the base/SFT models ... set shift=3.0 for turbo". `shift` is NOT
# auto-corrected by the pipeline (unlike guidance_scale), so a base run silently gets turbo's
# timestep warp.
BASE_MODEL_SHIFT = 1.0

# cli.py hard-requires a caption for these (and caption-or-lyrics for text2music). Found by
# reading its parser.error() calls rather than one failed generation at a time.
CAPTION_REQUIRED = {"cover", "repaint", "lego", "complete"}

# "to the end of the audio" for repaint. cli.py rejects end <= start unless end is exactly -1,
# so a 0.0/0.0 default would fail validation before any model loads.
REPAINT_TO_END = -1.0


def default_lego_caption(track: str, params: dict) -> str:
    """A caption for `stemgen`, which SPEC §5 does not define one for.

    ACE-Step's caption describes the *music*; the per-task instruction is separate and derived
    upstream from task_type + track. Keep this factual and short. A real description from the
    user is far better — generic captions produce generic control — so this is a floor, not a
    recommendation.
    """
    bits = [track]
    keyscale = params.get("keyscale")
    if keyscale:
        bits.append(str(keyscale))
    bpm = params.get("bpm")
    if bpm:
        bits.append(f"{round(float(bpm))} bpm")
    return ", ".join(bits)


def _toml_scalar(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{s}"'


def render_toml(cfg: dict[str, Any]) -> str:
    """Minimal TOML writer — the orchestrator env has tomllib (read) but no writer, and a
    flat key/value table is all cli.py consumes."""
    lines = ["# generated by the studio-orchestrator acestep adapter — do not edit by hand"]
    for k, v in cfg.items():
        if v is None:
            continue
        lines.append(f"{k} = {_toml_scalar(v)}")
    return "\n".join(lines) + "\n"


class AceStepAdapter:
    """Serves several ops; `op` is set per instance so one class covers them all."""

    tool = "acestep"

    def __init__(self, op: str):
        self.op = op

    def _task_type(self, params: dict) -> str:
        if self.op == "stemgen":
            return "lego"
        if self.op == "extract":
            return "extract"
        if self.op == "arrange":
            mode = str(params.get("mode", "text2music"))
            if mode not in ARRANGE_MODES:
                raise ValueError(
                    f"arrange mode {mode!r} not supported; expected one of {sorted(ARRANGE_MODES)}"
                )
            return ARRANGE_MODES[mode]
        raise ValueError(f"acestep adapter does not serve op {self.op!r}")

    def build(self, ctx: StepContext) -> CommandSpec:
        p = ctx.params
        task_type = self._task_type(p)

        cfg: dict[str, Any] = {
            "task_type": task_type,
            "save_dir": str(ctx.take_dir),
            "audio_format": "wav",
            # tier3 (6-8 GB) defaults from the vendor's gpu_config.py — without these,
            # a 2B DiT plus the LM does not fit alongside the VAE and text encoder.
            "offload_to_cpu": bool(p.get("offload_to_cpu", True)),
            "offload_dit_to_cpu": bool(p.get("offload_dit_to_cpu", True)),
            "batch_size": int(p.get("batch_size", 1)),
            # MUST stay false. `thinking` defaults to gpu_config.init_lm_default, which is True
            # for this card's tier3 — and with it on, cli.py installs a prompt-editing hook that
            # calls input() *mid-generation* to let a human edit the formatted prompt. In a
            # subprocess that is an instant EOFError after the models have already loaded
            # (observed: failed at 5255 MB peak). Upstream's escape hatch is an instruction.txt
            # holding a previously edited prompt, which is inherently human-in-the-loop: the text
            # only exists after an interactive run. Off is also cheaper — it frees the 0.6B LM's
            # ~1.2 GB, which matters at 8 GB.
            "thinking": False,
            # The orchestrator owns the seed so the manifest can actually reproduce a take
            # (SPEC §6.2). Left alone, cli.py picks its own random seed and the recorded value
            # is fiction — observed: manifest said 1608853986, the run used 1963897496.
            "use_random_seed": False,
        }
        if p.get("thinking"):
            raise ValueError(
                "params.thinking is not supported: ACE-Step's thinking path calls input() "
                "mid-generation to have a human edit the prompt, which cannot work in a "
                "subprocess. Its only bypass needs an instruction.txt produced by an earlier "
                "interactive run."
            )

        # Audio conditioning: the user's riff is the *source* audio.
        if task_type in AUDIO_CONDITIONED:
            src = ctx.inputs.get("source") or ctx.inputs.get("reference")
            if src is None:
                raise ValueError(
                    f"{self.op}/{task_type} needs audio: params.source_step, or inputs.reference"
                )
            cfg["src_audio"] = str(src)

        if task_type in {"lego", "extract"}:
            track = p.get("target_instrument")
            if not track:
                raise ValueError(f"{self.op} requires params.target_instrument")
            if track not in TRACK_NAMES:
                raise ValueError(
                    f"target_instrument {track!r} is not an ACE-Step track; expected one of "
                    f"{TRACK_NAMES}"
                )
            cfg["lego_track" if task_type == "lego" else "extract_track"] = track
            # lego/extract/complete are base-model-only upstream; XL (4B) would not fit 8 GB
            # anyway (9.0 GB of weights). Leave unset to let cli.py pick a base checkpoint.
            if p.get("decoder") in {"4b", "xl"}:
                raise ValueError(
                    "the 4B/XL decoder needs ~9.0 GB for weights alone and cannot run on this "
                    "8 GB GPU (SPEC §11); stemgen requires a base checkpoint"
                )

        # The LM only runs for tasks outside LM_SKIPPED, so the caption-rewrite guard is only
        # meaningful there. Setting it regardless is harmless and keeps the config explicit.
        if task_type not in LM_SKIPPED:
            cfg["use_cot_caption"] = bool(p.get("use_cot_caption", COT_CAPTION_DEFAULT))

        if task_type in {"cover", "cover-nofsq"}:
            cfg["cover_noise_strength"] = float(
                p.get("cover_noise_strength", COVER_NOISE_STRENGTH_DEFAULT))

        if task_type == "repaint":
            cfg["repainting_start"] = float(p.get("repainting_start", 0.0))
            # -1 means "to the end"; cli.py rejects end <= start for any other value.
            cfg["repainting_end"] = float(p.get("repainting_end", REPAINT_TO_END))
            if (cfg["repainting_end"] != REPAINT_TO_END
                    and cfg["repainting_end"] <= cfg["repainting_start"]):
                raise ValueError(
                    "repainting_end must be greater than repainting_start, or -1 for 'to the end'"
                )

        # Musical / prompt parameters — only written when supplied, so cli.py keeps its own
        # defaults for the rest.
        for key in (
            "caption", "prompt", "lyrics", "duration", "bpm", "keyscale", "timesignature",
            "vocal_language", "instrumental", "seed", "inference_steps", "guidance_scale", "shift",
            "instruction", "audio_cover_strength", "checkpoint_dir", "lm_model_path",
            "config_path", "reference_audio", "global_caption",
            # CoT gates. Metadata gap-filling is safe (only used when the field is empty), so
            # these stay available rather than pinned.
            "use_cot_metas", "use_cot_language", "use_constrained_decoding",
            # Sampler / guidance. Exposed because they are the levers that change *quality*
            # rather than content, and the shipped defaults already proved wrong once.
            "infer_method", "sampler_mode", "use_adg",
            "cfg_interval_start", "cfg_interval_end", "timesteps",
            # LM sampling — how adventurous the token model is.
            "lm_temperature", "lm_cfg_scale", "lm_top_k", "lm_top_p",
            # Output shaping, so a take does not need a separate pass just to be usable.
            "enable_normalization", "normalization_db",
            "fade_in_duration", "fade_out_duration",
            # Variation around an existing result, cheaper than a fresh generation.
            "retake_seed", "retake_variance",
            # Repaint refinement.
            "repaint_mode", "repaint_strength", "chunk_mask_mode",
            "repaint_latent_crossfade_frames", "repaint_wav_crossfade_sec",
            # Cover closeness (also set explicitly above with a usable default).
            "cover_noise_strength",
            # Says what to avoid rather than what to make. Worth having: a `drums` request came
            # back with the source's power chords baked in, and "guitar, synth, chords" here is
            # the direct lever against that kind of bleed.
            "lm_negative_prompt",
        ):
            if key in p:
                cfg[key] = p[key]

        notes: list[str] = []

        # Duration must land inside the model's supported range, or the output is unusable in
        # ways that look like every other problem. Raised rather than refused: a 10 s render for
        # a 7 s part is trimmable in the DAW, whereas a 7 s request is simply broken. Said out
        # loud in the log, because the take will be longer than the item that asked for it.
        requested_duration = cfg.get("duration")
        if requested_duration is not None:
            duration = float(requested_duration)
            if duration > DURATION_MAX:
                raise ValueError(
                    f"duration {duration:g}s exceeds ACE-Step's maximum of {DURATION_MAX:g}s")
            if 0 < duration < DURATION_MIN:
                cfg["duration"] = DURATION_MIN
                notes.append(
                    f"[adapter] duration raised {duration:g}s -> {DURATION_MIN:g}s: ACE-Step "
                    f"supports {DURATION_MIN:g}-{DURATION_MAX:g}s and produces truncated, "
                    "off-target audio below that. Trim the extra tail in the DAW."
                )

        # Their docs cap the caption at 512 characters. Truncating silently would change what the
        # model is told without saying so, so refuse instead.
        caption_text = cfg.get("caption") or ""
        if len(caption_text) > 512:
            raise ValueError(
                f"caption is {len(caption_text)} characters; ACE-Step accepts at most 512")

        # Diffusion steps must match the checkpoint class, not the shipped default (see
        # BASE_MODEL_INFERENCE_STEPS). Only applied where we know a base checkpoint is forced.
        if task_type in BASE_MODEL_TASKS:
            if "inference_steps" not in p:
                cfg["inference_steps"] = BASE_MODEL_INFERENCE_STEPS
            if "shift" not in p:
                cfg["shift"] = BASE_MODEL_SHIFT

        # Required-text validation, mirroring cli.py's own checks so a missing field surfaces
        # here instead of after several minutes of model loading.
        if task_type in CAPTION_REQUIRED and not cfg.get("caption"):
            if task_type == "lego":
                cfg["caption"] = default_lego_caption(cfg["lego_track"], p)
            else:
                raise ValueError(
                    f"{self.op}/{task_type} requires params.caption — a short description of the "
                    "music to generate (ACE-Step will not run without one)"
                )
        if task_type == "text2music" and not (cfg.get("caption") or cfg.get("lyrics")):
            raise ValueError(
                "arrange/text2music requires params.caption or params.lyrics — there is no audio "
                "to condition on, so the text is the entire input"
            )

        config_path = ctx.take_dir / "acestep_config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(render_toml(cfg), encoding="utf-8")

        return CommandSpec(
            # `-c` is not optional: without it cli.py opens an interactive wizard and hangs.
            argv=["-c", str(config_path)],
            output_dir=ctx.take_dir,
            tool=self.tool,
            timeout_sec=ctx.timeout_sec,
            preamble=[
                f"[adapter] acestep task_type={task_type} config={config_path.name}",
            ] + notes + ([
                "[adapter] extract is DIFFUSION, not separation: it generates a plausible "
                "isolated take rather than cutting one out. Use `separate` (Demucs) for clean "
                "stems; extract earns its place on vocabulary (12 named instruments vs 4). "
                "Third-party or real recordings only — never generated audio (SPEC 3.2)."
            ] if task_type == "extract" else []),
            expect_outputs="*.wav",
        )

    def finalize(self, ctx: StepContext, outputs: list[Path]) -> None:
        """Give the audio the name SPEC §5 promises.

        ACE-Step names its output with a UUID (`b3816ed8-....wav`), which then propagates into
        the manifest, the exchange folder and the REAPER track name. §5 says `stemgen` yields
        `<instrument>.wav` and `arrange` yields `arrangement.wav`, so rename here rather than
        leaking tool naming into everything downstream.
        """
        wavs = [p for p in outputs if p.suffix.lower() == ".wav"]
        if len(wavs) != 1:
            return  # batch > 1 or nothing produced: leave the tool's names alone
        if self.op in {"stemgen", "extract"}:
            wanted = f"{ctx.params.get('target_instrument', 'stem')}.wav"
        elif self.op == "arrange":
            wanted = "arrangement.wav"
        else:
            return
        target = wavs[0].with_name(wanted)
        if target != wavs[0] and not target.exists():
            wavs[0].rename(target)
