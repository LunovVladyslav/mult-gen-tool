"""ffmpeg adapter — serves `visualize` and `visualize_long` (SPEC §5).

**§8.6 is the whole design.** Long-form video cannot be rendered frame by frame: two hours at
30 fps is 216,000 frames, and headless rendering would take longer than the video's own runtime.
So a long render is a short seamless loop plus `-stream_loop`, and the video stream is **copied,
never re-encoded** — that is what turns hours of encoding into minutes of muxing.

`visualize` (short form) is the simple case: one still image for the length of the audio.
`-tune stillimage` and a low frame rate keep the file small, since nothing moves.

Motion beyond this — slow zoom, then 2.5D parallax — is Stage 7, deliberately not here.
"""
from __future__ import annotations

from pathlib import Path

from ..analysis import wav_duration_sec
from ..runners.base import CommandSpec
from .context import StepContext

STILL_FPS = 5           # nothing moves; more frames would only cost bytes
CRF = "20"
AUDIO_BITRATE = "320k"  # upload-ready; the master already sets loudness (SPEC §8.4)


def _image_for(ctx: StepContext) -> Path:
    image = ctx.inputs.get("image") or ctx.params.get("image")
    if image is None:
        raise ValueError(
            f"{ctx.op} needs an image: inputs.image, or params.image (SPEC 5: audio + image)")
    path = Path(image)
    if not path.is_absolute():
        path = ctx.job_dir / path
    if not path.is_file():
        raise ValueError(f"image not found: {path}")
    return path


def _audio_for(ctx: StepContext) -> Path:
    audio = ctx.inputs.get("source") or ctx.inputs.get("reference")
    if audio is None:
        raise ValueError(f"{ctx.op} needs audio: params.source_step, or inputs.reference")
    return audio


class VideoAdapter:
    """One tool, two ops — they differ only in whether the visual is a still or a loop."""

    tool = None  # ffmpeg is a system binary, not a tools/<name>/env wrapper

    def __init__(self, op: str):
        self.op = op

    def build(self, ctx: StepContext) -> CommandSpec:
        audio = _audio_for(ctx)
        out = ctx.take_dir / "video.mp4"
        p = ctx.params

        if self.op == "visualize":
            image = _image_for(ctx)
            argv = [
                "ffmpeg", "-hide_banner", "-nostats", "-y",
                "-loop", "1", "-framerate", str(p.get("fps", STILL_FPS)), "-i", str(image),
                "-i", str(audio),
                "-c:v", "libx264", "-tune", "stillimage", "-crf", str(p.get("crf", CRF)),
                "-pix_fmt", "yuv420p",              # required for broad player compatibility
                "-c:a", "aac", "-b:a", str(p.get("audio_bitrate", AUDIO_BITRATE)),
                "-shortest",                        # the audio decides the length
                "-movflags", "+faststart",          # metadata up front, for streaming
                str(out),
            ]
            notes = [f"[adapter] still image + audio, {p.get('fps', STILL_FPS)} fps"]

        elif self.op == "visualize_long":
            loop = p.get("loop_video") or ctx.inputs.get("loop_video")
            if loop is None:
                raise ValueError(
                    "visualize_long needs params.loop_video — a short seamless clip. Rendering "
                    "long form frame by frame is prohibited (SPEC 8.6): two hours at 30 fps is "
                    "216,000 frames and would take longer than the video runs."
                )
            loop_path = Path(loop)
            if not loop_path.is_absolute():
                loop_path = ctx.job_dir / loop
            if not loop_path.is_file():
                raise ValueError(f"loop video not found: {loop_path}")
            argv = [
                "ffmpeg", "-hide_banner", "-nostats", "-y",
                "-stream_loop", "-1", "-i", str(loop_path),   # repeat the clip indefinitely
                "-i", str(audio),
                # copy: re-encoding here would reintroduce exactly the cost §8.6 rules out
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", str(p.get("audio_bitrate", AUDIO_BITRATE)),
                "-shortest", "-movflags", "+faststart",
            ]
            # `-shortest` alone does not stop an endlessly looped video when the stream is
            # copied — observed: a 2 s loop against 9 s of audio produced 124 s. Give ffmpeg the
            # length outright; read from the wav header, so no probe subprocess is needed.
            duration = wav_duration_sec(audio)
            if duration:
                argv += ["-t", f"{duration:.3f}"]
            argv.append(str(out))
            notes = [
                f"[adapter] looping {loop_path.name} with -stream_loop, video stream copied "
                "(SPEC 8.6 — never render long form frame by frame)"
            ]
            if duration:
                notes.append(f"[adapter] length pinned to the audio: {duration:.2f}s")
            else:
                notes.append(
                    "[adapter] WARNING: could not read the audio length; relying on -shortest, "
                    "which is unreliable with a copied looping stream"
                )
        else:
            raise ValueError(f"video adapter does not serve op {self.op!r}")

        return CommandSpec(
            argv=argv,
            output_dir=ctx.take_dir,
            timeout_sec=ctx.timeout_sec,
            preamble=notes,
            expect_outputs="video.mp4",
        )
