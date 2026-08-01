# ui/ — React SPA (Stage 5), wrapped by Tauri (Stage 6)

Served by the same FastAPI on `localhost:8000`; progress via SSE, not polling.
Central feature is the **per-lane take switcher** (SPEC Stage 5). Use
`wavesurfer.js` for waveforms — do not write a custom renderer. Tauri (Stage 6)
adds drag-and-drop of a result file directly into Cubase (`startDragging`).
