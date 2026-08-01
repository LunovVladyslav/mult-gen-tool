"""Generate a REAPER `.RPP` project from a job's selected takes (SPEC §3.3).

We never drive a running REAPER — we write a project file it opens. That keeps the exchange
file-based, needs no REAPER at generation time, and is testable headless.

The format here was read off a real REAPER **7.78/win64** project rather than taken from
memory, because `.RPP` is community-documented, not official. What that showed:

* header is `<REAPER_PROJECT 0.1 "<ver>/<platform>" <unix_ts> 0`
* `TEMPO <bpm> <num> <den> 0`
* `<TRACK {GUID}` carrying `NAME` and a matching `TRACKID {GUID}`
* items are `<ITEM ... <SOURCE ...> >`, with names bare when simple and quoted when not
* **MIDI items store inline events** (`HASDATA 1 960 QN`, then `E <delta> <status> <d1> <d2>`),
  they do not reference a `.mid` file

That last point sets this module's scope: **audio items only**. Placing a `.mid` would mean
converting the file into inline RPP events, which is a separate piece of work with its own
verification. MIDI outputs are still copied to the exchange folder by the folder exporter, and
are listed in the project notes so nothing is silently dropped.
"""
from __future__ import annotations

import contextlib
import time
import uuid
import wave
from pathlib import Path
from typing import Iterable, NamedTuple, Optional

AUDIO_SUFFIXES = {".wav", ".flac", ".mp3", ".ogg", ".aiff", ".aif"}
MIDI_SUFFIXES = {".mid", ".midi"}

DEFAULT_BPM = 120.0
REAPER_VERSION = "7.78/win64"  # cosmetic; REAPER rewrites it on save


class Lane(NamedTuple):
    """One track in the generated project."""

    name: str
    audio: list[Path]      # files to place, in order, all at position 0
    midi: list[Path]       # not placed (see module docstring); recorded in the notes


def guid() -> str:
    return "{" + str(uuid.uuid4()).upper() + "}"


def rpp_string(value: str) -> str:
    """Quote a value the way REAPER does.

    Bare when it is simple; otherwise wrapped in the first quote character it does not itself
    contain. REAPER has no escape character inside these strings, which is exactly why it
    rotates through `"`, `'` and a backtick instead.
    """
    if value and not any(c in value for c in ' "\'`<>\n\r\t'):
        return value
    for q in ('"', "'", "`"):
        if q not in value:
            return f"{q}{value}{q}"
    # Every quote char occurs in the value — strip the rarest so the file stays parseable.
    return '"' + value.replace('"', "") + '"'


def audio_duration_sec(path: Path) -> Optional[float]:
    """Read duration from the file itself so item LENGTH is right.

    Only plain PCM `.wav` is readable with the stdlib, which covers everything the pipeline
    writes. Anything else returns None and the caller falls back.
    """
    if path.suffix.lower() != ".wav":
        return None
    with contextlib.suppress(Exception):
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            if rate:
                return wf.getnframes() / float(rate)
    return None


def _item(path: Path, project_dir: Path, length: float, iid: int, indent: str) -> list[str]:
    # Relative reference so the folder stays portable; REAPER resolves it against the project.
    try:
        ref = path.relative_to(project_dir).as_posix()
    except ValueError:
        ref = str(path)
    i, i2, i3 = indent, indent + "  ", indent + "    "
    return [
        f"{i}<ITEM",
        f"{i2}POSITION 0",
        f"{i2}SNAPOFFS 0",
        f"{i2}LENGTH {length:.6f}",
        f"{i2}LOOP 0",
        f"{i2}ALLTAKES 0",
        f"{i2}FADEIN 1 0 0 1 0 0 0",
        f"{i2}FADEOUT 1 0 0 1 0 0 0",
        f"{i2}MUTE 0 0",
        f"{i2}SEL 0",
        f"{i2}IGUID {guid()}",
        f"{i2}IID {iid}",
        f"{i2}NAME {rpp_string(path.name)}",
        f"{i2}VOLPAN 1 0 1 -1",
        f"{i2}SOFFS 0 0",
        f"{i2}PLAYRATE 1 1 0 -1 0 0.0025",
        f"{i2}CHANMODE 0",
        f"{i2}GUID {guid()}",
        f"{i2}<SOURCE WAVE",
        f"{i3}FILE {rpp_string(ref)}",
        f"{i2}>",
        f"{i}>",
    ]


