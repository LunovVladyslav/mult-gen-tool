#!/usr/bin/env bash
# tools/matchering/run.sh — activate the matchering env and run the mastering script.
# Called by app/adapters/matchering.py via subprocess. No audio logic here.
#
# The script itself also shells out to ffmpeg for the loudness target: matchering matches a
# reference but cannot hit an explicit LUFS value, and SPEC 8.4 requires one.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="$(cd "$here/../.." && pwd)/scripts/master_audio.py"
conda="${CONDA_EXE:-conda}"  # runner sets CONDA_EXE from config [bin].conda
exec "$conda" run --no-capture-output -p "$here/env" python "$script" "$@"
