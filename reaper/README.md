# reaper/ — REAPER as a control surface (SPEC §3.4)

`Studio Orchestrator - Generate stem.lua` lets you start a generation without leaving REAPER:
select an item, pick an instrument, and the generated stem arrives on a new track.

## What it is — and deliberately is not

The script is a **client of the public API**. It has no privileged endpoints, and **no
orchestrator logic lives in Lua**: operation semantics, takes and the manifest stay server-side.
REAPER is an entry point, never a dependency — everything works with REAPER closed.

It also never drives a running DAW from the outside; REAPER calls *us* (SPEC §3.3).

## Install

The script is already copied to `%APPDATA%\REAPER\Scripts\`. Register it once:

**Actions ▸ Show action list… ▸ New action… ▸ Load ReaScript…** → pick
`Studio Orchestrator - Generate stem.lua`, then give it a shortcut or a toolbar button.

Re-copy it after editing the version in this folder — this folder is the source of truth.

## Use

1. Start the orchestrator: `conda run -p ./env python -m uvicorn app.main:app --port 8000`
2. Select the item to generate against — **audio or MIDI**.
3. Run the action, type an instrument (`drums`, `bass`, `guitar`, …).
4. The result lands on a new track at the source item's position.

Progress goes to the ReaScript console; generation on 8 GB is slow, so the script polls for up
to 15 minutes.

## MIDI items

ACE-Step conditions on audio and has **no MIDI support at all** (SPEC §8.9), so a MIDI item is
rendered through its track's instrument first, using *Apply track/take FX to items as new take*.
The original MIDI take is restored afterwards, so the project looks untouched — the rendered wav
just stays on disk.

The track therefore needs an instrument; the script says so plainly if it has none.

The upside: from MIDI the tempo is exact rather than estimated from audio, which is a tighter
grid than an audio-only reference gives.

## How it talks to the API

Lua has no HTTP client, so the script drives `curl.exe` (ships with Windows) through
`reaper.ExecProcess`, writing responses to a temp file to sidestep shell-quoting problems. It
reads only a handful of known JSON fields — keeping the Lua side dumb is the point.

Results come back via `POST /jobs/{id}/export`, which returns absolute paths (and drops a
`.RPP` in the exchange folder) rather than exposing the workspace layout to Lua.

## Verified vs. not

Verified on this machine: the API path end-to-end (`scripts/stage_reaper_api_test.py`), the
`.RPP` format against a real REAPER 7.78 project, `curl.exe` at `System32`, and every ReaScript
call used here against working community scripts.

Not yet run inside REAPER — the GUI is the one thing tests cannot cover.