def _track(lane: Lane, project_dir: Path, start_iid: int) -> tuple[list[str], int]:
    g = guid()
    lines = [
        f"  <TRACK {g}",
        f"    NAME {rpp_string(lane.name)}",
        "    PEAKCOL 16576",
        "    BEAT -1",
        "    AUTOMODE 0",
        "    VOLPAN 1 0 -1 -1 1",
        "    MUTESOLO 0 0 0",
        "    IPHASE 0",
        "    PLAYOFFS 0 1",
        "    ISBUS 0 0",
        "    BUSCOMP 0 0 0 0 0",
        "    SHOWINMIX 1 0.6667 0.5 1 0.5 0 0 0",
        "    SEL 0",
        "    REC 0 0 1 0 0 0 0 0",
        "    VU 2",
        "    TRACKHEIGHT 0 0 0 0 0 0 0",
        "    INQ 0 0 0 0.5 100 0 0 100",
        "    NCHAN 2",
        "    FX 1",
        f"    TRACKID {g}",
    ]
    iid = start_iid
    for audio in lane.audio:
        length = audio_duration_sec(audio) or 0.0
        lines += _item(audio, project_dir, length, iid, "    ")
        iid += 1
    lines.append("  >")
    return lines, iid


def build_rpp(lanes: Iterable[Lane], project_dir: Path, bpm: Optional[float] = None,
              timesig: tuple[int, int] = (4, 4), notes: Optional[list[str]] = None) -> str:
    """Render the project. Pure string building — no REAPER, no filesystem writes."""
    lanes = list(lanes)
    tempo = float(bpm) if bpm else DEFAULT_BPM
    num, den = timesig

    note_lines = list(notes or [])
    skipped = [m.name for lane in lanes for m in lane.midi]
    if skipped:
        # Surfaced in the project's Notes window so nothing is silently missing.
        note_lines.append(
            "MIDI not placed on tracks (RPP stores MIDI inline, not as file references); "
            "the files sit next to this project: " + ", ".join(sorted(skipped))
        )

    out = [f'<REAPER_PROJECT 0.1 "{REAPER_VERSION}" {int(time.time())} 0']
    if note_lines:
        out.append(f"  <NOTES 0 2")
        for line in note_lines:
            out.append("    |" + line)
        out.append("  >")
    out += [
        "  RIPPLE 0 0",
        "  GROUPOVERRIDE 0 0 0 0",
        "  AUTOXFADE 129",
        "  SAMPLERATE 44100 0 0",
        f"  TEMPO {tempo:g} {num} {den} 0",
        "  PLAYRATE 1 0 0.25 4",
        "  MASTERAUTOMODE 0",
        "  MASTER_NCH 2",
        "  MASTER_VOLUME 1 0 -1 -1 1",
    ]
    iid = 1
    for lane in lanes:
        track_lines, iid = _track(lane, project_dir, iid)
        out += track_lines
    out.append(">")
    return "\n".join(out) + "\n"


def lanes_from_files(files: Iterable[Path]) -> list[Lane]:
    """Group exported files into one lane per logical name.

    The folder exporter flattens to `<step_slug>__<filename>`, so the step slug is the lane.
    """
    grouped: dict[str, Lane] = {}
    for path in files:
        stem, sep, _ = path.name.partition("__")
        name = stem if sep else path.stem
        lane = grouped.get(name) or Lane(name=name, audio=[], midi=[])
        suffix = path.suffix.lower()
        if suffix in AUDIO_SUFFIXES:
            lane.audio.append(path)
        elif suffix in MIDI_SUFFIXES:
            lane.midi.append(path)
        else:
            continue  # configs, logs and other artefacts do not belong on a timeline
        grouped[name] = lane
    return [lane for lane in grouped.values() if lane.audio or lane.midi]


def write_rpp(files: Iterable[Path], project_path: Path, bpm: Optional[float] = None) -> Path:
    lanes = lanes_from_files(files)
    project_path.parent.mkdir(parents=True, exist_ok=True)
    project_path.write_text(
        build_rpp(lanes, project_path.parent, bpm=bpm), encoding="utf-8"
    )
    return project_path
