# pipelines/ — declarative YAML presets (Stage 4)

Each preset names a sequence of ops with output substitution between steps, so a
job can run from a preset name with no explicit step list (SPEC §6.1, Stage 4).

Planned presets (SPEC Stage 4):

- `riff_to_arrangement` — stemgen drums + bass + pads against one reference
- `parts_to_midi` — transcribe each transient stem
- `vocal_chain` — voice → master
- `ambient_longform` — arrange ×N (fixed key/bpm) → bed → longform → master(−18 LUFS) → visualize_long
- `release` — master → visualize
- `analyze_reference` — separate (the **only** place Demucs is used)
