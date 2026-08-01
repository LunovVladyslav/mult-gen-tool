#!/usr/bin/env bash
# tools/acestep/run.sh — activate the acestep conda env and run ACE-Step 1.5's CLI.
# Called by app/adapters/acestep.py via subprocess. No generation logic here.
#
# ACE-Step 1.5 lives OUTSIDE this repo; its path comes from config.toml
# ([[tools]] name="acestep" -> repo) and reaches us as ACESTEP_REPO, set by LocalRunner.
#
# Arguments are forwarded verbatim and are always `-c <config.toml>`: cli.py has no
# generation flags, and WITHOUT -c it opens an interactive wizard that would hang here.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -z "${ACESTEP_REPO:-}" ]; then
    echo "ACESTEP_REPO is not set (config.toml [[tools]] acestep.repo)." >&2
    exit 78
fi
if [ ! -f "$ACESTEP_REPO/cli.py" ]; then
    echo "No cli.py under ACESTEP_REPO='$ACESTEP_REPO'." >&2
    exit 78
fi

conda="${CONDA_EXE:-conda}"  # runner sets CONDA_EXE from config [bin].conda
cd "$ACESTEP_REPO"           # cli.py resolves checkpoints relative to the project root
exec "$conda" run --no-capture-output -p "$here/env" python cli.py "$@"
