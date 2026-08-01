# tools/rvc/run.ps1 — activate the voice-conversion env and run seed-vc's v1 inference.
# Called by app/adapters/rvc.py via subprocess. No audio logic here.
#
# The slot is still called `rvc` (SPEC 4 / config.toml), but the implementation is **seed-vc**:
# rvc-python pins fairseq==0.12.2 and numpy<=1.23.5, which do not fit this stack, and SPEC 11
# explicitly permits the substitution. seed-vc is zero-shot, so no trained model is needed.
#
# NOT the seed-vc-infer-v1.exe shim: Windows Device Guard blocks pip's generated executables
# (it blocked basic-pitch.exe mid-session). scripts/seedvc_cli.py calls the same entry point.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$envPath = Join-Path $here 'env'
$cli = Join-Path (Split-Path -Parent (Split-Path -Parent $here)) 'scripts\seedvc_cli.py'
$conda = if ($env:CONDA_EXE) { $env:CONDA_EXE } else { 'conda' }  # runner sets CONDA_EXE from config [bin].conda
& $conda run --no-capture-output -p $envPath python $cli @args
exit $LASTEXITCODE
