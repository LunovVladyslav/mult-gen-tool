# reaper/ — REAPER as a control surface (SPEC §3.4, §9 Stage 5)

REAPER *is* the UI. The React SPA was cancelled, not deferred — its requirements moved here, and
the one it called "the central feature", a take switcher on the lane, is native REAPER takes.

Three actions, all clients of the public API:

| file | needs | what it is |
|---|---|---|
| `Studio Orchestrator - Panel.lua` | **ReaImGui** | dockable panel: instrument list, variants slider, caption, negative prompt, live progress, take switcher |
| `Studio Orchestrator - Monitor.lua` | **ReaImGui** | read-only admin view: live VRAM and worker state, recent jobs, per-take measurements, log viewer |
| `Studio Orchestrator - Generate stem.lua` | nothing | one dialog, same job. The fallback when ReaImGui is missing |

The panel supersedes the dialog; the dialog is kept because it needs no extension.

## The Monitor

The panel answers "make me a part"; the monitor answers "what happened, and why". They are
separate windows because mixing them would clutter the one you use most.

Four tabs over `/health`, `/tools`, `/jobs`, `/jobs/{id}` and `/jobs/{id}/log`:

- **top strip** — VRAM against the physical 8151 MB, worker alive/stopped, queue depth, and the
  running step with its elapsed time. A full generation sits near 96% of the card; the bar goes
  red because that is true, not because anything is wrong.
- **Jobs** — recent jobs newest first, with take counts, failures and peak VRAM.
- **Takes** — one row per take with the SPEC §6.2 measurements (exit code, VRAM, measured bpm,
  drift, key). Reading variants side by side is how you notice that identical settings produced
  wildly different timing. `*` marks the selected take — the one downstream steps and the `.RPP`
  use. Click a take number to open its log.
- **Log** — the step log, or `logs/job.log`. **"follow"** re-reads it every few seconds, so you
  can watch a generation happen. This is why `/jobs/{id}/log` falls back to disk: a `Take` is
  only appended to the manifest once its subprocess exits, so while a step runs the manifest
  knows nothing about the run whose log is being written right now.
- **System** — envs, wrappers, ACE-Step checkpoints, and which ops are real vs stubbed.
  "present" means the files exist, *not* that the env works — `python scripts/doctor.py` is
  still the thing that proves a tool can execute.

Why a log viewer at all: several failures here left nothing useful on screen — a tool that exits
0 having written nothing, a Windows sharing violation that killed the worker before any step
ran. The answer was always in a file nobody was looking at.

## Testing a GUI without the GUI

`scripts/stage_reaper_ui_test.py` runs every script's draw loop through
`reaper/test_imgui_headless.lua`, which mocks ReaImGui and REAPER and executes the whole widget
tree — clicking one control per frame and walking every combo, so branches behind a button
actually draw. Fixtures are generated from the pydantic models, so when a §6.2 field changes,
what the Lua is tested against changes with it. Five states are covered: a normal job, one
mid-generation, an orchestrator that is not answering, a dead worker with a failed take and no
measurements at all, and a caption containing an unbalanced `[`.

`luac -p` proves a file parses, and parsing was never the problem. The mock's symbol table is
read from ReaImGui's own API dump, so an unknown call raises exactly as the real shim does —
`ChildFlags_Border` (it is `Borders`) was caught that way before it shipped.

The harness is checked against its own mutants: misspell a constant, drop an `EndChild` or an
`EndDisabled`, pop two style colours after pushing three, pass a number where a label goes — each
must fail. Every one of them survived the first version, because without simulated clicks the
log viewer and the variant row never drew. A test that cannot fail is worth nothing, and the
only way to know is to break the code on purpose.

It has already paid for itself: the panel's **Check** button called `msg()`, a helper that only
ever existed in the dialog script. Pressing it raised a modal error every time. Nothing else
would have found that without a person clicking it in REAPER.

What it still cannot judge is layout. That needs eyes.

## Installing ReaImGui

It is in **ReaTeam Extensions**, already one of ReaPack's default repositories — nothing to
import. Extensions ▸ ReaPack ▸ **Browse packages**, filter `imgui`, install
*"ReaImGui: ReaScript binding for Dear ImGui"* (author cfillion, the only **Extension** in that
list — the rest are scripts that merely use it), Apply, then **restart REAPER**.

