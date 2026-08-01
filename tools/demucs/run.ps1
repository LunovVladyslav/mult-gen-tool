# tools/demucs/run.ps1 — activate the demucs conda env and forward args to the tool.
# Called by app/adapters/demucs.py via subprocess. No audio logic here.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$envPath = Join-Path $here 'env'
$conda = if ($env:CONDA_EXE) { $env:CONDA_EXE } else { 'conda' }  # runner sets CONDA_EXE from config [bin].conda
& $conda run --no-capture-output -p $envPath python -m demucs @args
exit $LASTEXITCODE
