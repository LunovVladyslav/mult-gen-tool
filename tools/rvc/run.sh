#!/usr/bin/env bash
# tools/rvc/run.sh — activate the voice-conversion env and run seed-vc's v1 inference.
# Called by app/adapters/rvc.py via subprocess. No audio logic here.
#
# The slot is still called `rvc` (SPEC 4 / config.toml), but the implementation is **seed-vc**:
# rvc-python pins fairseq==0.12.2 and numpy<=1.23.5, which do not fit this stack, and SPEC 11
# explicitly permits the substitution. seed-vc is zero-shot, so no trained model is needed.
#
# NOT the seed-vc-infer-v1 console shim: pip's generated executables can be blocked by
# application-control policies. scripts/seedvc_cli.py calls the same entry point via python.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cli="$(cd "$here/../.." && pwd)/scripts/seedvc_cli.py"
conda="${CONDA_EXE:-conda}"  # runner sets CONDA_EXE from config [bin].conda
exec "$conda" run --no-capture-output -p "$here/env" python "$cli" "$@"
