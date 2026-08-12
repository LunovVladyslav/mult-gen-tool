# SPEC.md — Studio Orchestrator

Technical specification for AI coding agents working on this repository.

## How to use this file

- `CLAUDE.md` holds the short always-loaded rules. This file is the full reference.
- Load **one build stage at a time** (Section 9) together with Sections 2–7. Do not read the whole file into context every session.
- Contracts in Sections 5–7 are frozen. If a change seems necessary, stop and ask — do not alter them unilaterally.

---

## 1. Purpose

A local, semi-automated music production pipeline. It chains five ML tools into one controllable job system that takes a recorded guitar riff (or ambient drone) and produces stems, MIDI, converted vocals, a master, and an upload-ready video.

It is **not** a DAW and **not** a plugin. It is a control surface: it removes the blank page and the manual work of running five tools by hand and tracking which output came from where.

The DAW (REAPER) remains the place where mixing and MIDI editing happen.

---

## 2. Environment constraints

| | |
|---|---|
| GPU | RTX 5070 Laptop, Blackwell, compute capability **sm_120**, **8 GB VRAM** |
| RAM | 32 GB |
| OS | Windows (primary) |
| DAW | REAPER — **ReaScript (Lua/EEL/Python), text `.RPP` project format, OSC** |

**Critical:** most of these projects' `requirements.txt` files install torch built for cu126, which will not run on sm_120. In every tool venv, install torch for **cu128 before** any other dependency, otherwise pip will resolve it back to an incompatible build.

`scripts/doctor.py` must check `torch.cuda.get_device_capability()` explicitly and fail with a clear message rather than crashing later inside a model.

8 GB VRAM is the dominant constraint. Every design decision below follows from it.

---

## 3. Non-negotiable architecture

### 3.1 ML tools run as subprocesses, never as imports

The orchestrator process must never `import` ACE-Step, RVC, Demucs, or basic-pitch. All invocation goes through `subprocess`.

Two reasons, both hard:

1. **Dependency conflicts.** ACE-Step pins its own transformers version, RVC requires fairseq, Demucs has its own torchaudio requirements. A single venv cannot satisfy all of them.
2. **Deterministic VRAM release.** Process exit returns memory to the driver. `torch.cuda.empty_cache()` is not reliable enough at 8 GB.

Each tool lives in its own venv under `tools/<name>/` with its own `requirements.txt` and a `run.ps1` / `run.sh` wrapper that activates the venv and forwards arguments.

An adapter's only job is to build a command spec and map file paths. No audio processing logic in the orchestrator.

### 3.2 Generate parts, do not separate a mix

The naive approach — generate a full mix, then split it with Demucs — compounds artifacts twice: diffusion smears transients, then separation adds bleed and phase issues.

**StemGen** generates each stem natively, conditioned on a reference track. Given the user's riff, it returns a complementary part.

`separate` (Demucs) stays in the system but is used **only for third-party material** (reference analysis). It must not appear in any preset that processes the user's own recordings.

### 3.3 The DAW is never driven live — exchange is file-based

*Amended: the DAW is REAPER, not Cubase. The original rule said "the DAW is not automated" for one
reason — Cubase has no ReaScript equivalent. REAPER does, so that premise no longer holds. What the
rule actually protected still does, and is kept below.*

**The orchestrator never drives a running DAW session.** No OSC, no live control surface, no
attaching to an open project. What it does instead is **write files the DAW opens**:

1. **Shared folder** (baseline, DAW-agnostic) — selected takes copied to the exchange folder. This
   path must keep working with no DAW installed, and is never removed.
2. **`.RPP` project** (optional, REAPER) — a generated REAPER project placing each selected take on
   its own named track at the right tempo. Text format, so it is inspectable and diffable, requires
   no running REAPER, and is testable headless.

REAPER may drive the orchestrator in the other direction (Section 3.4) — that is REAPER calling our
API, not us automating REAPER.

