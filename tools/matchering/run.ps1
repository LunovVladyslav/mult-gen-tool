# tools/matchering/run.ps1 — activate the matchering env and run the mastering script.
# Called by app/adapters/matchering.py via subprocess. No audio logic here.
#
# The script itself also shells out to ffmpeg for the loudness target: matchering matches a
# reference but cannot hit an explicit LUFS value, and SPEC 8.4 requires one.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$envPath = Join-Path $here 'env'
$script = Join-Path (Split-Path -Parent (Split-Path -Parent $here)) 'scripts\master_audio.py'
$conda = if ($env:CONDA_EXE) { $env:CONDA_EXE } else { 'conda' }  # runner sets CONDA_EXE from config [bin].conda
& $conda run --no-capture-output -p $envPath python $script @args
exit $LASTEXITCODE
