# tools/acestep/run.ps1 — activate the acestep conda env and run ACE-Step 1.5's CLI.
# Called by app/adapters/acestep.py via subprocess. No generation logic here.
#
# ACE-Step 1.5 lives OUTSIDE this repo; its path comes from config.toml
# ([[tools]] name="acestep" -> repo) and reaches us as ACESTEP_REPO, set by LocalRunner.
#
# Arguments are forwarded verbatim and are always `-c <config.toml>`: cli.py has no
# generation flags, and WITHOUT -c it opens an interactive wizard that would hang here.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$envPath = Join-Path $here 'env'

if (-not $env:ACESTEP_REPO) {
    Write-Error "ACESTEP_REPO is not set (config.toml [[tools]] acestep.repo)."
    exit 78
}
if (-not (Test-Path (Join-Path $env:ACESTEP_REPO 'cli.py'))) {
    Write-Error "No cli.py under ACESTEP_REPO='$env:ACESTEP_REPO'."
    exit 78
}

$conda = if ($env:CONDA_EXE) { $env:CONDA_EXE } else { 'conda' }  # runner sets CONDA_EXE from config [bin].conda
Push-Location $env:ACESTEP_REPO   # cli.py resolves checkpoints relative to the project root
try {
    & $conda run --no-capture-output -p $envPath python cli.py @args
} finally {
    Pop-Location
}
exit $LASTEXITCODE
