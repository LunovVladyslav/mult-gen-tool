"""Post-generation measurement of a take (SPEC §6.2).

`duration_sec`, `bpm_measured` and `key` can only be known after a step has produced audio.
The measurement itself runs in a tool env as a subprocess (`scripts/analyze_audio.py`), because
the orchestrator must never import audio/ML libraries (SPEC §3.1).

Nothing here may fail a step: a take with unmeasured metadata is still a good take, so every
error path returns empty results and says why in the log.
"""
from __future__ import annotations

import contextlib
import json
import subprocess
import wave
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
ANALYZER = ROOT / "scripts" / "analyze_audio.py"

AUDIO_SUFFIXES = {".wav", ".flac", ".mp3", ".ogg", ".aiff", ".aif"}


def wav_duration_sec(path: Path) -> Optional[float]:
    """Exact duration from a PCM wav header — stdlib only, so the orchestrator stays free of
    audio dependencies (SPEC §3.1). Returns None for anything it cannot read cheaply.

    Note the narrowness: stdlib `wave` handles integer PCM only. ACE-Step writes **float32**
    (`pcm_f32le`), which it refuses — so this returning None says nothing about whether the file
    is real audio. Use `looks_like_wav()` for that question.
    """
    if path.suffix.lower() != ".wav":
        return None
    with contextlib.suppress(Exception):
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            if rate:
                return wf.getnframes() / float(rate)
    return None


def looks_like_wav(path: Path) -> bool:
    """Is this a RIFF/WAVE container at all? Checked by magic bytes rather than by `wave.open`.

    The distinction cost real measurements: gating analysis on `wave.open` succeeding silently
    skipped every ACE-Step take, because those are float32 and stdlib `wave` only reads integer
    PCM. Every generated take came back with `bpm_measured: null` (SPEC §6.2) until this split
    the two questions apart — "is it audio" vs "can stdlib decode it".
    """
    with contextlib.suppress(Exception):
        with path.open("rb") as fh:
            head = fh.read(12)
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    return False


def primary_audio(outputs: list[Path]) -> Optional[Path]:
    """The file a take's metadata describes. Multi-output steps (`separate` yields four stems)
    have no single answer, so measure nothing rather than measure something arbitrary."""
    audio = [p for p in outputs if p.suffix.lower() in AUDIO_SUFFIXES]
    return audio[0] if len(audio) == 1 else None


# Tempo trackers routinely lock onto half or double time — and a third/triple on swung or
# compound material. Folding by these before measuring drift is standard MIR practice.
_OCTAVE_FACTORS = (1.0, 2.0, 0.5, 3.0, 1.0 / 3.0)


def bpm_drift_pct(measured: Optional[float], requested: Optional[float]) -> Optional[float]:
    """Percent deviation from the tempo we asked for, ignoring octave errors.

    Percent rather than absolute BPM: SPEC §6.2's example pairs `bpm_measured: 128.4` with
    `bpm_drift: 0.31`, and 0.4/128 is 0.31%. Without a requested tempo there is nothing to
    drift from, so the answer is None, not zero.

    **Octave folding is not leniency, it is correctness.** A sustained pad generated at a
    perfect 128 measured 63.92 — half time, because a legato texture has no onsets to lock to.
    Reported raw that is 50% "drift" and §6.2 would condemn a flawless take. What §6.2 actually
    cares about is whether the take still lines up with the grid for MIDI replacement, and a
    half- or double-time reading does. Real drift — the model sliding off the click (SPEC §11) —
    shows up as a small offset from the *nearest* octave, which is exactly what this returns.
    """
    if measured is None or not requested:
        return None
    target = float(requested)
    return round(
        min(abs(measured * f - target) for f in _OCTAVE_FACTORS) / target * 100.0, 3
    )


def octave_factor(measured: Optional[float], requested: Optional[float]) -> Optional[float]:
    """Which octave the estimate landed on — 1.0 means it matched directly, 2.0 means the
    tracker read half time. Logged so a folded measurement is never silently mistaken for a
    direct one."""
    if measured is None or not requested:
        return None
    target = float(requested)
    return min(_OCTAVE_FACTORS, key=lambda f: abs(measured * f - target))


def analyze(audio: Path, cfg: dict, conda_exe: Optional[str]) -> dict:
    analysis_cfg = cfg.get("analysis", {})
    if not analysis_cfg.get("enabled", True):
        return {}
    env = analysis_cfg.get("env")
    if not env:
        return {"errors": ["analysis.env is not configured"]}
    env_path = ROOT / env
    if not env_path.exists():
        return {"errors": [f"analysis env missing: {env}"]}

    # Spawning `conda run` costs several seconds, and a placeholder that merely *ends* in .wav
    # can never be analysed — so skip those. The test is the RIFF/WAVE magic, NOT whether stdlib
    # `wave` can decode it: ACE-Step writes float32, which stdlib refuses while librosa reads it
    # perfectly well.
    if audio.suffix.lower() == ".wav" and not looks_like_wav(audio):
        return {"errors": [f"{audio.name} is not a RIFF/WAVE file; skipped analysis"]}

    cmd = [conda_exe or "conda", "run", "-p", str(env_path),
           "python", str(ANALYZER), str(audio)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except Exception as exc:  # noqa: BLE001
        return {"errors": [f"analysis failed to start: {type(exc).__name__}: {exc}"]}
    if out.returncode != 0:
        return {"errors": [f"analysis exit {out.returncode}: {(out.stderr or '').strip()[:300]}"]}

    # conda/activation noise can precede the JSON; take the last object line.
    for line in reversed(out.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {"errors": ["analysis produced no parseable JSON"]}
