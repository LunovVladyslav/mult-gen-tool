"""REAPER .RPP exporter test — runs without REAPER.

Generates a project from real WAV files (synthesized with ffmpeg so durations are known) and
checks the structure against what a real REAPER 7.78 project looks like. Opening the emitted
file in REAPER is still the final proof; this catches everything before that.

    conda run -p ./env python scripts/stage_reaper_export_test.py
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.exporters.reaper import (  # noqa: E402
    Lane, audio_duration_sec, build_rpp, lanes_from_files, rpp_string, write_rpp,
)


def make_wav(path: Path, seconds: float, hz: int = 220) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg not on PATH")
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={hz}:duration={seconds}", "-ar", "44100", "-ac", "2", str(path)],
        check=True, capture_output=True,
    )
    return path


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="so_rpp_"))

    # --- quoting: REAPER has no escape char, so it rotates quote characters ---
    assert rpp_string("drums") == "drums"
    assert rpp_string("my drums") == '"my drums"'
    assert rpp_string('say "hi"') == "'say \"hi\"'"
    assert rpp_string("it's \"x\"") == '`it\'s "x"`'
    print("  name quoting matches REAPER's bare/\"/'/` rotation")

    # --- duration is read from the file, not guessed ---
    a = make_wav(tmp / "00_stemgen_drums__drums.wav", 2.5)
    b = make_wav(tmp / "01_arrange__arrangement.wav", 1.25, hz=330)
    mid = tmp / "02_transcribe__part.mid"
    mid.write_bytes(b"MThd fake")
    assert abs((audio_duration_sec(a) or 0) - 2.5) < 0.01, audio_duration_sec(a)
    print("  item length read from the WAV header")

    # --- grouping: one lane per step slug, MIDI kept separate ---
    lanes = lanes_from_files([a, b, mid])
    names = sorted(lane.name for lane in lanes)
    assert names == ["00_stemgen_drums", "01_arrange", "02_transcribe"], names
    by = {lane.name: lane for lane in lanes}
    assert by["00_stemgen_drums"].audio == [a] and not by["00_stemgen_drums"].midi
    assert by["02_transcribe"].midi == [mid] and not by["02_transcribe"].audio
    print("  one lane per step; MIDI separated from audio")

    # --- project structure ---
    rpp = write_rpp([a, b, mid], tmp / "session.rpp", bpm=128.0)
    text = rpp.read_text("utf-8")

    assert text.startswith("<REAPER_PROJECT 0.1 "), text[:60]
    assert text.rstrip().endswith(">")
    assert re.search(r"^  TEMPO 128 4 4 0$", text, re.M), "TEMPO line missing/wrong"
    assert text.count("<TRACK ") == 3, "expected one track per lane"
    assert text.count("<ITEM") == 2, "only audio becomes items"
    assert "<SOURCE WAVE" in text and "<SOURCE MIDI" not in text
    assert re.search(r"LENGTH 2\.5", text), "drums item length wrong"
    assert re.search(r"LENGTH 1\.25", text), "arrangement item length wrong"
    print("  header / TEMPO / 3 tracks / 2 audio items / correct lengths")

    # relative file references keep the folder portable
    assert 'FILE 00_stemgen_drums__drums.wav' in text, "file reference should be relative"
    assert str(tmp) not in text, "absolute paths leaked into the project"
    print("  file references are relative — folder stays portable")

    # MIDI is not silently dropped: it is named in the project notes
    assert "02_transcribe__part.mid" in text and "MIDI not placed" in text
    print("  skipped MIDI is disclosed in the project notes")

    # --- balanced chunks: every < opens something that gets closed ---
    depth = 0
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("<"):
            depth += 1
        elif s == ">":
            depth -= 1
        assert depth >= 0, f"unbalanced chunk near: {line}"
    assert depth == 0, f"unclosed chunks: depth={depth}"
    print("  chunk nesting is balanced")

    # --- GUIDs are unique and correctly shaped ---
    guids = re.findall(r"\{[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\}", text)
    assert len(guids) >= 9, f"expected TRACK+TRACKID+item guids, got {len(guids)}"
    for line in text.splitlines():
        if line.strip().startswith("<TRACK "):
            track_guid = line.strip().split(" ", 1)[1]
            assert f"TRACKID {track_guid}" in text, "TRACKID must match its TRACK guid"
    print("  GUIDs well-formed; TRACKID matches its TRACK")

    # --- empty job must not produce a broken project ---
    empty = build_rpp([], tmp, bpm=None)
    assert "TEMPO 120 4 4 0" in empty and empty.rstrip().endswith(">")
    print("  empty job still yields a loadable project (default 120 bpm)")

    print(f"\nREAPER EXPORT: PASS\n  project: {rpp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
