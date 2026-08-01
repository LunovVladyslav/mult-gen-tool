"""Stage 4 acceptance: a job runs from a preset name with no explicit step list (SPEC §9).

Covers expansion (the part that can go subtly wrong and produce a plausible-but-wrong pipeline)
and then actually submits one, because "expands correctly" and "runs" are different claims.

    conda run -p ./env python scripts/stage4_presets_test.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app, cfg, manager  # noqa: E402
from app.pipelines import PresetError, expand, expand_named, list_presets, load_preset  # noqa: E402

client = TestClient(app)
FFMPEG = shutil.which("ffmpeg")


def expect_error(fn, needle: str):
    try:
        fn()
    except PresetError as exc:
        assert needle in str(exc).lower(), f"wrong error: {exc}"
        return
    raise AssertionError(f"expected a PresetError containing {needle!r}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="so_preset_"))
    cfg["paths"]["daw_exchange"] = str(tmp / "exchange")

    # --- every preset SPEC Stage 4 names must exist and parse ------------------
    required = {"riff_to_arrangement", "parts_to_midi", "vocal_chain",
                "ambient_longform", "release", "analyze_reference"}
    available = set(list_presets())
    assert required <= available, f"missing presets: {required - available}"
    for name in sorted(available):
        steps = expand_named(name)
        assert steps, f"{name} expanded to nothing"
        for s in steps:
            assert "op" in s and isinstance(s.get("params"), dict), (name, s)
    print(f"  all {len(available)} presets parse and expand: {sorted(available)}")

    # --- for_each fans one declaration into one step per item ------------------
    steps = expand_named("riff_to_arrangement")
    assert [s["op"] for s in steps] == ["stemgen"] * 3, steps
    assert [s["params"]["target_instrument"] for s in steps] == ["drums", "bass", "synth"]
    # no source_step anywhere: every part conditions on the SAME riff, never on the last part
    assert not any("source_step" in s["params"] for s in steps), (
        "parts must be generated against the reference, not chained (SPEC 3.2)")
    print("  riff_to_arrangement -> 3 stemgen steps, all against the reference")

    # --- vars override, and a null var drops the key so adapter defaults apply --
    steps = expand_named("riff_to_arrangement", {"instruments": ["guitar"], "bpm": 128})
    assert len(steps) == 1 and steps[0]["params"]["target_instrument"] == "guitar"
    assert steps[0]["params"]["bpm"] == 128 and isinstance(steps[0]["params"]["bpm"], int), (
        "a lone ${var} must keep its type, not stringify")
    assert "duration" not in steps[0]["params"], "a null var must be dropped, not sent as null"
    print("  vars override; lone ${var} keeps its type; null vars are dropped")

    # --- symbolic step references survive renumbering --------------------------
    steps = expand_named("vocal_chain", {"voice_reference": "ref.wav"})
    assert [s["op"] for s in steps] == ["voice", "master"]
    assert steps[1]["params"]["source_step"] == 0, steps
    print("  vocal_chain -> voice -> master, `previous` resolved to index 0")

    steps = expand_named("ambient_longform", {"takes": 3})
    ops = [s["op"] for s in steps]
    assert ops == ["arrange"] * 3 + ["bed", "longform", "master", "visualize_long"], ops
    lf = steps[4]["params"]
    assert lf["source_steps"] == [0, 1, 2], f"all:arrange must collect every take: {lf}"
    assert lf["bed_step"] == 3, lf
    assert steps[3]["params"]["source_step"] == 0, "first:arrange"
    assert steps[5]["params"]["lufs"] == -18.0, "ambient targets -18 LUFS (SPEC 8.4)"
    # every take must share one key and tempo, or crossfades collide (SPEC 6.2/8.5)
    keys = {s["params"]["keyscale"] for s in steps[:3]}
    bpms = {s["params"]["bpm"] for s in steps[:3]}
    assert len(keys) == 1 and len(bpms) == 1, (keys, bpms)
    print("  ambient_longform -> repeat + all:/first:/previous all resolve; key and bpm fixed")

    # --- malformed presets fail at submission, not mid-run ---------------------
    expect_error(lambda: expand_named("does_not_exist"), "unknown pipeline")
    expect_error(lambda: expand({"steps": [{"op": "master",
                                            "params": {"source_step": "previous"}}]}),
                 "not an earlier step")
    expect_error(lambda: expand({"vars": {}, "steps": [{"op": "stemgen",
                                                        "for_each": "nope"}]}), "not defined")
    expect_error(lambda: expand({"steps": [{"op": "stemgen",
                                            "params": {"x": "${missing}"}}]}), "undefined")
    print("  bad preset / dangling reference / unknown var all fail up front")

    # --- and it actually runs from a name, with no steps -----------------------
    assert FFMPEG, "ffmpeg needed for the run"
    riff = tmp / "riff.wav"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "sine=frequency=196:duration=3", "-ar", "44100", "-ac", "2",
                    str(riff)], check=True, capture_output=True)

    r = client.post("/jobs", json={"pipeline": "analyze_reference",
                                   "inputs": {"reference": str(riff)},
                                   "vars": {"device": "cpu", "segment": 5}})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert [s["op"] for s in r.json()["steps"]] == ["separate"]
    deadline = time.time() + 900
    while time.time() < deadline:
        m = client.get(f"/jobs/{job_id}").json()
        if m["status"] in ("done", "failed"):
            break
        time.sleep(1.0)
    assert m["status"] == "done", m["status"]
    stems = {Path(o).stem for o in m["steps"][0]["takes"][0]["outputs"] if o.endswith(".wav")}
    assert {"vocals", "drums", "bass", "other"} <= stems, stems
    print(f"  POST /jobs with only a pipeline name ran end to end -> {sorted(stems)}")

    # a nameless, stepless job must be refused rather than silently doing nothing
    bad = client.post("/jobs", json={"inputs": {}})
    assert bad.status_code == 400 and "pipeline" in bad.json()["detail"]
    listing = client.get("/pipelines").json()["pipelines"]
    assert {p["name"] for p in listing} == available
    print("  GET /pipelines lists them; a job with neither steps nor pipeline is refused")

    print("\nSTAGE 4 (presets): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
