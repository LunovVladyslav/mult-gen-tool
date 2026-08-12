"""Unit test for the ACE-Step adapter's config generation — runs WITHOUT the acestep env.

The adapter's whole job is to turn a step into a valid ACE-Step TOML and a `-c` invocation,
so that part is testable before the environment (or the checkpoints) exist. What it cannot
prove is that ACE-Step accepts the file; the first real run does that.

    conda run -p ./env python scripts/stage3_acestep_config_test.py
"""
from __future__ import annotations

import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.acestep import AceStepAdapter  # noqa: E402
from app.adapters.base import STUBBED_OPS  # noqa: E402
from app.adapters.base import StepContext  # noqa: E402


def ctx(op: str, params: dict, tmp: Path, with_audio=True) -> StepContext:
    take = tmp / "take_01"
    take.mkdir(parents=True, exist_ok=True)
    audio = tmp / "riff.wav"
    audio.write_bytes(b"x")
    return StepContext(
        op=op,
        params=params,
        job_dir=tmp,
        take_dir=take,
        inputs={"reference": audio} if with_audio else {},
        log_file=tmp / "x.log",
        timeout_sec=60,
    )


def parse(spec, take: Path) -> dict:
    assert spec.argv[0] == "-c", f"-c must be first; without it cli.py opens a wizard: {spec.argv}"
    cfg_path = Path(spec.argv[1])
    assert cfg_path.exists()
    with cfg_path.open("rb") as fh:
        return tomllib.load(fh)


