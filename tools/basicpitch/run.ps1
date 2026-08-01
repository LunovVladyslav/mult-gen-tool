# tools/basicpitch/run.ps1 — activate the basicpitch conda env and forward args to the tool.
# Called by app/adapters/basicpitch.py via subprocess. No audio logic here.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$envPath = Join-Path $here 'env'
# Entrypoint verified Stage 3: the `basic-pitch` console script (there is no __main__.py, so
# `python -m basic_pitch` fails). Usage: basic-pitch <out_dir> <audio> --save-midi
# NOTE: basic-pitch requires <out_dir> to already exist; it does not create it.
$conda = if ($env:CONDA_EXE) { $env:CONDA_EXE } else { 'conda' }  # runner sets CONDA_EXE from config [bin].conda
# NOT the `basic-pitch.exe` console script: Windows Device Guard blocks pip's generated shims
# (seen live mid-session). scripts/basicpitch_cli.py calls the same entry point via python.
$cli = Join-Path (Split-Path -Parent (Split-Path -Parent $here)) 'scripts\basicpitch_cli.py'
& $conda run --no-capture-output -p $envPath python $cli @args
exit $LASTEXITCODE
