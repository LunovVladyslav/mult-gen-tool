"""Runner contract (SPEC §7).

    Runner.execute(command_spec, input_files, log_file) -> (exit_code, output_files)

`CommandSpec` is what an adapter produces. It is **location-agnostic** (SPEC §7): it
describes *what* to run, never *where*. `LocalRunner` runs it as a subprocess;
`RemoteRunner` (Stage 8) will satisfy the same interface over ssh — neither the spec nor
the adapter branches on execution location.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Protocol


@dataclass
class CommandSpec:
    """What to run, never where or how.

    `tool` names a folder under tools/ whose run.ps1/run.sh wrapper activates the env and
    forwards `argv` (SPEC §3.1). The *runner* picks the wrapper for the current platform, so
    an adapter never branches on OS or on local-vs-remote. `tool=None` means argv is a
    self-contained command (a system binary such as ffmpeg, or a Stage 2 stub).
    """

    argv: list[str]                       # arguments passed to the tool (or full argv if tool is None)
    output_dir: Path                      # where the tool writes; scanned for output_files
    tool: Optional[str] = None            # tools/<tool>/run.{ps1,sh}
    cwd: Optional[Path] = None
    env: dict[str, str] = field(default_factory=dict)  # extra env, merged over the process env
    timeout_sec: Optional[int] = None     # None => no timeout
    preamble: list[str] = field(default_factory=list)  # adapter notes written to the log first
                                                       # (e.g. the SPEC §8.1 mix warning)
    # Glob an successful run must match in output_dir, e.g. "*.mid". Exit codes cannot be
    # trusted on their own: basic-pitch 0.4.0 catches its own exceptions, writes nothing and
    # still exits 0 (observed Stage 3). Without this a failed step is recorded as `done`.
    expect_outputs: Optional[str] = None


@dataclass
class RunResult:
    """What a runner reports back.

    SPEC §7 writes the contract as `-> (exit_code, output_files)`, but SPEC §6.2 requires
    every take to carry `vram_peak_mb` (the primary 8 GB diagnostic) and — explicitly
    "populated by the remote runner" — `host` and `cost_usd`. A 2-tuple has no channel for
    any of them, so §6.2 could not be satisfied as written. This type is that channel, and
    it keeps §7's actual purpose intact: `RemoteRunner` returns the same shape, so nothing
    upstream can tell where a step ran.
    """

    exit_code: int
    output_files: list[Path]
    vram_peak_mb: Optional[int] = None
    host: str = "local"
    cost_usd: float = 0.0


class Runner(Protocol):
    def execute(
        self, spec: CommandSpec, input_files: list[Path], log_file: Path
    ) -> RunResult:
        ...