Rationale for staying file-based: live-DAW automation is brittle across DAW updates, untestable in
CI, and couples the core to one vendor. Generating a project file gives the same result with none of
that. `.RPP` is community-documented rather than official, so a generator must be verified against a
real REAPER, not trusted from spec alone.

### 3.4 REAPER may act as a control surface

REAPER can start jobs: a ReaScript collects context (selected items, time selection, tempo, key,
track names), renders any MIDI to audio *inside REAPER* — ACE-Step conditions on audio, never MIDI
(Section 8.9) — and POSTs a job to the orchestrator API, then imports the results back onto tracks.

Constraints:

- The ReaScript is a **client of the public API** (Section 9, Stage 2). It gets no special endpoints
  and no privileged access; anything it can do is doable from the SPA or curl.
- **No orchestrator logic lives in Lua.** The script gathers context, calls the API, and places
  files. Operation semantics, takes, and the manifest stay server-side.
- The system must remain fully usable **with REAPER absent** — this is an entry point, not a
  dependency.

---

## 4. Repository layout

```
studio-orchestrator/
├── CLAUDE.md
├── SPEC.md
├── config.toml
├── app/
│   ├── main.py            # FastAPI, thin
│   ├── jobs.py            # queue, state machine, worker
│   ├── workspace.py       # job folders, manifest, takes
│   ├── schemas.py         # pydantic contracts
│   ├── runners/
│   │   ├── base.py        # Runner interface
│   │   ├── local.py       # subprocess
│   │   └── remote.py      # rsync + ssh (Stage 8)
│   ├── providers/
│   │   └── vastai.py      # instance lifecycle (Stage 8)
│   └── adapters/
│       ├── base.py  acestep.py  rvc.py  demucs.py
│       ├── basicpitch.py  matchering.py  video.py
├── tools/                 # one venv per ML tool
├── pipelines/             # YAML presets
├── ui/                    # React SPA (Stage 5) → Tauri (Stage 6)
├── assets/                # artwork + license registry
├── datasets/              # training material (Stage 9)
├── scripts/doctor.py
└── workspace/<job_id>/
    ├── input/
    ├── logs/
    ├── manifest.json
    └── output/<step>/take_01/ take_02/ ...
```

---

## 5. Operation registry

Fixed vocabulary. Extended only by editing this file.
Operations map to adapters many-to-one. An adapter wraps a tool; an operation is a contract unit. The acestep adapter serves stemgen, arrange, and any other ACE-Step 1.5 mode — they share one repository, one environment, and one CLI, differing only by mode and checkpoint.

| op | input | output | notes |
|---|---|---|---|
| `stemgen` | reference audio + `target_instrument` | `stems/<instrument>.wav` | primary operation |
| `arrange` | audio (opt.) + prompt + lyrics (opt.) | `arrangement.wav` | modes: `text2music`, `singing2accom`, `repaint` |
| `voice` | audio | `voice_converted.wav` | timbre only — see 8.3 |
| `transcribe` | audio (**a stem, not a mix**) | `midi/<name>.mid` | warn if input looks like a mix |
| `separate` | audio | `stems/{vocals,drums,bass,other}.wav` | Demucs; third-party material only |
| `extract` | audio + `target_instrument` | `stems/<instrument>.wav` | *generative* isolation — see below |
| `bed` | audio | `bed.wav` | seamless background layer |
| `longform` | list of takes | `longform.wav` | see 8.5 for the algorithm |
| `master` | audio + reference (opt.) | `master.wav` | LUFS target is a parameter |
| `visualize` | audio + image | `video.mp4` | short form |
| `visualize_long` | audio + image | `video.mp4` | loop + `stream_loop`, see 8.6 |
| `train_lora` | dataset | LoRA weights | runs remote (Stage 8) |

`stemgen` is called N times against the same reference with different `target_instrument`. Each call is its own step with its own takes.

