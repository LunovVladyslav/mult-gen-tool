"""`visualize` / `visualize_long` (ffmpeg) — SPEC §5 and the §8.6 loop rule.

The point of §8.6 is that long form must NOT be rendered frame by frame, so the test does not
merely check that an mp4 appears: it checks that the long path **copies** the video stream
(no re-encode) and that looping a 2 s clip really does cover a much longer audio.

    conda run -p ./env python scripts/stage3_video_test.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import cfg, manager  # noqa: E402
from app.schemas import JobRequest  # noqa: E402

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def sh(argv: list) -> None:
    subprocess.run(argv, check=True, capture_output=True)


def probe(path: Path) -> dict:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def run_job(steps: list, inputs: dict, timeout: float = 600) -> object:
    manifest = manager.ws.create_job(JobRequest(inputs=inputs, steps=steps))
    manager._queue.put(("job", manifest.job_id))
    deadline = time.time() + timeout
    while time.time() < deadline:
        m = manager.ws.load(manifest.job_id)
        if m.status in ("done", "failed"):
            return m
        time.sleep(0.5)
    raise TimeoutError("video job did not finish")


def main() -> int:
    if not (FFMPEG and FFPROBE):
        sys.exit("ffmpeg/ffprobe not on PATH")
    tmp = Path(tempfile.mkdtemp(prefix="so_video_"))
    cfg["paths"]["daw_exchange"] = str(tmp / "exchange")

    audio = tmp / "track.wav"
    sh([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
        "-i", "sine=frequency=220:duration=9", "-ar", "48000", "-ac", "2", str(audio)])
    image = tmp / "art.png"
    sh([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
        "-i", "color=c=navy:s=640x360", "-frames:v", "1", str(image)])

    # --- short form: still image for the length of the audio -------------------
    m = run_job([{"op": "visualize", "params": {"image": str(image)}}],
                {"reference": str(audio)})
    assert m.status == "done", m.status
    out = manager.ws.job_dir(m.job_id) / [
        o for o in m.steps[0].takes[0].outputs if o.endswith("video.mp4")][0]
    info = probe(out)
    dur = float(info["format"]["duration"])
    vstream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert 8.5 <= dur <= 9.6, f"video should match the 9s audio, got {dur:.2f}s"
    assert vstream["pix_fmt"] == "yuv420p", "yuv420p is required for player compatibility"
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    print(f"  visualize -> {dur:.2f}s mp4, {vstream['width']}x{vstream['height']}, "
          f"{vstream['codec_name']}/{vstream['pix_fmt']}")

    # --- long form: a 2 s loop must cover 9 s of audio, WITHOUT re-encoding ----
    loop = tmp / "loop.mp4"
    sh([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
        "-i", "testsrc=size=320x180:rate=10:duration=2", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", str(loop)])
    loop_dur = float(probe(loop)["format"]["duration"])

    m = run_job([{"op": "visualize_long", "params": {"loop_video": str(loop)}}],
                {"reference": str(audio)})
    assert m.status == "done", m.status
    out_long = manager.ws.job_dir(m.job_id) / [
        o for o in m.steps[0].takes[0].outputs if o.endswith("video.mp4")][0]
    info_long = probe(out_long)
    dur_long = float(info_long["format"]["duration"])
    assert dur_long > loop_dur * 3, (
        f"a {loop_dur:.1f}s loop must cover the 9s audio, got {dur_long:.2f}s")
    assert 8.0 <= dur_long <= 9.8, dur_long
    print(f"  visualize_long -> {loop_dur:.1f}s loop covered {dur_long:.2f}s of audio")

    # the §8.6 guarantee: the video stream is copied, not re-encoded
    log = (manager.ws.job_dir(m.job_id) / m.steps[0].takes[0].log).read_text("utf-8", "replace")
    cmd = next(line for line in log.splitlines() if line.startswith("$ "))
    assert "-c:v copy" in cmd, f"long form must copy the video stream, got: {cmd}"
    assert "-stream_loop -1" in cmd, "long form must loop, not render frame by frame"
    assert "libx264" not in cmd, "re-encoding the video defeats the whole point of 8.6"
    print("  long form uses -stream_loop and copies the video stream (SPEC 8.6)")

    # --- guardrails ------------------------------------------------------------
    from app.adapters.context import StepContext
    from app.adapters.video import VideoAdapter
    for op, params, needle in (
        ("visualize", {}, "needs an image"),
        ("visualize_long", {}, "loop_video"),
    ):
        try:
            VideoAdapter(op).build(StepContext(
                op=op, params=params, job_dir=tmp, take_dir=tmp,
                inputs={"reference": audio}, log_file=tmp / "l.log"))
        except ValueError as exc:
            assert needle in str(exc), exc
        else:
            raise AssertionError(f"{op} should have refused: {needle}")
    print("  missing image / missing loop clip are refused before ffmpeg runs")

    print("\nSTAGE 3 (video): PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
