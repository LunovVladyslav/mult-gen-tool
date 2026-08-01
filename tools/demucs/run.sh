#!/usr/bin/env bash
# tools/demucs/run.sh — activate the demucs conda env and forward args to the tool.
# Called by app/adapters/demucs.py via subprocess. No audio logic here.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
conda="${CONDA_EXE:-conda}"  # runner sets CONDA_EXE from config [bin].conda
exec "$conda" run --no-capture-output -p "$here/env" python -m demucs "$@"