**`extract` versus `separate` — they are not alternatives.** `separate` is Demucs, a dedicated
separation model: it cuts an existing mix into four fixed stems and invents nothing.
`extract` is ACE-Step's `extract` task, and it is **diffusion** — it does not surgically isolate a
part, it *generates a plausible isolated take* of the instrument it hears. Consequences:

- For clean stems, use `separate`. `extract` will sound convincing and still not be what was
  actually played.
- `extract` earns its place on **vocabulary**: twelve named instruments (guitar, keyboard,
  strings, synth, brass, woodwinds, percussion, fx, …) against Demucs's four. Anything Demucs
  folds into `other`, `extract` can name.
- The §3.2 warning applies to it as well, and for the same reason: running it on generated audio
  compounds diffusion artifacts twice. Reference material and real recordings only.
- Base checkpoint only, like `stemgen` — upstream restricts `lego`/`extract`/`complete` to base.

---

## 6. Data contracts

Frozen as of Stage 2.

### 6.1 Job request

```json
{
  "pipeline": "riff_to_arrangement",
  "inputs": { "reference": "input/riff.wav" },
  "steps": [
    { "op": "stemgen", "params": { "target_instrument": "drums", "decoder": "2b" } },
    { "op": "stemgen", "params": { "target_instrument": "bass" } },
    { "op": "transcribe", "params": { "source_step": 0 } }
  ]
}
```

`steps` may be omitted when `pipeline` names a preset.

### 6.2 Manifest step

Written to `manifest.json` **after each step**, not at the end of the job.

```json
{
  "op": "stemgen",
  "status": "done",
  "params": { "target_instrument": "drums" },
  "selected_take": 2,
  "takes": [
    {
      "n": 1,
      "outputs": ["output/stemgen_drums/take_01/drums.wav"],
      "seed": 12345,
      "key": "Am",
      "duration_sec": 96,
      "vram_peak_mb": 6100,
      "bpm_measured": 128.4,
      "bpm_drift": 0.31,
      "host": "local",
      "cost_usd": 0.0,
      "exit_code": 0,
      "log": "logs/01_stemgen_drums_t1.log"
    }
  ]
}
```

Required fields and why they exist:

- `vram_peak_mb` — primary diagnostic signal at 8 GB
- `seed` — the only way to reproduce a good take
- `bpm_measured` / `bpm_drift` — diffusion does not hold a click perfectly; drift above the configured threshold means the take is unusable for MIDI replacement, and the UI must flag it
- `key` — required by `longform`; takes in different keys collide across a crossfade and no fade length hides it
- `host` / `cost_usd` — populated by the remote runner

### 6.3 Takes

Implemented from Stage 2, not retrofitted.

- Every step writes to `output/<step>/take_NN/`
- Re-running a step **appends** a take; it never overwrites
- Downstream steps read the upstream step's `selected_take`
- Generative steps will realistically be run 5–10 times per track

### 6.4 Job states

`queued → running → done | failed | cancelled`

On failure the workspace is preserved intact for inspection.

---

## 7. Runner contract

```
Runner.execute(command_spec, input_files) -> (exit_code, output_files)
```

`LocalRunner` implements this via subprocess. `RemoteRunner` (Stage 8) implements the same interface via rsync + ssh.

Requirements:

- per-step timeout from config
- stdout/stderr streamed to a log file, **not buffered in memory** (ACE-Step is verbose)
- non-zero exit code fails the job
- **exactly one worker; steps run strictly sequentially**

Concurrency is prohibited. At 8 GB it produces OOM rather than speedup.

**An adapter must never know whether it runs locally or remotely.** A branch on execution location inside an adapter means the abstraction was built wrong.

---

## 8. Domain rules that affect implementation

These are not style preferences. They change validation logic, defaults, and warnings.

**8.1 Transcription requires stems.** `transcribe` on a full mix produces unusable MIDI. If the input path or metadata suggests a mix, emit a warning to the log.

