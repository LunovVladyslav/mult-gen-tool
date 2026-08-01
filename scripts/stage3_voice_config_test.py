"""`voice` (seed-vc) argument construction and the §8.3 guarantees — no model download.

What this can check: that the adapter builds a correct seed-vc v1 invocation, preserves the
melody by default, distinguishes transpose from correction, and refuses clearly when the target
voice is missing.

What it cannot check: conversion quality. seed-vc is zero-shot, so it needs a few seconds of a
**real target voice** — synthesising one would prove nothing. That step waits on the user.

    conda run -p ./env python scripts/stage3_voice_config_test.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.base import STUBBED_OPS, get_adapter  # noqa: E402
from app.adapters.context import StepContext  # noqa: E402
from app.adapters.rvc import RvcAdapter  # noqa: E402


def ctx(params: dict, tmp: Path, with_source=True) -> StepContext:
    take = tmp / "take_01"
    take.mkdir(parents=True, exist_ok=True)
    src = tmp / "vocal.wav"
    src.write_bytes(b"x")
    return StepContext(
        op="voice", params=params, job_dir=tmp, take_dir=take,
        inputs={"reference": src} if with_source else {},
        log_file=tmp / "x.log", timeout_sec=60,
    )


def args_of(spec) -> dict:
    """seed-vc takes `--flag value` pairs throughout."""
    return {spec.argv[i]: spec.argv[i + 1] for i in range(0, len(spec.argv) - 1, 2)}


def expect_error(fn, needle: str):
    try:
        fn()
    except ValueError as exc:
        assert needle in str(exc).lower(), f"wrong error: {exc}"
        return
    raise AssertionError(f"expected a ValueError containing {needle!r}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="so_voice_"))
    voice_ref = tmp / "target_singer.wav"
    voice_ref.write_bytes(b"x")

    assert "voice" not in STUBBED_OPS, "voice should be served by the real adapter now"
    assert isinstance(get_adapter("voice"), RvcAdapter)
    print("  voice routes to the real seed-vc adapter")

    spec = RvcAdapter().build(ctx({"voice_reference": str(voice_ref)}, tmp / "a"))
    a = args_of(spec)
    assert a["--target"].endswith("target_singer.wav"), a
    assert a["--source"].endswith("vocal.wav"), a
    assert spec.tool == "rvc" and spec.expect_outputs == "*.wav"
    print("  builds a seed-vc v1 invocation: --source, --target, --output")

    # §8.3 depends on the melody surviving; without f0 conditioning a sung line loses its tune.
    assert a["--f0-condition"] == "true", "singing must preserve the pitch contour by default"
    assert a["--semi-tone-shift"] == "0", "no transposition unless asked"
    print("  f0 conditioning on by default (SPEC 8.3), no transposition unless asked")

    # transpose is range fitting, and must be reported as such rather than as correction
    spec2 = RvcAdapter().build(
        ctx({"voice_reference": str(voice_ref), "transpose": -3}, tmp / "b"))
    assert args_of(spec2)["--semi-tone-shift"] == "-3"
    joined = " ".join(spec2.preamble)
    assert "NOT correction" in joined, "transpose must be distinguished from pitch correction"
    assert "out-of-tune input stays out of tune" in joined, "SPEC 8.3 must be stated in the log"
    print("  transpose recorded as range fitting; 8.3 warning present in every run")

    # turning the melody off is legal but must be loud about it
    spec3 = RvcAdapter().build(
        ctx({"voice_reference": str(voice_ref), "f0_condition": False}, tmp / "c"))
    assert any("WARNING" in n and "melody" in n for n in spec3.preamble)
    print("  disabling f0 conditioning warns explicitly")

    # --- refusals, before any model is loaded ---------------------------------
    expect_error(lambda: RvcAdapter().build(ctx({}, tmp / "e1")), "voice_reference")
    expect_error(
        lambda: RvcAdapter().build(ctx({"voice_reference": str(tmp / "nope.wav")}, tmp / "e2")),
        "not found")
    expect_error(
        lambda: RvcAdapter().build(
            ctx({"voice_reference": str(voice_ref)}, tmp / "e3", with_source=False)),
        "needs audio")
    print("  refuses missing target voice / missing file / missing source up front")

    print("\nSTAGE 3 (voice config): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
