# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**Studio Orchestrator** — a local, single-worker job system that chains ACE-Step 1.5, RVC, Demucs, and basic-pitch (plus matchering and ffmpeg) into a pipeline: guitar riff (or drone) → stems, MIDI, converted vocals, master, upload-ready video. It is a **control surface, not a DAW and not a plugin**. Mixing and MIDI editing stay in Cubase AI 15.

`SPEC.md` is the full, authoritative reference. **This file is only the short always-loaded rules.**

## Repository status

**Stage 3 nearly complete.** Stages 1–2 are done and verified. Real and tested on audio: `stemgen`/`arrange` (ACE-Step 1.5), `transcribe` (basic-pitch), `master` (matchering + ffmpeg `loudnorm`, LUFS verified independently), `visualize`/`visualize_long` (ffmpeg), `separate` (Demucs `htdemucs_ft`, four stems, 1829 MB peak — a quarter of ACE-Step's). `voice` (seed-vc) is registered and its arguments are tested, but **no conversion has been run** — zero-shot still needs a real clip of the target voice, which only the user can supply. Still stubbed: `bed`, `longform` (both implement the §8.5 algorithm, which is more than a command to wrap), `train_lora` (Stage 8).

**The SPA is cancelled, not deferred** (SPEC §9 Stage 5, amended; Stage 6/Tauri went with it). The control surface is REAPER. The SPA's requirements moved rather than vanished — and the one it called "the central feature, not an extra", a take switcher on the lane, is **native REAPER takes**: `variants: N` on a step runs it N times with distinct seeds, each appending a take (§6.3), and the ReaScript loads them onto one item via `InsertMedia(file, 3)` so `T` cycles them. `POST /export?all_takes=true` returns every take's file; the generated `.RPP` always shows only the selected ones, or variants would stack at the same position.

**A job id is a second-resolution timestamp plus two random bytes, and the directory is now
claimed exclusively.** `create_job` used `mkdir(exist_ok=True)`, so a collision was *silent* —
the second job adopted the first one's folder and overwrote its manifest, and the symptom was a
caller polling its own job id and being told about someone else's steps. Measured: at 10 jobs a
second the odds are 0.1%, but a test suite mints them in bursts (252 in one second here) where
it reaches ~40%. Real generations are minutes apart, so this only ever bit test runs.

**Windows sharing violations hit `manifest.json` on both sides.** `os.replace` raises PermissionError (WinError 5) when anything holds the destination open, so `Workspace.load()` *and* `save()` both retry with backoff. Guarding only the read side left the worker dying mid-job with `step: pending` and zero takes — intermittently, roughly one suite run in three, and invisibly until `_fail()` started writing tracebacks to `logs/job.log`. If a job ever fails with no takes, read that file first.

**Stage 4 (presets) is done** — `app/pipelines.py` expands YAML in `pipelines/` into the same `steps` list a caller could write by hand, once at submission, so the manifest records concrete steps and editing a preset later cannot change what a finished job did. Expansion supports `vars` (overridable per job via `JobRequest.vars`), `${var}` substitution where a lone reference keeps the value's type and a null one drops the key so adapter defaults apply, `for_each`, `repeat`, and step references resolved by naming convention — **any param ending `_step` / `_steps`** takes `previous`, `first:<op>`, `last:<op>`, `all:<op>` or an int. `ambient_longform` expands correctly but cannot finish: `bed` and `longform` are stubs. Check `STUBBED_OPS` in `app/adapters/base.py` rather than assuming.

**Measured VRAM peaks** (physical 8151 MB, `vram_budget_mb` 7168 — deliberately left as-is): ACE-Step `stemgen` **7735–7805 MB**, under 5% headroom; Demucs `separate` 1829 MB; everything else negligible. Treat the budget figure as aspirational, not a guarantee — a longer take or `batch_size > 1` will OOM.

**Two tool-invocation hazards this machine actually hit.** pip's generated `*.exe` console shims can be blocked by **Windows Device Guard** — `basic-pitch.exe` was, mid-session, after working all day; wrappers therefore call `scripts/basicpitch_cli.py` through `python` instead. And in PowerShell 5.1, redirecting a native command's stderr (`*> $null`, `2>&1`) turns its output into an error record and misreports success — capture stdout into a variable instead of trusting `$LASTEXITCODE` after a redirect.

Tests that need a stub op assert which ops they rely on and tell you where to move them when those become real; keep that habit when registering the next adapter.

**`source_step` resolves to the upstream *audio*, not `outputs[0]`.** Outputs are sorted, and a step usually writes non-audio alongside its take — an ACE-Step take leads with `acestep_config.toml`, which `transcribe` would have received as its input file. Bugs like this only appear once two real ops are chained, so `scripts/stage3_chain_test.py` exists; its `SO_CHAIN_FAKE=1` mode checks that routing in seconds without a GPU.

`app/analysis.py` fills the §6.2 fields that only exist once audio does (`duration_sec`, `bpm_measured`, `bpm_drift`, `key`) by running `scripts/analyze_audio.py` as a subprocess in the **basicpitch** env, which already has librosa — the orchestrator still imports nothing audio-related (§3.1). Analysis never fails a step: an unmeasured take is still a good take. `key` is a Krumhansl-Schmuckler *estimate* — advisory, and §8.5 should treat it as such. Adapters may implement an optional `finalize(ctx, outputs)` to rename tool output to the §5 contract name (ACE-Step emits a UUID).

**Shared adapter types live in `app/adapters/context.py`, not `base.py`.** `base.py` imports the concrete adapters in order to register them, so an adapter importing `StepContext` from there closes an import cycle (it did, and the tests caught it).

**Verify a tool's real CLI before writing its adapter** — never write flags from memory. Two Stage 3 findings came directly from doing so, and both are now guarded:
- **Shallow import checks lie.** `import demucs` succeeded while `python -m demucs` was broken by a missing numpy, so doctor reported green for an unusable env. `config.toml` `imports` must name the module the tool actually *executes* (`demucs.separate`, `basic_pitch.inference`).
- **Exit codes lie.** basic-pitch 0.4.0 catches its own exceptions, writes nothing, and exits **0**. Adapters therefore declare `expect_outputs` on the `CommandSpec`; `jobs.py` fails the step (exit `125`) when a zero-exit run produced none of them. Keep declaring it for every new adapter.
- **Any `input()` in a vendor CLI is a trap, and one workaround is not enough.** ACE-Step has *two*: no `-c` opens a setup wizard, and `thinking=true` calls `input()` **mid-generation** to have a human edit the prompt — that one fires despite `-c`, after the models have loaded (observed at 5255 MB peak). `thinking` defaults to `gpu_config.init_lm_default`, which is `True` for this card's tier, so the batch-hostile path is the *default* here. Grep a new tool for `input()` before trusting it, and prefer failing in `build()` over discovering it minutes in.
- **The orchestrator owns the seed.** It writes the seed into the tool's config *and* the take, and forces `use_random_seed = false`. Left to itself ACE-Step picks its own, and the manifest records a number the run never used — which silently breaks the one thing §6.2 calls "the only way to reproduce a good take".
- **Calibrate a threshold against its measurement's noise floor.** `bpm_drift_pct_threshold` was 1.0 until a *perfect* synthesized click measured 0.94% drift — the estimator's own error, not the audio's. Anything at or below that flags flawless takes. It is 2.5% now, with the numbers recorded in `config.toml`; don't lower it without re-measuring.
- **`bpm_drift` folds octave errors, and must.** A strings take generated at a perfect 128 measured 63.92 — half time, because a legato pad gives a beat tracker no onsets to lock to. Raw, that is 50% "drift" and §6.2 would condemn a flawless take on every pad. `bpm_drift_pct` therefore measures against the nearest of ×1/×2/÷2/×3/÷3 and `octave_factor` records which one, logged whenever it is not ×1. Genuine drift still registers — it appears as a small offset from the nearest octave, never as a clean ×2.
- **ACE-Step's CLI defaults are tuned for *turbo* + interactive; `stemgen` is *base* + batch.** Every default must be checked against the checkpoint class rather than accepted. Three were wrong in a row, and none failed loudly — they just degraded the audio: `inference_steps` 8 (turbo) where base needs **32-100**; `shift` 3.0 (turbo) where base needs **1.0**, and their docs note `shift` is *not* auto-corrected by the pipeline the way `guidance_scale` is; `thinking` True (the tier3 default) which triggers a mid-run `input()`. `app/adapters/acestep.py` pins the base-model values and the config test fails if a turbo value reappears.
- **Read all of a CLI's validations at once.** Grepping every `parser.error()` in `cli.py` surfaced the missing `caption` (required for `lego`/`cover`/`repaint`/`complete`) *and* the `repaint` bounds rule (`end` must exceed `start`, or be exactly `-1`) in one pass — the second would otherwise have waited for the first repaint job to fail.

Stage 0 (the user's manual walkthrough for real timings/VRAM) is still in progress and may amend Sections 5–6.

### Commands

```bash
python scripts/doctor.py                                  # env gate (base interpreter; needs 3.11+)
conda run -p ./env python scripts/stage2_smoke.py          # orchestrator mechanics (stub ops)
conda run -p ./env python scripts/stage3_transcribe_smoke.py  # real basic-pitch, real MIDI
conda run -p ./env python scripts/stage3_liar_guard.py     # exit-0-with-no-output must fail
conda run -p ./env python scripts/stage_reaper_export_test.py  # .RPP generation (no REAPER needed)
conda run -p ./env python scripts/stage_reaper_api_test.py     # the API path the ReaScript uses
conda run -p ./env python scripts/stage_reaper_ui_test.py      # every ReaScript's draw loop, headless
conda run -p ./env python scripts/stage3_analysis_test.py      # §6.2 measurement vs known tempo
conda run -p ./env python scripts/stage3_master_test.py        # LUFS target, measured independently
conda run -p ./env python scripts/stage3_video_test.py         # visualize + the §8.6 loop rule
conda run -p ./env python scripts/stage3_separate_test.py      # Demucs contract (synthetic mix, §3.2)
conda run -p ./env python scripts/stage3_voice_config_test.py  # seed-vc args + §8.3 guarantees
conda run -p ./env python scripts/stage4_presets_test.py       # preset expansion + a real run
conda run -p ./env python scripts/stage5_variants_test.py      # variants -> takes, seeds, export
SO_CHAIN_FAKE=1 conda run -p ./env python scripts/stage3_chain_test.py  # step->step wiring, no GPU
conda run -p ./env python scripts/stage3_chain_test.py         # real stemgen->transcribe (slow)
conda run -p ./tools/acestep/env python scripts/acestep_fetch_models.py  # checkpoints (several GB)
conda run -p ./env uvicorn app.main:app --reload           # run the API on :8000
```

`stage2_smoke.py` deliberately uses ops that are still stubs, so it keeps testing takes/rerun/export as real adapters land; it asserts this and tells you to move it when those ops become real.

`conda` is **not on PATH** — it is resolved from `[bin].conda` in `config.toml`
(`C:\Users\vlady\miniconda3\Scripts\conda.exe`), or use its full path in a shell. Tool
wrappers read `CONDA_EXE`, which `LocalRunner` sets. Build tool envs from **conda-forge**
(`-c conda-forge --override-channels`) — the Anaconda defaults channels are ToS-gated. See `SETUP.md`.

### Env status (`doctor.py`)

**All six green.** `acestep` (Python 3.11, torch **2.7.1+cu128** — upstream's pin, verified on sm_120 with a real GPU matmul), `rvc` (torch 2.11.0+cu128), `demucs` (torch 2.11.0+cu128), `basicpitch` (onnxruntime), `matchering`, `video`/ffmpeg.

**The `rvc` slot runs seed-vc, not RVC** — §11's substitution, taken because `rvc-python` pins `fairseq==0.12.2` *and* `numpy<=1.23.5`, which cannot coexist with this stack. seed-vc needs only `torch>=2.1` (the cu128 build stands) and is **zero-shot**: a few seconds of the target voice replace training a model. Use **v1** (`scripts/seedvc_cli.py`), never v2 — v1 has `--f0-condition` and `--semi-tone-shift` for singing; v2 drops them for speech options. §8.3 is unchanged by the swap: the F0 contour passes through, so pitch correction still belongs *before* `voice`, in REAPER.

Two doctor gotchas already fixed, both worth knowing before adding a tool: a **checkout is not an installed package** — `acestep` only imports with the repo on `PYTHONPATH` (`cwd` alone does nothing, because `python /abs/_probe.py` puts the *script's* dir on `sys.path[0]`), so `[[tools]]` entries with `repo` are probed that way. And `torchcodec` resolved to a **cu130** build against cu128 torch; imports are fine, but suspect it first if audio decoding misbehaves at runtime.

**ACE-Step 1.5 is checked out at `C:\Users\vlady\Desktop\ace\ace-step-1.5\ACE-Step-1.5`** (`config.toml` → `[[tools]] acestep.repo`, reaching the wrapper as `ACESTEP_REPO`). Its interface is documented from source in the `app/adapters/acestep.py` docstring; the essentials:
- `cli.py` has **no generation flags** — everything is a TOML key passed via `-c`. **Without `-c` it opens an interactive wizard**, which in a subprocess would hang until the timeout.
- `stemgen` → `task_type="lego"` + `lego_track`; `arrange` → `text2music`/`cover`/`repaint`; `extract` → `extract` + `extract_track`. The riff goes in **`src_audio`**, not `reference_audio`.
- **`lego` and `cover` are not interchangeable, and confusing them looks like a broken model.** Their docs: `lego` = "generate a specific instrument track **in context of** existing audio" — the model writes its *own* notes alongside yours; `cover` = "**transform** existing audio while **maintaining structure**" — your notes, new timbre. Asking `lego` to re-voice a melody returns a *different* melody, and is behaving correctly. The panel exposes this as "Add a new part" vs "Transform this part".
- **ACE-Step supports 10–600 s and nothing shorter** (`constants.py` `DURATION_MIN`/`DURATION_MAX`; their docs add "Short clips: 10-20 seconds minimum"). Below ten seconds it returns audio that stops a third of the way through, ignores the requested instrument, and sounds smeared. Every early take here was 7.5–8 s — the REAPER item's own length, passed through unchecked — and *every* symptom chased for hours (wrong timbre, drifting pitch, mushiness) had this single cause underneath it. The adapter now raises a sub-minimum request to 10 s and says so in the log; over 600 s is refused.
- **Three upstream defaults actively sabotage a control surface, and none fail loudly:**
  - `use_cot_caption=True` replaces the caption with the LM's paraphrase **unconditionally** (`dit_input_caption = lm_generated_metadata.get("caption", …)`, no guard for whether the user wrote one). Forced **off**. Note `skip_lm_tasks = {cover, repaint, extract}` — `lego` is *not* in it, so this bit `stemgen` specifically.
  - `cover_noise_strength=0.0` is documented as "pure noise (no cover)", i.e. `cover` ignores the source and behaves like text2music. Defaulted to **0.7**.
  - `inference_steps=8` / `shift=3.0` are turbo values on a base-only task (see below).
  Metadata is the exception and is safe: `bpm`/`keyscale`/`timesignature`/`duration` are only filled in when the field is empty, so values imported from REAPER are never overridden.
- **`extract` is diffusion, not separation** (§5, amended). It generates a plausible isolated take rather than cutting one out — `separate`/Demucs is what you want for clean stems. `extract` earns its place on vocabulary: twelve named instruments against Demucs's four, so anything Demucs folds into `other` can be named. §3.2's third-party-only rule applies to it for the same artifact-compounding reason.
- Their `gpu_config.py` puts DiT **XL (4B) at 9.0 GB of weights**, so it cannot fit this 8 GB card — SPEC §11 confirmed with vendor numbers. Base DiT is 4.7 GB; a 7.96 GB card is their "tier3", whose defaults (CPU offload for DiT and LM, INT8) the adapter mirrors.
- That env needs **Python 3.11 + torch 2.7.1+cu128**, unlike every other tool env (Python 3.10 + torch 2.11). Verify sm_120 right after installing torch, before pulling anything else.

The adapter is written and unit-tested (`scripts/stage3_acestep_config_test.py`) but **deliberately not registered** — see `_register_real_adapters` in `app/adapters/base.py` for the one-line activation once the env is green.

Two interpreters, deliberately: the **orchestrator env** (`./env`, Python 3.12, FastAPI/pydantic) runs the app; `doctor.py` runs in the dependency-light **base** interpreter so it works before any env exists.

## How to work in this repo

- Read `SPEC.md`, but **not all of it every session.** Load **one build stage** (Section 9) together with **Sections 2–7**, plus the **Section 8** domain rules for whatever ops that stage touches (§8 changes validation logic, defaults, and warnings — it is not optional detail).
- **Contracts in Sections 5–7 are frozen** (operation registry, data contracts, runner contract). If a change looks necessary, **stop and ask** — never edit them silently.
- One stage per session; a stage is complete only when its acceptance criterion (end of each Section 9 subsection) passes.

## Non-negotiable invariants (never violate, at any stage)

Full reasoning lives in SPEC.md §3, §7, §10. The short version:

- **Subprocess only.** The orchestrator never `import`s an ML tool. Each tool runs as a `subprocess` through its own env and `run.ps1`/`run.sh` wrapper. Reasons are hard: dependency isolation + deterministic VRAM release on process exit (`torch.cuda.empty_cache()` is not reliable at 8 GB). (§3.1)
- **One worker, strictly sequential.** No concurrency, ever — at 8 GB it OOMs instead of speeding up. (§7)
- **Takes append, never overwrite.** Every step writes `output/<step>/take_NN/`; re-running a step adds a take. Downstream steps read the upstream step's `selected_take`. (§6.3)
- **Manifest is written after every step**, not at job end — crash-time diagnostics are the whole point. (§6.2)
- **Adapters are location-agnostic.** No branching on local vs remote inside an adapter; that means the abstraction was built wrong. (§7)
- **Demucs (`separate`) is third-party reference material only** — never run it on the user's own generated audio. (§3.2)
- **The DAW is never driven live.** The DAW is **REAPER** (amended — §3.3/§3.4 supersede the old Cubase rule). No OSC, no attaching to a running session. Exchange is file-based: the shared folder is the DAW-agnostic baseline and must work with no DAW installed; an optional generated `.RPP` places takes on named tracks. REAPER may call *our* API (a ReaScript client), but **no orchestrator logic lives in Lua**, and REAPER is never a hard dependency.
- **Stems cannot be generated from MIDI.** ACE-Step has zero MIDI support; it conditions on audio + text + bpm/key/timesig. MIDI parts must be rendered to audio first — REAPER does that, not the orchestrator. (§8.9)

**ReaScripts are testable, and now tested.** They only run inside REAPER, where a mistake is a
modal error mid-session — so `reaper/test_imgui_headless.lua` mocks ReaImGui and REAPER and
executes the whole widget tree, clicking one control per frame and walking every combo so
branches behind a button actually draw. Its symbol table is read from ReaImGui's **own API
dump** — a hand-written list would have to be right to be useful.

**ReaImGui serves a different symbol set per requested API version, and the dump documents only
the newest.** A bordered child is `ChildFlags_Border` at 0.9 and `ChildFlags_Borders` at 0.10;
the panels requested `'0.9'`, I checked the name against the 0.10 dump, and it crashed on the
first draw while the harness called it clean. Everything is now on **`require 'imgui' '0.10'`**
(installed: 0.10.0.5), the harness parses each symbol's *since* version and refuses anything
newer than the script asked for, and it **exits rather than validating a script whose API
version the dump does not describe** — a green light against the wrong surface is worse than no
test. `scripts/stage_reaper_ui_test.py` drives
it over five states with fixtures built from the pydantic models. It found a real one
immediately: the panel's **Check** button called `msg()`, defined only in the *dialog* script,
so it raised a modal error every press. Three lessons worth keeping: the first version of the
harness passed every mutant, because without simulated clicks the log viewer never drew —
**verify a new test by breaking the code on purpose**; a mock that is too crude produces
failures the user could never hit (`Master_GetTempo` returning nil), so functions that always
return a number must return one; and **every ImGui stack must be balance-checked**, not just
Begin/End — an unbalanced `PushStyleColor` silently tints whatever draws next.

`reaper/` holds the ReaScript control surface (see its README). It drives `curl.exe` via `reaper.ExecProcess` because Lua has no HTTP, and gets results through `POST /export` (absolute paths) rather than being told the workspace layout. **`inputs` accept absolute paths** — `Workspace._ingest_inputs` copies them into the job and keeps the manifest relative, which is what lets any local client hand over a file it already has.

`app/exporters/reaper.py` writes the `.RPP`. Its format was read off a real REAPER 7.78 project, not from memory — keep it that way. **`.RPP` stores MIDI as inline events, not as file references**, so the exporter places audio only and names any skipped `.mid` in the project notes; embedding MIDI needs a `.mid` → RPP-event converter and its own verification. Export copies files first and generates the project after, so a project-writing failure can never cost the user their takes.
- **No Celery, no local Docker, no database.** `manifest.json` on disk is the source of truth. (§10)

## Environment (the dominant constraint)

- GPU: RTX 5070 Laptop, Blackwell, **sm_120**, **8 GB VRAM**. 8 GB VRAM drives every design decision below it.
- **Install torch for cu128 _first_, before any other dependency, in every tool env.** Most tools' `requirements.txt` pull a cu126 torch build that will not run on sm_120; if anything else installs first, pip resolves torch back to an incompatible build.
- Per-tool environments use **conda** — one env per tool under `tools/<name>/`, each with its own `requirements.txt` and wrapper.
- `scripts/doctor.py` (Stage 1) must check `torch.cuda.get_device_capability()` **explicitly** and fail with a clear message rather than crashing later inside a model.

## Operations map to adapters many-to-one

An **adapter wraps a tool; an operation is a contract unit** (§5). Several operations can share one adapter. In particular the **`acestep` adapter serves `stemgen`, `arrange`, and any other ACE-Step 1.5 mode** — one repository, one environment, one CLI, differing only by **mode and checkpoint** (`stemgen` is ACE-Step 1.5's ControlNet/LoRA stem mode). So there is **no separate StemGen tool** — do not create one; add new ACE-Step capabilities as new ops routed through the single `acestep` adapter.