**8.2 Transient vs sustained material.** Diffusion models render sustained content well and smear transients. Percussive and lead material is transcribed to MIDI and replayed through a VSTi; pads and textures stay as audio. Presets should reflect this split.

**8.3 RVC does not fix pitch.** It extracts the F0 contour from the input and passes it through, replacing timbre only. An out-of-tune input yields an out-of-tune output. Pitch correction is an external step that happens **before** `voice`, never after. Document this in the adapter docstring.

**8.4 Master loudness is a parameter, not a constant.** Default −14 LUFS integrated for regular tracks (YouTube attenuates louder masters without any gain in perceived loudness). Ambient and sleep presets use −18 to −20 LUFS.

**8.5 `longform` is an algorithm, not concatenation.** Simple looping becomes audible after roughly fifteen minutes.

```
1. 8–12 takes of 3–5 min: same prompt, fixed key and bpm, different seeds
2. analyze each: key, LUFS, spectral centroid
3. order by spectral proximity — adjacent segments must not jump in brightness
4. equal-power crossfades, 20–40 s
5. continuous bed layer across the entire output
6. slow global filter automation over the full duration
```

Step 5 is the critical one: a continuous background layer masks the joins. Without it crossfades stay audible even at 40 seconds.

**8.6 Long-form video cannot be rendered frame by frame.** Two hours at 30 fps is 216,000 frames; headless rendering would take longer than the video runtime. Render a seamless 30–60 s loop (first and last frame identical — motion must reverse, not cycle), then `ffmpeg -stream_loop`. Budget real time and multi-GB output for encoding.

**8.9 Stems cannot be generated from MIDI directly.** ACE-Step 1.5 has **no MIDI support at all** —
verified by source inspection, zero references in its Python. It conditions on **audio**
(`src_audio`), **text** (caption/lyrics), and **musical metadata** (`bpm`, `keyscale`,
`timesignature`). A MIDI-driven part therefore takes one extra hop:

```
MIDI --(render through a VSTi)--> audio --(stemgen / lego)--> complementary stems
```

REAPER performs the render, since that is where the MIDI and the instruments already live (3.4); the
orchestrator never gains a MIDI-rendering operation. The upside is precision: MIDI yields exact tempo,
key and time signature, which are passed as conditioning instead of being estimated from audio — a
tighter grid than an audio-only reference gives.

**8.7 Artwork provenance is tracked.** `assets/artwork/<id>.json` records source, author, and license for every image. Required for a monetized channel.

**8.8 Training data provenance is tracked.** Research datasets (MUSDB18, MedleyDB) are not licensed for commercial use, and sample libraries generally prohibit training outright. The dataset pipeline must record source and license per file.

---

## 9. Build stages

One stage per session. A stage is complete only when its acceptance criterion passes.

### Stage 0 — Manual walkthrough (no code)

Performed by the user before any implementation. Establishes real timings, real VRAM peaks, and where quality actually degrades. Results may amend Sections 5–6 — that is expected.

Open questions to resolve here:
- does the 4B XL decoder fit in 8 GB, and is the difference audible
- how much better are StemGen transients than `arrange → Demucs`
- does StemGen accept lyrics in vocals mode

### Stage 1 — Bootstrap and doctor

Scaffold the layout. Per-tool venvs with wrappers. `scripts/doctor.py` reporting per tool: venv present, dependencies resolve, torch sees CUDA, CUDA version, VRAM, compute capability. `config.toml` with paths, VRAM budget, timeouts, DAW exchange folder, default decoder size, cost limits.

No business logic in this stage.

**Done when:** `python scripts/doctor.py` reports green for every tool on a clean machine.

### Stage 2 — Contracts and core

Contracts, workspace, takes, queue, `LocalRunner`. Adapters are stubs that create placeholder files and return correctly shaped results.

API: `POST /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/steps/{n}/rerun`, `PUT /jobs/{id}/steps/{n}/selected_take`, `GET /jobs/{id}/artifacts`, `POST /jobs/{id}/export`, `GET /health`, `GET /events` (SSE).