**Both panels ask for API version `0.10`** (`require 'imgui' '0.10'`), so ReaImGui 0.10 or newer
is required. The version is not cosmetic: ReaImGui serves a *different symbol set* per requested
version, and the flag for a bordered child is `ChildFlags_Border` at 0.9 but `ChildFlags_Borders`
at 0.10. Asking for 0.9 and calling the 0.10 name crashes on the first draw — which is exactly
what happened here. Only 0.10 is documented on this machine (`%APPDATA%\REAPER\Data\
reaper_imgui_doc.html`), so 0.10 is the version everything stays on: script, docs and harness.

## Auditioning variants

`variants: N` runs the step N times with distinct seeds; each run appends a take (SPEC §6.3) and
the script loads them onto **one item**, so comparison happens at the same position in the
arrangement. REAPER draws only the *active* take, which is why the panel names them
`variant N of M` and offers Prev/Next/Play — otherwise three variants look like one item and the
`T` shortcut is invisible unless you already know it exists.

`Options ▸ Show all takes in lanes` stacks them visually instead. That is a REAPER global
setting, so the script does not change it for you.

## What it is — and deliberately is not

The script is a **client of the public API**. It has no privileged endpoints, and **no
orchestrator logic lives in Lua**: operation semantics, takes and the manifest stay server-side.
REAPER is an entry point, never a dependency — everything works with REAPER closed.

It also never drives a running DAW from the outside; REAPER calls *us* (SPEC §3.3).

## Install

The scripts are already copied to `%APPDATA%\REAPER\Scripts\`. Register each once:

**Actions ▸ Show action list… ▸ New action… ▸ Load ReaScript…** → pick the file, then give it a
shortcut or a toolbar button.

Re-copy after editing the version in this folder — this folder is the source of truth, and a
stale copy in `Scripts\` is invisible until it misbehaves.

## Use

1. Start the orchestrator: `conda run -p ./env python -m uvicorn app.main:app --port 8000`
2. Select the item to generate against — **audio or MIDI**.
3. Run the action, type an instrument (`drums`, `bass`, `guitar`, …).
4. The result lands on a new track at the source item's position.

Progress goes to the ReaScript console; generation on 8 GB is slow, so the script polls for up
to 15 minutes.

## MIDI items, and why an instrument is involved

ACE-Step has **no MIDI input at all** — verified by source inspection, zero references in its
codebase (SPEC §8.9). It listens. A MIDI item carries notes but no sound, so something has to
play them before the model can react to them. The instrument is not a requirement of
*generation*; it is what turns notes into something audible.

Rendering uses *Apply track/take FX to items as new take*, then restores the original MIDI take,
so the project looks untouched and only the rendered wav remains on disk. If the track has no
instrument the panel can borrow **ReaSynth** for the render and remove it immediately after —
opt-in, because a thin synth tone is a poor stand-in for a real instrument.

That matters less than it sounds, though: the model takes **both** channels at once. The audio
supplies harmony, rhythm and timing; the caption says what to make of it. So the notes come
through a plain synth render even when the tone does not.

Upside of the MIDI route: tempo and key are exact rather than estimated from audio.

## Caption and Avoid

Both are text conditioning. `caption` describes what to generate (max 512 characters — the
adapter refuses longer rather than truncating silently). **Avoid** maps to ACE-Step's
`lm_negative_prompt` and says what *not* to produce — the direct lever when the source keeps
bleeding into the result, which beats turning `audio_cover_strength` down and degrading the
audio.

## How it talks to the API

Lua has no HTTP client, so the script drives `curl.exe` (ships with Windows) through
`reaper.ExecProcess`, writing responses to a temp file to sidestep shell-quoting problems. It
reads only a handful of known JSON fields — keeping the Lua side dumb is the point.

Results come back via `POST /jobs/{id}/export`, which returns absolute paths (and drops a
`.RPP` in the exchange folder) rather than exposing the workspace layout to Lua.

## Verified vs. not

Verified on this machine: the API path end-to-end (`scripts/stage_reaper_api_test.py`), the
`.RPP` format against a real REAPER 7.78 project, `curl.exe` at `System32`, every ReaScript call
used here against working community scripts, and every script's draw loop over five states
(`scripts/stage_reaper_ui_test.py`).

Not verified: how any of it *looks*. Layout is the one thing the harness cannot judge.
