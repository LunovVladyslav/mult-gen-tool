#!/usr/bin/env bash
# tools/basicpitch/run.sh — activate the basicpitch conda env and forward args to the tool.
# Called by app/adapters/basicpitch.py via subprocess. No audio logic here.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Entrypoint verified Stage 3: the `basic-pitch` console script (there is no __main__.py, so
# `python -m basic_pitch` fails). Usage: basic-pitch <out_dir> <audio> --save-midi
# NOTE: basic-pitch requires <out_dir> to already exist; it does not create it.
conda="${CONDA_EXE:-conda}"  # runner sets CONDA_EXE from config [bin].conda
# NOT the `basic-pitch` console script: pip's generated shims can be blocked by application
# control policies (Windows Device Guard did exactly that). Same entry point, via python.
cli="$(cd "$here/../.." && pwd)/scripts/basicpitch_cli.py"
exec "$conda" run --no-capture-output -p "$here/env" python "$cli" "$@"