**Done when:** a two-step stub pipeline reaches `done`, `rerun` appends `take_02`, and `export` copies selected takes to the DAW exchange folder.

### Stage 3 — Real adapters

Replace stubs one at a time, verifying each.

- **acestep** — ACE-Step **1.5** (`ace-step/ACE-Step-1.5`). Invoke via CLI, not by starting their FastAPI server, so the process reliably exits. Propagate seed, key, decoder size into the take. Measure BPM and drift after generation.
- **basicpitch** — stem input only; warn on mixes.
- **rvc** — params: model, `index_rate`, `f0_method` (default `rmvpe`), transpose.
- **demucs** — `htdemucs_ft`, third-party material only.
- **matchering** — CPU, may live in the main venv.
- **video** — ffmpeg; long form uses the loop approach from 8.6.

**Done when:** `stemgen(drums) → transcribe` yields MIDI aligned to the reference grid, and manifest VRAM peaks match Stage 0 measurements.

### Stage 4 — Pipeline presets

Declarative YAML in `pipelines/` with output substitution between steps.

- `riff_to_arrangement` — stemgen drums + bass + pads against one reference
- `parts_to_midi` — transcribe each transient stem
- `vocal_chain` — voice → master
- `ambient_longform` — arrange ×N (fixed key/bpm) → bed → longform → master(−18 LUFS) → visualize_long
- `release` — master → visualize
- `analyze_reference` — separate (the only place Demucs is used)

**Done when:** a job runs from a preset name with no explicit step list.

### Stage 5 — REAPER control surface (replaces the React SPA)

*Amended: the React SPA is **cancelled**, not deferred. The user works in REAPER, and a separate
web UI would duplicate a surface they already have open. The SPA's requirements do not disappear —
they move here, and REAPER satisfies several of them natively and better.*

The old plan's central requirement was a **take switcher directly on the lane**. REAPER has one
built in: several takes on a single item, cycled with `T`. Importing generated variants as REAPER
takes is therefore not a compromise — it beats a hand-written switcher, keeps the comparison where
the audio already sits in the arrangement, and costs no UI code.

Requirements, carried over and reassigned:

| SPA requirement | Where it lives now |
|---|---|
| take switcher on the lane | **native REAPER takes** — variants land as takes on one item |
| reference visually distinct | separate named track; the riff stays where the user put it |
| regenerate (same seed / new seed) | ReaScript action; the seed is in the manifest and reproducible |
| BPM drift badge | ReaScript reports drift after a run; the threshold is in `config.toml` |
| queue with elapsed / VRAM / cost / log | ReaScript console, read from the manifest |
| export button | `POST /jobs/{id}/export`, already wired to the exchange folder and `.RPP` |

Constraints from 3.4 still hold: the script is a client of the public API, no orchestrator logic
lives in Lua, and everything must remain usable with REAPER absent.

**Done when:** a full cycle runs without touching a terminal — select a riff in REAPER, generate
several variants, audition them as takes, export.

### Stage 6 — Tauri shell *(cancelled with the SPA)*

*Amended: this stage existed to wrap the SPA and to provide drag-and-drop into the DAW. With the
SPA cancelled (Stage 5) there is nothing to wrap, and `.RPP` export plus the ReaScript already
deliver results into REAPER without dragging anything. The one part with standalone value —
starting the backend automatically instead of from a terminal — is a small launcher, not a Tauri
application, and belongs wherever it is cheapest.*

The original text is kept below for context only.

Wrap the SPA. React code is not rewritten.

Provides what a browser cannot: **drag-and-drop of a result file directly into the DAW**
(`startDragging`), native file dialogs, a single executable, and backend autostart as a sidecar
process.

*Reprioritised by the REAPER decision (3.3/3.4): with `.RPP` export and the ReaScript entry point,
drag-and-drop is a convenience rather than the main exchange route. The sidecar autostart and single
executable are now the stage's real value.*