def expect_error(fn, needle: str):
    """Assert the adapter refuses up front rather than letting the tool discover the problem."""
    try:
        fn()
    except ValueError as exc:
        assert needle in str(exc).lower(), f"wrong error: {exc}"
        return
    raise AssertionError(f"expected a ValueError containing {needle!r}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="so_ace_"))

    # --- stemgen -> lego -------------------------------------------------------
    spec = AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "drums", "bpm": 128, "duration": 96}, tmp / "a")
    )
    cfg = parse(spec, tmp / "a")
    assert cfg["task_type"] == "lego", cfg
    assert cfg["lego_track"] == "drums", cfg
    assert cfg["src_audio"].endswith("riff.wav"), "the riff must land in src_audio"
    assert "reference_audio" not in cfg, "lego conditions on src_audio, not reference_audio"
    assert cfg["offload_to_cpu"] is True and cfg["offload_dit_to_cpu"] is True, "8 GB tier3"
    assert cfg["bpm"] == 128 and cfg["duration"] == 96
    assert cfg["audio_format"] == "wav" and spec.expect_outputs == "*.wav"
    assert spec.tool == "acestep"
    # thinking on = cli.py calls input() mid-generation and the step dies after the models have
    # already loaded. It must be off in every generated config, never inherited from the tier.
    assert cfg["thinking"] is False, "thinking must be forced off (it triggers input())"
    # Reproducibility: the orchestrator must own the seed, or the manifest records a value the
    # tool never used (observed before this: manifest 1608853986 vs actual 1963897496).
    assert cfg["use_random_seed"] is False, "cli.py must not pick its own seed"
    # The shipped default is 8 = turbo. lego can only run on a base checkpoint, which their docs
    # say needs 32-100; at 8 the output follows neither instrument nor caption.
    assert 32 <= cfg["inference_steps"] <= 100, (
        f"base-model tasks need 32-100 diffusion steps, got {cfg.get('inference_steps')}")
    explicit_steps = parse(AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "bass", "inference_steps": 40}, tmp / "st")), tmp / "st")
    assert explicit_steps["inference_steps"] == 40, "an explicit value must win"
    # cli.py overrides GenerationParams' shift=1.0 with 3.0 (turbo's value) and the pipeline does
    # not auto-correct it, so a base run would silently get turbo's timestep warp.
    assert cfg["shift"] == 1.0, f"base needs shift=1.0, not turbo's 3.0; got {cfg.get('shift')}"
    assert parse(AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "bass", "shift": 2.0}, tmp / "sh")),
        tmp / "sh")["shift"] == 2.0, "an explicit shift must win"
    print("  base-model tasks get 32-100 diffusion steps and shift=1.0, not turbo's 8/3.0")

    # SPEC §5 names: the tool emits a UUID, finalize() must rename it
    take = tmp / "a" / "take_01"
    uuid_wav = take / "b3816ed8-295e-d739-d38f-4b17f0861e54.wav"
    uuid_wav.write_bytes(b"x")
    AceStepAdapter("stemgen").finalize(
        ctx("stemgen", {"target_instrument": "drums"}, tmp / "a"), [uuid_wav])
    assert (take / "drums.wav").exists(), "stemgen output must be renamed to <instrument>.wav"
    assert not uuid_wav.exists()
    print("  finalize() renames the tool's UUID output to the SPEC 5 name")
    print("  stemgen -> task_type=lego, lego_track=drums, src_audio set, offload on")

    # cli.py hard-requires a caption for lego; stemgen's contract (SPEC §5) has none, so the
    # adapter must supply one. Without it the run dies at argument parsing, minutes in.
    assert cfg["caption"], "lego requires a caption; the adapter must default it"
    assert "drums" in cfg["caption"] and "128" in cfg["caption"], cfg["caption"]
    explicit = AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "bass", "caption": "warm sub bass"}, tmp / "cap"))
    assert parse(explicit, tmp / "cap")["caption"] == "warm sub bass", "a real caption must win"
    print("  lego gets a caption: defaulted when absent, user's kept when given")

    # A negative prompt is the direct lever against source bleed (a `drums` request came back
    # carrying the reference's power chords).
    neg = parse(AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "drums", "lm_negative_prompt": "guitar, synth"},
            tmp / "neg")), tmp / "neg")
    assert neg["lm_negative_prompt"] == "guitar, synth", neg
    print("  lm_negative_prompt passes through (suppresses unwanted content)")

    # The LM runs for lego and rewrites the caption unconditionally when use_cot_caption is on
    # (inference.py: dit_input_caption = lm_generated_metadata.get("caption", ...) with no guard).
    # A silently paraphrased caption defeats the point of writing one.
    assert cfg["use_cot_caption"] is False, "the user's caption must reach the DiT verbatim"
    on = parse(AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "drums", "use_cot_caption": True}, tmp / "cot")),
        tmp / "cot")
    assert on["use_cot_caption"] is True, "opting back in must still work"
    print("  use_cot_caption off by default: the caption is not paraphrased behind your back")

    # --- arrange modes ---------------------------------------------------------
    for mode, expected in [("text2music", "text2music"), ("repaint", "repaint"),
                           ("cover", "cover"), ("singing2accom", "cover")]:
        s = AceStepAdapter("arrange").build(
            ctx("arrange", {"mode": mode, "caption": "sparse ambient"}, tmp / f"m_{mode}"))
        c = parse(s, tmp / f"m_{mode}")
        assert c["task_type"] == expected, (mode, c)
    print("  arrange modes -> text2music / repaint / cover")

    # cover keeps the SOURCE's structure — but upstream defaults cover_noise_strength to 0.0,
    # documented as "pure noise (no cover)", which throws the source away and makes cover behave
    # like text2music. Same class of trap as shipping turbo's inference_steps for a base model.
    cov = parse(AceStepAdapter("arrange").build(
        ctx("arrange", {"mode": "cover", "caption": "distorted guitar"}, tmp / "cov")), tmp / "cov")
    assert cov["task_type"] == "cover"
    assert 0.3 <= cov["cover_noise_strength"] <= 1.0, (
        f"cover must actually follow the source, got {cov.get('cover_noise_strength')}")
    assert "use_cot_caption" not in cov, "cover skips the LM, so the CoT gate is irrelevant there"
    print("  cover follows the source by default (noise_strength well above upstream's 0.0)")

    # repaint: cli.py rejects end <= start unless end is exactly -1, so the default must be -1
    c = parse(AceStepAdapter("arrange").build(
        ctx("arrange", {"mode": "repaint", "caption": "x"}, tmp / "rp")), tmp / "rp")
    assert c["repainting_end"] == -1, f"default repaint end must be -1, got {c['repainting_end']}"
    print("  repaint defaults to end=-1 ('to the end'), which cli.py accepts")

    # text2music is not audio-conditioned, so it must work with no input audio
    s = AceStepAdapter("arrange").build(
        ctx("arrange", {"mode": "text2music", "caption": "ambient drone"}, tmp / "t2m", with_audio=False)
    )
    c = parse(s, tmp / "t2m")
    assert "src_audio" not in c and c["caption"] == "ambient drone"
    print("  text2music needs no source audio")

    # --- duration must respect the model's supported range ---------------------
    # constants.py: DURATION_MIN=10, DURATION_MAX=600, and the docs say "10-20 seconds minimum".
    # Every early take here was 7.5-8s straight from the REAPER item, and every one came back
    # truncated and off-target. Nothing about the caption or the task type could fix that.
    short = AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "drums", "duration": 7.5}, tmp / "short"))
    sc = parse(short, tmp / "short")
    assert sc["duration"] == 10.0, f"a sub-minimum duration must be raised, got {sc['duration']}"
    assert any("duration raised" in n for n in short.preamble), (
        "silently changing the length would be worse than the bug")
    ok_dur = parse(AceStepAdapter("stemgen").build(
        ctx("stemgen", {"target_instrument": "drums", "duration": 30}, tmp / "dur")), tmp / "dur")
    assert ok_dur["duration"] == 30, "a valid duration must pass through untouched"
    expect_error(
        lambda: AceStepAdapter("stemgen").build(
            ctx("stemgen", {"target_instrument": "drums", "duration": 900}, tmp / "long")),
        "maximum")
    print("  duration clamped up to the 10s minimum, announced; over 600s refused")

    # --- extract: generative isolation, distinct from Demucs -------------------
    ex = AceStepAdapter("extract").build(
        ctx("extract", {"target_instrument": "strings"}, tmp / "ex"))
    exc = parse(ex, tmp / "ex")
    assert exc["task_type"] == "extract" and exc["extract_track"] == "strings", exc
    assert "lego_track" not in exc, "extract uses extract_track, not lego_track"
    assert exc["src_audio"].endswith("riff.wav"), "extract conditions on the mix"
    assert 32 <= exc["inference_steps"] <= 100 and exc["shift"] == 1.0, "extract is base-only too"
    assert "caption" not in exc, "cli.py does not require a caption for extract"
    joined = " ".join(ex.preamble)
    assert "DIFFUSION, not separation" in joined and "SPEC 3.2" in joined, (
        "every extract run must state that it generates rather than separates")
    # it names one instrument, unlike separate's fixed four
    from app.adapters.base import expected_outputs
    assert expected_outputs("extract", {"target_instrument": "strings"}) == ["strings.wav"]
    assert set(expected_outputs("separate", {})) == {
        "vocals.wav", "drums.wav", "bass.wav", "other.wav"}
    print("  extract -> task_type=extract, extract_track, base params, 3.2 warning in the log")

    # --- guardrails ------------------------------------------------------------
    expect_error(
        lambda: AceStepAdapter("stemgen").build(ctx("stemgen", {}, tmp / "e1")),
        "target_instrument",
    )
    expect_error(
        lambda: AceStepAdapter("stemgen").build(
            ctx("stemgen", {"target_instrument": "kazoo"}, tmp / "e2")),
        "not an ace-step track",
    )
    expect_error(  # 4B XL is 9.0 GB of weights — cannot fit this 8 GB card
        lambda: AceStepAdapter("stemgen").build(
            ctx("stemgen", {"target_instrument": "bass", "decoder": "4b"}, tmp / "e3")),
        "8 gb",
    )
    expect_error(
        lambda: AceStepAdapter("arrange").build(ctx("arrange", {"mode": "nonsense"}, tmp / "e4")),
        "not supported",
    )
    expect_error(  # cover/repaint cannot be guessed for the user — the caption is the intent
        lambda: AceStepAdapter("arrange").build(
            ctx("arrange", {"mode": "singing2accom"}, tmp / "e6")),
        "requires params.caption",
    )
    expect_error(  # text2music has no audio at all, so text is the whole input
        lambda: AceStepAdapter("arrange").build(
            ctx("arrange", {"mode": "text2music"}, tmp / "e7", with_audio=False)),
        "caption or params.lyrics",
    )
    expect_error(
        lambda: AceStepAdapter("arrange").build(
            ctx("arrange", {"mode": "repaint", "caption": "x",
                            "repainting_start": 5.0, "repainting_end": 2.0}, tmp / "e8")),
        "greater than repainting_start",
    )
    expect_error(  # would hang/EOF mid-generation rather than fail fast
        lambda: AceStepAdapter("stemgen").build(
            ctx("stemgen", {"target_instrument": "drums", "thinking": True}, tmp / "e9")),
        "thinking is not supported",
    )
    expect_error(  # silently truncating would change what the model is told, unannounced
        lambda: AceStepAdapter("stemgen").build(
            ctx("stemgen", {"target_instrument": "drums", "caption": "x" * 600}, tmp / "e10")),
        "at most 512",
    )
    expect_error(  # lego without audio
        lambda: AceStepAdapter("stemgen").build(
            ctx("stemgen", {"target_instrument": "bass"}, tmp / "e5", with_audio=False)),
        "needs audio",
    )
    print("  rejects: missing/unknown track, 4B on 8 GB, bad mode, missing audio")

    assert not ({"stemgen", "arrange", "extract"} & STUBBED_OPS), (
        "stemgen/arrange/extract should route to the real AceStepAdapter, but are still stubbed"
    )
    from app.adapters.base import get_adapter
    for op in ("stemgen", "arrange", "extract"):
        assert isinstance(get_adapter(op), AceStepAdapter), op
    print("  registered: stemgen, arrange and extract all route to the ACE-Step adapter")

    print("\nSTAGE 3 (acestep config): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
