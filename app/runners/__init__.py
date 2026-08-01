"""Runners — execute a command spec, one worker, strictly sequential (SPEC §7).

    Runner.execute(command_spec, input_files) -> (exit_code, output_files)

    base.py    Runner interface                                  (Stage 2)
    local.py   LocalRunner — subprocess; per-step timeout;        (Stage 2)
               stdout/stderr streamed to a log file, not buffered
    remote.py  RemoteRunner — same interface via rsync + ssh      (Stage 8)

Concurrency is prohibited: at 8 GB VRAM it produces OOM, not speedup.
"""