**Done when:** a stem can be dragged from the app window onto a DAW track.

### Stage 7 — Video rendering

Three levels, implemented in order: static image + audio via ffmpeg; slow zoom via `zoompan`; 2.5D parallax using Depth Anything V2 for a depth map with a Three.js scene rendered headlessly.

Motion should sit at the threshold of perception. Do not implement strong audio reactivity or generated animation loops.

Overlay (logo, title, artist) comes from config with identical coordinates and typeface across all renders.

**Done when:** `release` produces an mp4 that can be uploaded without further editing.

### Stage 8 — RemoteRunner (optional)

`RemoteRunner` via rsync + ssh, streaming logs into the same log file. Retry on network error before failing.

`providers/vastai.py`: search by filters, provision, wait for SSH, destroy. Destruction must run in a `finally` block, plus a watchdog timeout — an instance must never outlive the orchestrator process.

Config: `execution.ops_remote = ["train_lora"]`, cost limits, SSH key path, image reference.

Iterative work stays local by design. Remote execution is for batch jobs and training only.

**Done when:** the same operation produces an identical manifest shape locally and remotely, and force-killing the orchestrator leaves no live instance.

### Stage 9 — Dataset preparation (optional)

Operations: `dataset_ingest`, `dataset_clean` (silence, noise, clipping), `dataset_slice` (3–10 s segments), `dataset_caption`, `dataset_validate` (duration, key distribution, duplicates).

Caption quality is the main lever on LoRA usefulness — the model conditions on text embeddings, so generic captions produce generic control.

Provenance registry per file is mandatory.

**Done when:** a folder of raw recordings yields a validated dataset with a report.

---

## 10. Anti-patterns

Do not do these, even when they look like reasonable simplifications:

- **Importing ML libraries into the orchestrator process** to "avoid subprocess overhead." This breaks both dependency isolation and VRAM release.
- **Adding concurrent workers** to speed up jobs. It causes OOM.
- **Overwriting step outputs** instead of appending takes.
- **Branching on local vs remote inside an adapter.**
- **Using Demucs on the user's own generated material.**
- **Writing the manifest only at job completion.** Crash-time diagnostics are the point.
- **Adding Celery, Docker (locally), or a database.** `manifest.json` on disk is the source of truth.
- **Driving a running DAW session** (OSC, live control, attaching to an open project). Generating a
  `.RPP` for REAPER to open is fine; automating REAPER while it runs is not (3.3).
- **Putting orchestrator logic in a ReaScript.** The Lua side gathers context and calls the API;
  operation semantics, takes, and the manifest stay server-side (3.4).
- **Making REAPER a hard dependency.** The shared-folder path must work with no DAW installed.
- **Rendering long-form video frame by frame.**
- **Silently changing a frozen contract.** Ask instead.

---

## 11. Known failure modes

- **RVC dependency installation.** fairseq is the most likely blocker on current Python. If it resists for more than an hour, substitute Seed-VC or Applio — newer dependency trees, comparable singing quality.
- **4B XL decoder may not fit in 8 GB.** Default to 2B.
- **StemGen does not fix transients.** It removes separation artifacts, but the decoder is unchanged. Drum stems are still transcribed to MIDI and replayed through a sampler.
- **Transcribed MIDI is a draft.** It captures principal notes; articulation and fills are lost.
- **`arrange` does not follow harmony.** It follows tempo, mood, and density, not chord progressions. The user's riff stays a separate track.
- **LoRA does not improve audio fidelity.** ACE-Step uses a frozen AutoencoderOobleck compressing 48 kHz stereo to 25 Hz latents; transients are lost there, below the layer LoRA trains. Training changes what is generated, not how cleanly.
- **Diffusion output drifts off the click.** Small per-second drift accumulates over a three-minute track. This is why `bpm_drift` is tracked.
